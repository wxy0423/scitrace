from __future__ import annotations

import math
import random
import statistics

from .documents import digest, normalize

PROTOCOL = "evidence-span-retrieval-v1"


def validate_cases(cases, chunks):
    if not isinstance(cases, list) or not 1 <= len(cases) <= 300:
        raise ValueError("题集必须包含 1–300 个问题")
    seen = set()
    for row in cases:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"].strip() or row["id"] in seen:
            raise ValueError("题目 ID 为空或重复")
        seen.add(row["id"])
        if not isinstance(row.get("question"), str) or not 1 <= len(row["question"].strip()) <= 4000:
            raise ValueError("题目问题为空或过长")
        if type(row.get("answerable")) is not bool:
            raise ValueError("题目需要显式声明 answerable")
        refs = row.get("references", [])
        if row["answerable"] and not refs:
            raise ValueError("可回答问题需要原文参考片段")
        if not isinstance(refs, list) or (not row["answerable"] and refs):
            raise ValueError("参考片段格式错误；不可回答问题不应包含参考片段")
        for ref in refs:
            if not isinstance(ref, dict) or not isinstance(ref.get("quote"), str) or len(ref["quote"].strip()) < 8:
                raise ValueError("参考引文至少 8 字符")
            if not any(c["source"] == ref.get("source") and normalize(ref["quote"]) in normalize(c["text"]) for c in chunks):
                raise ValueError(f"题目 {row['id']} 的参考片段在本快照中不存在或跨越切块边界；请更新题集")


def score_retrieval(case, evidence, chunks, *, top_k=None):
    if not case["answerable"]:
        return {"reference_coverage": None, "hit": None, "reciprocal_rank": None, "ndcg": None}
    refs = case["references"]
    def matches(ref, chunk):
        return chunk["source"] == ref["source"] and normalize(ref["quote"]) in normalize(chunk["text"])
    # Span coverage and binary chunk nDCG have different relevance units.
    covered, gains, seen_chunks = set(), [], set()
    for chunk in evidence:
        matching = {i for i, ref in enumerate(refs) if matches(ref, chunk)}
        ident = chunk["id"]
        gains.append(int(bool(matching) and ident not in seen_chunks))
        seen_chunks.add(ident)
        covered |= matching
    first = next((i+1 for i, gain in enumerate(gains) if gain), None)
    dcg = sum(g/math.log2(i+2) for i, g in enumerate(gains))
    relevant_chunks = {c["id"] for c in chunks if any(matches(ref, c) for ref in refs)}
    ideal = sum(1/math.log2(i+2) for i in range(min(len(relevant_chunks), top_k if top_k is not None else len(evidence))))
    return {"reference_coverage": len(covered)/len(refs), "hit": int(bool(covered)),
            "reciprocal_rank": 1/first if first else 0.0, "ndcg": dcg/ideal if ideal else 0.0}


def summarize(rows):
    metrics = {}
    for key in ("reference_coverage", "hit", "reciprocal_rank", "ndcg", "abstention_correct", "gate_pass"):
        values = [r[key] for r in rows if r.get(key) is not None]
        metrics[key] = statistics.fmean(values) if values else None
    metrics["queries"] = len(rows)
    metrics["answerable_queries"] = sum(r["answerable"] for r in rows)
    metrics["unanswerable_queries"] = len(rows)-metrics["answerable_queries"]
    durations = sorted(r["latency_ms"] for r in rows)
    metrics["p50_latency_ms"] = statistics.median(durations)
    metrics["p95_latency_ms"] = durations[max(0, math.ceil(0.95*len(durations))-1)]
    return metrics


def compare(baseline, candidate, *, samples=2000, seed=42):
    for key in ("dataset_sha256", "protocol", "answer_mode"):
        if baseline[key] != candidate[key]:
            raise ValueError(f"不能比较不同 {key} 的评测")
    left = {r["case_id"]: r for r in baseline["rows"]}
    right = {r["case_id"]: r for r in candidate["rows"]}
    if left.keys() != right.keys():
        raise ValueError("两次评测必须使用相同题目")
    pairs, regressions = [], []
    wins = ties = losses = newly_missed = rescued = 0
    for case_id in sorted(left):
        a, b = left[case_id], right[case_id]
        if not a["answerable"]:
            continue
        delta = b["reference_coverage"]-a["reference_coverage"]
        pairs.append(delta)
        wins += delta > 1e-12
        losses += delta < -1e-12
        ties += abs(delta) <= 1e-12
        newly_missed += a["hit"] == 1 and b["hit"] == 0
        rescued += a["hit"] == 0 and b["hit"] == 1
        if delta < -1e-12:
            regressions.append({"case_id": case_id, "question": a["question"],
                                "baseline_coverage": a["reference_coverage"],
                                "candidate_coverage": b["reference_coverage"],
                                "baseline_chunks": a["chunk_ids"], "candidate_chunks": b["chunk_ids"]})
    if not pairs:
        raise ValueError("比较至少需要一个可回答问题")
    rng = random.Random(seed)
    draws = sorted(statistics.fmean(rng.choices(pairs, k=len(pairs))) for _ in range(samples))
    return {"baseline_id": baseline["id"], "candidate_id": candidate["id"],
            "same_snapshot": baseline["snapshot_id"] == candidate["snapshot_id"],
            "mean_coverage_difference": statistics.fmean(pairs),
            "ci95": [draws[int(samples*.025)], draws[min(samples-1, int(samples*.975))]],
            "bootstrap_samples": samples, "seed": seed, "wins": wins, "ties": ties, "losses": losses,
            "newly_missed": newly_missed, "rescued": rescued, "regressions": regressions,
            "uncertainty_scope": "Paired query bootstrap conditional on these snapshots, labels and configurations; not independent model seeds",
            "limit": "This comparison evaluates labeled evidence spans, not generated answer correctness"}

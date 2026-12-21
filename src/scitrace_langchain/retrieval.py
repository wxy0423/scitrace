from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
import math
import re

import numpy as np
from sklearn.decomposition import TruncatedSVD
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.preprocessing import normalize


def tokenize(text):
    words = re.findall(r"[a-z0-9_]+", text.lower())
    for sequence in re.findall(r"[\u3400-\u9fff]+", text):
        words.extend(sequence)
        words.extend(sequence[i:i+2] for i in range(len(sequence)-1))
    return words


@dataclass(frozen=True)
class RetrievalConfig:
    method: str = "bm25"
    top_k: int = 5
    bm25_weight: float = 0.5
    lsa_dimensions: int = 64
    seed: int = 42
    min_score: float = 0.0

    def __post_init__(self):
        if self.method not in {"auto", "bm25", "dense", "hybrid"}:
            raise ValueError("未知检索方法")
        if type(self.top_k) is not int or not 1 <= self.top_k <= 20:
            raise ValueError("top_k 必须在 1–20 之间")
        if not math.isfinite(self.bm25_weight) or not 0 <= self.bm25_weight <= 1:
            raise ValueError("融合权重必须在 0–1 之间")
        if type(self.seed) is not int or not 0 <= self.seed < 2**32:
            raise ValueError("seed 必须是 0–4294967295 的整数")
        if type(self.lsa_dimensions) is not int or not 2 <= self.lsa_dimensions <= 256 or not math.isfinite(self.min_score) or self.min_score < 0:
            raise ValueError("无效的检索配置")

    def to_dict(self):
        return asdict(self)


class Index:
    """BM25 + corpus-fitted LSA dense vectors; never downloads an embedding model."""

    def __init__(self, chunks, dimensions=64, seed=42):
        self.chunks = chunks
        texts = [c["heading"] + "\n" + c["text"] for c in chunks]
        self.tokens = [Counter(tokenize(t)) for t in texts]
        n = len(chunks)
        self.lengths = np.array([sum(t.values()) for t in self.tokens], dtype=float)
        self.average = max(1.0, float(np.mean(self.lengths)))
        df = Counter(term for terms in self.tokens for term in terms)
        self.idf = {term: math.log(1+(n-freq+0.5)/(freq+0.5)) for term, freq in df.items()}
        self.vectorizer = TfidfVectorizer(analyzer=tokenize, lowercase=False)
        matrix = self.vectorizer.fit_transform(texts)
        # Preserve both directions for a two-document corpus; rank-one projection can erase a topic.
        components = min(dimensions, matrix.shape[0], matrix.shape[1]-1)
        self.svd = TruncatedSVD(n_components=components, random_state=seed) if components >= 2 else None
        self.vectors = normalize(self.svd.fit_transform(matrix) if self.svd else matrix.toarray())
        self.encoder = {"kind": "corpus_fitted_lsa", "dimensions": self.vectors.shape[1],
                        "seed": seed, "pretrained": False,
                        "projection": "svd" if self.svd else "normalized_tfidf_small_corpus",
                        "label": "LSA 语料内稠密向量；不是 BGE / 通用语义模型"}

    def search(self, query, config):
        hits, _ = self.search_with_decision(query, config)
        return hits

    def search_with_decision(self, query, config, *, source=None):
        if not query.strip() or len(query) > 4000:
            raise ValueError("问题不能为空，且最多 4000 字符")
        scores = np.zeros(len(self.chunks), dtype=float)
        counts = Counter(tokenize(query))
        for term, qf in counts.items():
            if term not in self.idf:
                continue
            freq = np.array([t.get(term, 0) for t in self.tokens])
            scores += qf * self.idf[term] * (freq*2.2)/(freq+1.2*(0.25+0.75*self.lengths/self.average))
        query_vector = self.vectorizer.transform([query])
        vector = normalize(self.svd.transform(query_vector) if self.svd else query_vector.toarray())
        dense = np.maximum(0, (self.vectors @ vector[0]))
        dense[dense < 1e-10] = 0
        decision = {"requested_method": config.method, "method": config.method,
                    "bm25_weight": config.bm25_weight, "policy": "manual-v1"}
        if config.method == "auto":
            # Query-only routing: never sees evaluation cases, relevance labels,
            # generated answers or a previous evaluation's score.
            covered = sum(t in self.idf for t in counts) / max(1, len(counts))
            informative = [t for t in counts if self.idf.get(t, 0) > .8]
            identifier = bool(re.search(r"[a-zA-Z][a-zA-Z0-9]*_[a-zA-Z0-9_]+|\b[A-Z]{3,}\b|[\"`][^\"`]+[\"`]", query))
            if not scores.any() and not dense.any():
                method, weight, reason = "bm25", 1.0, "语料中未命中查询词；保留空结果，不生成补充事实"
            elif identifier or (len(counts) <= 3 and informative):
                method, weight, reason = "bm25", 1.0, "标识符、引号或短关键词查询，优先精确词匹配"
            elif len(counts) >= 8 and covered >= .6 and self.svd is not None:
                method, weight, reason = "hybrid", .35, "较长自然语言查询且语料词覆盖较好，提高语料内相似检索占比"
            else:
                method, weight, reason = "hybrid", .7, "混合检索保留关键词匹配，并补充语料内相似候选"
            config = replace(config, method=method, bm25_weight=weight)
            decision = {"requested_method": "auto", "method": method, "bm25_weight": weight,
                        "policy": "query-features-v1", "reason": reason,
                        "features": {"unique_query_terms": len(counts), "vocabulary_coverage": round(covered, 4),
                                     "identifier_query": identifier},
                        "uses_relevance_labels": False,
                        "scope": "启发式路由；融合权重不是单个关键词权重，不保证优于手动设置"}
        if config.method == "bm25":
            final = scores
        elif config.method == "dense":
            final = dense
        else:
            # Weighted RRF, applied only to positive-scoring candidates.
            final = np.zeros(len(self.chunks))
            for values, weight in ((scores, config.bm25_weight), (dense, 1-config.bm25_weight)):
                order = sorted(range(len(values)), key=lambda i: (-values[i], self.chunks[i]["id"]))
                for rank, i in enumerate(order, 1):
                    if values[i] > 0:
                        final[i] += weight/(60+rank)
        # Keep corpus-level scores (including RRF) comparable to the configured
        # floor, but apply an assigned reader's source before the top-k cutoff.
        eligible = (i for i, c in enumerate(self.chunks) if source is None or c["source"] == source)
        ordered = sorted(eligible, key=lambda i: (-final[i], self.chunks[i]["id"]))
        return [{**self.chunks[i], "score": float(final[i]), "bm25_score": float(scores[i]),
                 "dense_score": float(dense[i]), "rank": rank+1}
                for rank, i in enumerate([i for i in ordered if final[i] > config.min_score][:config.top_k])], decision


class Retriever:
    def __init__(self, store):
        self.store = store
        self._index = lru_cache(maxsize=4)(self._build)

    def _build(self, snapshot_id, dimensions, seed):
        _, chunks = self.store.snapshot(snapshot_id)
        return Index(chunks, dimensions, seed)

    def search(self, snapshot_id, query, config, *, source=None):
        # Always check persisted evidence, including when the index is cached.
        self.store.snapshot(snapshot_id)
        index = self._index(snapshot_id, config.lsa_dimensions, config.seed)
        hits, decision = index.search_with_decision(query, config, source=source)
        return hits, {**index.encoder, "retrieval_decision": decision}

"""Run the packaged source-checked retrieval demo, without model or network calls."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from scitrace_langchain.documents import digest
from scitrace_langchain.retrieval import RetrievalConfig
from scitrace_langchain.service import Service
from scitrace_langchain.store import Store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("reports/local"))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    service = Service(Store(args.output / "workspace"))
    snapshot = service.demo()["snapshot_id"]
    cases = service.demo_cases()
    results = {}
    for method in ("bm25", "dense", "hybrid"):
        result = service.evaluate(snapshot, cases, RetrievalConfig(method=method))
        (args.output / f"{method}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        results[method] = result
        print(json.dumps({"method": method, "metrics": result["metrics"]}, ensure_ascii=False), flush=True)
    comparison = service.compare(results["bm25"]["id"], results["hybrid"]["id"])
    (args.output / "comparison.json").write_text(json.dumps(comparison, ensure_ascii=False, indent=2), encoding="utf-8")
    replay = service.replay(results["hybrid"]["rows"][0]["answer_id"])
    if not replay["matches_saved_gate"] or not replay["audit"]["ok"]:
        raise RuntimeError("Replay or audit failed")
    sources = Path(__file__).resolve().parents[1] / "src" / "scitrace_langchain"
    source_digest = digest({p.relative_to(sources).as_posix(): p.read_text(encoding="utf-8")
                            for p in sorted(sources.rglob("*.py"))})
    summary = {"snapshot_id": snapshot, "dataset_sha256": digest(cases), "source_sha256": source_digest,
               "case_count": len(cases), "metrics": {k: v["metrics"] for k, v in results.items()},
               "comparison": comparison, "replay": replay, "environment": results["bm25"]["environment"],
               "limitations": results["bm25"]["limitations"], "paid_model_calls": 0}
    (args.output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Complete: {args.output.resolve() / 'summary.json'}")


if __name__ == "__main__":
    main()

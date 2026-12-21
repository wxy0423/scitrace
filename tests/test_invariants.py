import json
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from scitrace_langchain.documents import build_snapshot
from scitrace_langchain.evaluation import score_retrieval, validate_cases
from scitrace_langchain.gate import check_answer
from scitrace_langchain.model import CompatibleModel, ModelSettings, ProviderFailure
from scitrace_langchain.retrieval import RetrievalConfig
from scitrace_langchain.service import Service
from scitrace_langchain.store import Store


DOCS = [{"source": "config.md", "text": "# Configuration\nTimeout defaults to 30 seconds.\nRestart the service after editing.\n"},
        {"source": "logs.md", "text": "# Logs\nAudit records are stored in SQLite.\nLogs are rotated daily.\n"}]


@pytest.fixture
def service(tmp_path):
    return Service(Store(tmp_path))


def test_snapshot_versions_and_line_provenance(service):
    first = service.store.ingest(DOCS)
    assert first == service.store.ingest(list(reversed(DOCS)))
    manifest, chunks = service.store.snapshot(first["snapshot_id"])
    for chunk in chunks:
        document = next(d for d in manifest["documents"] if d["source"] == chunk["source"])
        assert chunk["text"] == "\n".join(document["text"].splitlines()[chunk["start_line"]-1:chunk["end_line"]])
    changed = [{**d, "text": d["text"].replace("30", "60")} for d in DOCS]
    assert service.store.ingest(changed)["snapshot_id"] != first["snapshot_id"]
    assert service.store.snapshot(first["snapshot_id"])[0] == manifest


@pytest.mark.parametrize("name", ["../secrets.md", "C:/secrets.md", "/root.md", "bad.pdf"])
def test_reject_unsafe_source_names(name):
    with pytest.raises(ValueError):
        build_snapshot([{"source": name, "text": "content"}])


def test_tampered_cached_chunk_is_rejected(service):
    snap = service.store.ingest(DOCS)["snapshot_id"]
    service.ask(snap, "timeout")
    with service.store.connect() as db:
        row = db.execute("SELECT id,payload FROM chunks LIMIT 1").fetchone()
        payload = json.loads(row["payload"])
        payload["text"] += " corrupted"
        db.execute("UPDATE chunks SET payload=? WHERE id=?", (json.dumps(payload), row["id"]))
    with pytest.raises(ValueError, match="完整性"):
        service.ask(snap, "timeout")


def test_concurrent_audit_writes_are_serialized(service):
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda i: service.store.save("note", {"number": i}), range(12)))
    assert service.store.audit()["events"] == 12
    with service.store.connect() as db:
        db.execute("UPDATE events SET payload='{}' WHERE seq=2")
    with pytest.raises(ValueError, match="审计链"):
        service.store.audit()


@pytest.mark.parametrize("method", ["bm25", "dense", "hybrid"])
def test_retrieval_answer_replay_and_absent_terms(service, method):
    snap = service.store.ingest(DOCS)["snapshot_id"]
    answer = service.ask(snap, "configuration timeout", RetrievalConfig(method=method, top_k=1))
    assert answer["evidence"][0]["source"] == "config.md"
    assert answer["gate"]["ok"]
    assert answer["usage"]["model_calls"] == 0
    assert service.replay(answer["id"])["matches_saved_gate"]
    absent = service.ask(snap, "zzzzunsupportedterm", RetrievalConfig(method=method))
    assert absent["answer"]["abstain"]
    graph = service.export_graph(answer["id"])
    assert {"document", "document_version", "chunk", "claim"} <= {n["kind"] for n in graph["nodes"]}


def citation_answer(chunk_id="chunk_1", quote="Timeout defaults to 30 seconds.", text="Timeout is 30 seconds."):
    return {"abstain": False, "claims": [{"text": text, "citations": [{"chunk_id": chunk_id, "quote": quote}]}]}


EVIDENCE = [{"id": "chunk_1", "text": "Timeout defaults to 30 seconds.", "source": "a.md", "heading": "Config"}]


@pytest.mark.parametrize("chunk_id", [[], {}, 123, None, "foreign_chunk"])
def test_malformed_citation_is_blocked_not_crashed(chunk_id):
    assert not check_answer(citation_answer(chunk_id=chunk_id), EVIDENCE)["ok"]


def test_gate_quotation_and_numeric_support():
    assert check_answer(citation_answer(), EVIDENCE)["ok"]
    assert not check_answer(citation_answer(text="Timeout is 60 seconds."), EVIDENCE)["ok"]
    assert not check_answer(citation_answer(quote="An invented quotation."), EVIDENCE)["ok"]
    assert not check_answer({"abstain": True, "claims": citation_answer()["claims"]}, EVIDENCE)["ok"]


@pytest.mark.parametrize("body", [[], {"usage": []}, {"choices": [{"message": {"role":"assistant","content": None}}]}, {"choices": []}])
def test_provider_bad_payload_keeps_safe_usage_receipt(body):
    model = CompatibleModel(ModelSettings(model="test-model", api_key="private-test-secret"),
                            transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body)))
    with pytest.raises(ProviderFailure) as failure:
        model.generate("timeout?", EVIDENCE)
    assert failure.value.usage["model_calls"] == 1
    assert "private-test-secret" not in str(failure.value)


def test_provider_reported_usage_and_blocked_claim(service):
    def handler(request):
        payload = json.loads(request.content)
        assert payload["model"] == "test-model"
        evidence = json.loads(payload["messages"][1]["content"])["evidence"]
        bad = citation_answer(chunk_id=evidence[0]["id"], text="Timeout is 999 seconds.", quote="Timeout defaults to 30 seconds.")
        return httpx.Response(200, json={"usage": {"prompt_tokens": 100, "completion_tokens": 20},
            "choices": [{"message": {"role":"assistant","content": json.dumps(bad)}}]})
    service.model = CompatibleModel(ModelSettings(model="test-model", api_key="private-test-secret"), transport=httpx.MockTransport(handler))
    snap = service.store.ingest(DOCS)["snapshot_id"]
    answer = service.ask(snap, "timeout", mode="model")
    assert answer["status"] == "blocked" and answer["answer"]["abstain"]
    assert answer["usage"]["total_tokens"] == 120
    assert "999" in answer["proposed_answer"]["claims"][0]["text"]
    assert "private-test-secret" not in json.dumps(answer)


def test_multiple_spans_in_one_chunk_have_perfect_ndcg():
    case = {"id": "x", "question": "timeout and restart?", "answerable": True, "references": [
        {"source": "config.md", "quote": "Timeout defaults to 30 seconds."},
        {"source": "config.md", "quote": "Restart the service after editing."}]}
    _, chunks = build_snapshot(DOCS)
    relevant = [c for c in chunks if c["source"] == "config.md"]
    result = score_retrieval(case, relevant, chunks)
    assert result["reference_coverage"] == 1 and result["ndcg"] == 1


def test_evaluation_and_regression_contract(service):
    snap = service.store.ingest(DOCS)["snapshot_id"]
    cases = [{"id": "timeout", "question": "configuration timeout", "answerable": True,
              "references": [{"source": "config.md", "quote": "Timeout defaults to 30 seconds."}]},
             {"id": "missing", "question": "zzzzunsupportedterm", "answerable": False, "references": []}]
    baseline = service.evaluate(snap, cases, RetrievalConfig(method="bm25", top_k=1))
    candidate = service.evaluate(snap, cases, RetrievalConfig(method="hybrid", top_k=1))
    result = service.compare(baseline["id"], candidate["id"])
    assert result["wins"]+result["ties"]+result["losses"] == 1
    assert result["ci95"] == [0, 0]
    assert candidate["resources"]["model_calls"] == 0
    changed = [{**cases[0], "references": [{"source": "config.md", "quote": "Nonexistent gold quotation"}]}]
    with pytest.raises(ValueError, match="参考片段"):
        validate_cases(changed, service.store.snapshot(snap)[1])
    changed = service.evaluate(snap, cases[:1])
    with pytest.raises(ValueError, match="dataset_sha256"):
        service.compare(baseline["id"], changed["id"])

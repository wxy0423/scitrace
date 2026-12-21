import json
from pathlib import Path
import time

from fastapi.testclient import TestClient

from scitrace_langchain.api import create_app
from scitrace_langchain.documents import build_snapshot
from scitrace_langchain.evaluation import validate_cases
from scitrace_langchain.model import CompatibleModel, ModelSettings
from scitrace_langchain.service import Service
from scitrace_langchain.store import Store


def test_packaged_demo_gold_and_origins(tmp_path):
    import hashlib
    import scitrace_langchain
    folder = Path(scitrace_langchain.__file__).parent / "demo"
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    for source in manifest["sources"]:
        assert hashlib.sha256((folder / "docs" / source["source"]).read_bytes()).hexdigest() == source["sha256"]
    service = Service(Store(tmp_path))
    snap = service.demo()["snapshot_id"]
    validate_cases(service.demo_cases(), service.store.snapshot(snap)[1])
    assert len(service.demo_cases()) == manifest["questions"]


def test_web_workflow_persistence_and_origin(tmp_path):
    model = CompatibleModel(ModelSettings())
    with TestClient(create_app(tmp_path, model=model)) as client:
        assert client.get("/").status_code == 200
        assert client.get("/static/app.js").status_code == 200
        assert not client.get("/api/status").json()["model"]["configured"]
        rejected = client.post("/api/demo", json={}, headers={"Origin": "https://untrusted.invalid"})
        assert rejected.status_code == 403
        assert client.get("/api/status", headers={"Host": "untrusted.invalid"}).status_code == 400
        snap = client.post("/api/demo", json={}).json()["snapshot_id"]
        assert client.get(f"/api/snapshots/{snap}").json()["documents"]
        bad_import = client.post("/api/import", json={"documents": [{"source": "../secret.md", "text": "content"}]})
        assert bad_import.status_code == 400
        answer = client.post("/api/ask", json={"snapshot_id": snap, "question": "修改日志配置后需要重启服务吗？"}).json()
        assert answer["evidence"] and answer["gate"]["ok"]
        assert client.post(f"/api/replay/{answer['id']}", json={}).json()["matches_saved_gate"]
        assert client.get(f"/api/graph/{answer['id']}").json()["edges"]
        assert client.get("/api/graph/comparison_invalid").status_code == 400
        assert client.post("/api/ask", json={"snapshot_id": snap, "question": "Logs", "mode": "model"}).status_code == 400
        cases = client.get("/api/demo-cases").json()[:3]
        ids = []
        for method in ["bm25", "hybrid"]:
            response = client.post("/api/evaluations", json={"snapshot_id": snap, "cases": cases, "config": {"method": method}})
            job_id = response.json()["job_id"]
            for _ in range(300):
                job = client.get(f"/api/jobs/{job_id}").json()
                if job["status"] in {"completed", "failed"}:
                    break
                time.sleep(.01)
            assert job["status"] == "completed", job
            ids.append(job["result_id"])
        comparison = client.post("/api/compare", json={"baseline_id": ids[0], "candidate_id": ids[1]})
        assert comparison.status_code == 200
        assert len(client.get("/api/evaluations").json()) == 2
        assert client.get("/api/audit").json()["ok"]
    with TestClient(create_app(tmp_path, model=model)) as client:
        assert client.get(f"/api/records/{answer['id']}").json()["id"] == answer["id"]
        assert len(client.get("/api/evaluations").json()) == 2


def test_bodyless_writes_do_not_require_content_length():
    from scitrace_langchain.api import write_request_problem
    assert write_request_problem({}) is None
    assert write_request_problem({'content-length': '0'}) is None
    assert write_request_problem({'transfer-encoding': 'chunked'})
    assert write_request_problem({'content-length': '12000001'})
    assert write_request_problem({'content-length': 'not-a-number'})

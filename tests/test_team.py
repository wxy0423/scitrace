import copy
import time

from fastapi.testclient import TestClient
import pytest

from scitrace_langchain.api import create_app
from scitrace_langchain.gate import extract_answer
from scitrace_langchain.team_bridge import TeamFailure
from scitrace_langchain.retrieval import RetrievalConfig, Retriever
from scitrace_langchain.service import Service
from scitrace_langchain.store import Store

ROLES = ["research_leader", "literature_ideation_agent", "experiment_agent", "writer_agent", "auditor_agent"]


class TeamFixture:
    """Unit seam only; native execution is exercised by smoke_native_team.py."""
    def __init__(self, *, approved=True, omit_role=False, forged=False, fail=False):
        self.approved, self.omit_role, self.forged, self.fail = approved, omit_role, forged, fail

    def run(self, store, snapshot, question, config, *, progress=None, cancel_event=None):
        if progress:
            progress({"type": "stage_started", "stage": "docs_plan", "role": "research_leader"})
        evidence, encoder = Retriever(store).search(snapshot, question, config)
        if self.forged:
            evidence[0]["text"] = "A forged document passage."
        result = {"evidence": evidence, "encoder": encoder, "proposed_answer": extract_answer(question, evidence),
            "approved": self.approved, "review": {"approved": self.approved, "findings": [] if self.approved else ["Missing support"]},
            "final_decision": {"approved": self.approved, "reason": "Unit fixture"},
            "team": {"is_simulated": True, "roles": [{"role": role, "called": True, "model_calls": 1, "total_tokens": 0, "seconds": 0} for role in (ROLES[:-1] if self.omit_role else ROLES)],
                "usage": {"model_calls": 0, "framework_model_calls": 5, "total_tokens": 0, "input_tokens": 0, "output_tokens": 0, "usage_status": "simulated"},
                "handoffs": [{"stage": "docs_plan", "role": "research_leader", "result": {"subquestions": [question]}}]}}
        if self.fail:
            raise TeamFailure("Team fixture failure", result)
        return result


@pytest.mark.parametrize("kwargs,expected", [({}, "success"), ({"approved": False}, "blocked"),
    ({"omit_role": True}, "team_error"), ({"forged": True}, "team_error"), ({"fail": True}, "team_error")])
def test_team_cannot_bypass_gate_snapshot_or_role_trace(tmp_path, kwargs, expected):
    service = Service(Store(tmp_path), team=TeamFixture(**kwargs))
    snap = service.store.ingest([{"source": "config.md", "text": "# Configuration\nTimeout defaults to 30 seconds."}])["snapshot_id"]
    result = service.ask(snap, "configuration timeout", mode="team")
    assert result["status"] == expected
    assert result["answer"]["abstain"] == (expected != "success")
    assert result["answer_mode"] == "team"
    assert service.replay(result["id"])["matches_saved_gate"]
    if expected == "success":
        assert "agent_role" in {n["kind"] for n in service.export_graph(result["id"])["nodes"]}


def test_team_question_is_a_persisted_background_job(tmp_path):
    with TestClient(create_app(tmp_path, team=TeamFixture())) as client:
        snap = client.post("/api/import", json={"documents": [{"source": "manual.md", "text": "# Logs\nAudit logs are stored locally."}]}).json()["snapshot_id"]
        job = client.post("/api/ask", json={"snapshot_id": snap, "question": "audit logs", "mode": "team"}).json()
        assert "job_id" in job
        for _ in range(300):
            status = client.get(f"/api/jobs/{job['job_id']}").json()
            if status["status"] in {"completed", "failed"}:
                break
            time.sleep(.01)
        assert status["status"] == "completed", status
        record = client.get(f"/api/records/{status['result_id']}").json()
        assert record["answer_mode"] == "team" and record["status"] == "success"
        assert all(r["called"] for r in record["team"]["roles"])


@pytest.mark.parametrize('approved,forged,expected',[(True,False,'success'),(False,False,'blocked'),(True,True,'team_error')])
def test_parent_recomputes_quote_binding_without_overriding_auditor(tmp_path,approved,forged,expected):
    from scitrace_langchain.citations import bind_answer_quotes
    class BindingTeam(TeamFixture):
        def run(self,*args,**kwargs):
            value=super().run(*args,**kwargs)
            c=value['evidence'][0]
            raw={'abstain':False,'claims':[{'text':'报告干预效果存在差异。','citations':[{
                'chunk_id':c['id'],'quote':'报告干预效果存在差异,适用条件需要核对'}]}]}
            bound,receipts=bind_answer_quotes(raw,value['evidence'])
            assert receipts
            value.update(proposed_answer=bound,quote_bindings=receipts)
            value['team']['handoffs'].append({'stage':'docs_answer','role':'writer_agent','result':raw})
            if forged:value['quote_bindings'][0]['start']+=1
            return value
    service=Service(Store(tmp_path),team=BindingTeam(approved=approved))
    snap=service.store.ingest([{'source':'a.md','text':'# Study\n报告干预效果存在差异，适用条件需要核对。'}])['snapshot_id']
    record=service.ask(snap,'干预效果',mode='team')
    assert record['status']==expected
    assert record['answer']['abstain']==(expected!='success')
    if not forged:
        assert service.replay(record['id'])['matches_saved_gate']
        assert '，' in record['proposed_answer']['claims'][0]['citations'][0]['quote']
    else:assert not service.replay(record['id'])['quote_bindings_valid']

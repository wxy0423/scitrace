"""Evidence expansion, report gaps and parent publication boundaries."""
import copy
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from scitrace_langchain.api import create_app
from scitrace_langchain.investigation import InvestigationFlow, SECTIONS, validate_report
from scitrace_langchain.retrieval import RetrievalConfig
from scitrace_langchain.service import Service
from scitrace_langchain.store import Store


def make_flow(tmp_path, task_type="research"):
    store = Store(tmp_path)
    snapshot = store.ingest([
        {"source": "logging.md", "text": "# Logging\nLogging changes require restarting the service."},
        {"source": "mcp.md", "text": "# MCP\nMCP stdio transport requires a command and arguments."},
        {"source": "restore.md", "text": "# Recovery\nRollback restores the previous release after failed verification."},
    ])["snapshot_id"]
    packet = {"store_root": str(tmp_path), "snapshot_id": snapshot, "question": "logging",
              "config": RetrievalConfig().to_dict(), "task_type": task_type}
    return store, snapshot, InvestigationFlow(packet, {})


def complete_flow(tmp_path, task_type="research", missing=False):
    store, snapshot, f = make_flow(tmp_path, task_type)
    results = {}
    def commit(task, value):
        f.validate(task, value, results)
        results[task] = value
    commit("docs_scope", {"title": "Configuration rollout", "subquestions": [
        {"id": "q1", "question": "logging restart"}, {"id": "q2", "question": "MCP stdio transport"}]})
    logging = next(i for i,c in f.candidates.items() if c["source"] == "logging.md")
    mcp = next(i for i,c in f.candidates.items() if c["source"] == "mcp.md")
    selection = {"selected_ids": [logging, mcp], "gaps": ["Rollback behavior requires confirmation"] if missing else [],
                 "coverage": [{"facet_id": "q1", "status": "supported", "evidence_ids": [logging]},
                              {"facet_id": "q2", "status": "missing" if missing else "supported", "evidence_ids": [] if missing else [mcp]}]}
    commit("docs_evidence", selection)
    commit("docs_benchmark", {"observations": ["Two document sources retrieved"], "limitations": ["No gold labels"]})
    commit("docs_challenge", {"checks": ["Is rollback documented?"], "conflicts": []})
    commit("docs_followup", {"queries": [{"facet_id": "q2", "query": "rollback previous release verification"}]})
    commit("docs_synthesis", copy.deepcopy(selection))
    c = f.candidates[logging]
    answer = {"abstain": False, "unresolved_facets": ["q2"] if missing else [], "claims": [
        {"text": "Logging changes require restarting the service.", "section": SECTIONS[task_type][0],
         "kind": "fact", "facet_ids": ["q1"], "citations": [{"chunk_id": logging, "quote": c["text"]}]}]}
    commit("docs_answer", answer)
    commit("docs_review", {"approved": True, "findings": []})
    result = f.finish(SimpleNamespace(ledger=SimpleNamespace(results=results)), {"approved": True, "reason": "Reviewed"})
    result["team"] = {"roles": [{"role": r, "called": True} for r in
        ("research_leader", "literature_ideation_agent", "experiment_agent", "writer_agent", "auditor_agent")],
        "usage": {"model_calls": 0, "total_tokens": 0, "usage_status": "simulated"}, "is_simulated": True}
    return store, snapshot, f, results, result


def test_model_planned_and_followup_queries_really_expand_local_sources(tmp_path):
    _, _, f = make_flow(tmp_path)
    assert {c["source"] for c in f.candidates.values()} == {"logging.md"}
    plan = {"title": "Rollout", "subquestions": [{"id": "q1", "question": "MCP stdio transport"}]}
    f.validate("docs_scope", plan, {})
    assert "mcp.md" in {c["source"] for c in f.candidates.values()}
    f.validate("docs_followup", {"queries": [{"facet_id": "q1", "query": "rollback previous release"}]}, {"docs_scope": plan})
    assert "restore.md" in {c["source"] for c in f.candidates.values()}
    assert {r["phase"] for r in f.search_trace} == {"initial", "planned", "followup"}
    originals = {c["id"]: c for c in f.store.snapshot(f.snapshot)[1]}
    assert all(all(c[k] == originals[i][k] for k in originals[i]) for i,c in f.candidates.items())


def test_followup_has_its_own_strict_result_contract(tmp_path):
    from scitrace_langchain.document_flow import EVIDENCE
    _, _, flow = make_flow(tmp_path)
    plan = {'title': 'Restart check', 'subquestions': [{'id': 'q1', 'question': 'logging restart'}]}
    context = flow.context_for(EVIDENCE, 'docs_followup', {'docs_scope': plan})
    schema = context['result_schema']
    assert schema['required'] == ['queries'] and schema['additionalProperties'] is False
    assert schema['properties']['queries']['items']['properties']['facet_id']['enum'] == ['q1']
    with pytest.raises(ValueError, match='only'):
        flow.validate('docs_followup', {'queries': [], 'evidence_requests': []}, {'docs_scope': plan})
    flow.validate('docs_followup', {'queries': []}, {'docs_scope': plan})


@pytest.mark.parametrize("task_type", ["research", "implementation"])
def test_partial_report_survives_parent_persistence_backup_and_replay(tmp_path, task_type):
    store, snapshot, f, results, output = complete_flow(tmp_path, task_type, missing=True)
    class NativeSeam:
        def run(self, *args, **kwargs):
            assert kwargs["task_type"] == task_type
            return output
    service = Service(store, team=NativeSeam())
    record = service.ask(snapshot, "logging", mode="team", task_type=task_type)
    assert record["status"] == "success" and record["report_gate"]["ok"]
    assert record["answer"]["unresolved_facets"] == ["q2"]
    assert service.replay(record["id"])["matches_saved_gate"]
    kinds={n['kind'] for n in service.export_graph(record['id'])['nodes']}
    assert {'research_facet','local_search','claim'}.issubset(kinds)
    backup = tmp_path / "backup" / "scitrace.sqlite3"
    store.backup(backup)
    assert Service(Store(backup.parent)).replay(record["id"])["matches_saved_gate"]
    hidden = copy.deepcopy(results["docs_answer"])
    hidden["unresolved_facets"] = []
    assert not f.validate("docs_revise", hidden, results)["application_gate"]["ok"]
    results["docs_revise"] = hidden
    with pytest.raises(ValueError, match="override"):
        f.validate("docs_rereview", {"approved": True, "findings": []}, results)


def test_forged_conflict_and_unbounded_plan_are_rejected(tmp_path):
    _, _, f = make_flow(tmp_path)
    with pytest.raises(ValueError, match="bounded"):
        f.validate("docs_scope", {"title": "Too many", "subquestions": [{"id": f"q{i}", "question": "logging"} for i in range(1,6)]}, {})
    ident = next(iter(f.candidates))
    with pytest.raises(ValueError, match="two real"):
        f.validate("docs_challenge", {"checks": [], "conflicts": [{"description": "Fake conflict", "citations": [
            {"chunk_id": ident, "quote": "This original passage does not exist."},
            {"chunk_id": ident, "quote": "Neither does this contradictory quote."}]}]}, {})


def test_final_selection_retains_both_conflict_sources(tmp_path):
    _, _, f, results, output = complete_flow(tmp_path)
    ids = list(f.candidates)
    results["docs_challenge"]["conflicts"] = [{"description": "Version conditions need review", "citations": [
        {"chunk_id": i, "quote": f.candidates[i]["text"]} for i in ids[:2]]}]
    selection = copy.deepcopy(results["docs_synthesis"])
    selection["selected_ids"] = [ids[0]]
    selection["coverage"] = [{"facet_id": "q1", "status": "supported", "evidence_ids": [ids[0]]},
                             {"facet_id": "q2", "status": "missing", "evidence_ids": []}]
    f.validate("docs_synthesis", selection, results)
    assert selection["selected_ids"] == [ids[0], ids[1]]
    assert selection["conflict_ids_added"] == [ids[1]]


def test_parent_blocks_report_with_hidden_gaps_even_if_worker_approved(tmp_path):
    store, snapshot, _, _, output = complete_flow(tmp_path, missing=True)
    output["proposed_answer"]["unresolved_facets"] = []
    class BadWorker:
        def run(self, *args, **kwargs): return output
    record = Service(store, team=BadWorker()).ask(snapshot,"logging",mode="team",task_type="research")
    assert record["status"] == "blocked" and record["answer"]["abstain"]
    assert {e["code"] for e in record["report_gate"]["errors"]} == {"hidden_evidence_gap"}


def test_api_requires_explicit_team_mode_and_bounds_task_types(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        snapshot = client.post("/api/import",json={"documents":[{"source":"a.md","text":"# Config\nConfiguration lives here."}]}).json()["snapshot_id"]
        base = {"snapshot_id":snapshot,"question":"configuration"}
        assert client.post("/api/ask",json={**base,"task_type":"implementation"}).status_code == 400
        assert client.post("/api/ask",json={**base,"mode":"team","task_type":"execute_commands"}).status_code == 422


@pytest.mark.parametrize('field,value', [('task_type',[]),('coverage',[None]),('checks',None),('gaps','hidden'),('title',None),
                                      ('followup_queries',None),('search_trace',[{}])])
def test_malformed_worker_report_is_rejected_without_crashing(tmp_path,field,value):
    _,_,f,results,output=complete_flow(tmp_path)
    report=copy.deepcopy(output['report'])
    report[field]=value
    assert not validate_report(output['proposed_answer'],report,output['evidence'])['ok']


def test_claim_cannot_report_a_missing_facet_as_a_documented_fact(tmp_path):
    _,_,f,results,output=complete_flow(tmp_path,missing=True)
    answer=copy.deepcopy(output['proposed_answer'])
    answer['claims'][0]['facet_ids']=['q2']
    assert 'claim_for_missing_facet' in {e['code'] for e in validate_report(answer,output['report'],output['evidence'])['errors']}


def test_report_task_type_passes_through_background_api_and_history(tmp_path):
    store,snapshot,_,_,output=complete_flow(tmp_path,task_type='implementation',missing=True)
    class CompletedWorker:
        def run(self,*args,**kwargs):
            assert kwargs['task_type']=='implementation'
            return output
    with TestClient(create_app(store.root,team=CompletedWorker())) as client:
        job=client.post('/api/ask',json={'snapshot_id':snapshot,'question':'logging rollout',
                                       'mode':'team','task_type':'implementation'}).json()
        for _ in range(300):
            state=client.get('/api/jobs/'+job['job_id']).json()
            if state['status'] in {'completed','failed'}:break
            time.sleep(.01)
        assert state['status']=='completed',state
        assert state['task_type']=='implementation'
        record=client.get('/api/records/'+state['result_id']).json()
        assert record['status']=='success' and record['report_gate']['ok']
        assert client.get('/api/answers').json()['items'][0]['task_type']=='implementation'
        assert client.post('/api/replay/'+record['id'],json={}).json()['report_gate']['ok']


def test_large_passage_is_omitted_and_recorded_without_truncating_sources(tmp_path):
    from scitrace_langchain.investigation import CANDIDATE_CHAR_LIMIT
    store=Store(tmp_path)
    snapshot=store.ingest([{'source':'large.md','text':'# Configuration\n'+'configuration '*(CANDIDATE_CHAR_LIMIT//10)}])['snapshot_id']
    f=InvestigationFlow({'store_root':str(tmp_path),'snapshot_id':snapshot,'question':'configuration',
                         'config':RetrievalConfig().to_dict(),'task_type':'research'}, {})
    assert sum(len(c['text']) for c in f.candidates.values())<=CANDIDATE_CHAR_LIMIT
    assert any(r['omitted_chunk_ids'] for r in f.search_trace)
    originals={c['id']:c for c in store.snapshot(snapshot)[1]}
    assert all(all(c[k]==originals[i][k] for k in originals[i]) for i,c in f.candidates.items())


def test_synthesis_retains_both_sides_of_a_validated_conflict(tmp_path):
    store, snapshot, f = make_flow(tmp_path)
    results = {}

    def commit(task, value):
        f.validate(task, value, results)
        results[task] = value

    commit("docs_scope", {"title": "Rollout", "subquestions": [
        {"id": "q1", "question": "logging restart"}, {"id": "q2", "question": "MCP stdio transport"}]})
    logging_id = next(i for i, c in f.candidates.items() if c["source"] == "logging.md")
    mcp_id = next(i for i, c in f.candidates.items() if c["source"] == "mcp.md")
    selection = {"selected_ids": [logging_id, mcp_id], "gaps": [], "coverage": [
        {"facet_id": "q1", "status": "supported", "evidence_ids": [logging_id]},
        {"facet_id": "q2", "status": "supported", "evidence_ids": [mcp_id]}]}
    commit("docs_evidence", copy.deepcopy(selection))
    commit("docs_benchmark", {"observations": ["Two sources retrieved"], "limitations": ["No gold labels"]})
    conflict = {"description": "The two statements may not share one configuration.",
                "citations": [{"chunk_id": logging_id, "quote": f.candidates[logging_id]["text"]},
                              {"chunk_id": mcp_id, "quote": f.candidates[mcp_id]["text"]}]}
    commit("docs_challenge", {"checks": [], "conflicts": [conflict]})
    commit("docs_followup", {"queries": [{"facet_id": "q2", "query": "MCP transport"}]})
    partial = copy.deepcopy(selection)
    partial["selected_ids"] = [logging_id]
    commit("docs_synthesis", partial)
    assert results["docs_synthesis"]["selected_ids"] == [logging_id, mcp_id]
    assert results["docs_synthesis"]["conflict_ids_added"] == [mcp_id]
    assert mcp_id in {c["id"] for c in f.evidence(results)}

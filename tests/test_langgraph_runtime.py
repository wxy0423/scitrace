"""Actual LangChain and StateGraph behavior; explicit no-network chat models."""
import asyncio
import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

from scitrace_langchain.document_flow import DocumentFlow, LEADER, EVIDENCE, ANALYST, WRITER, AUDITOR
from scitrace_langchain.feedback import FeedbackFlow, feedback_gate
from scitrace_langchain.graph_runtime import ResearchGraph, GraphStop
from scitrace_langchain.graph_models import role_tools
from scitrace_langchain.model import ModelSettings
from scitrace_langchain.planning import LeaderPlanning, plan_gate
from scitrace_langchain.retrieval import RetrievalConfig
from scitrace_langchain.service import Service
from scitrace_langchain.store import Store
from scitrace_langchain.team_bridge import limits_from_env
from scitrace_langchain.testing_models import scripted_factory


def run_graph(tmp_path, **options):
    store = Store(tmp_path/'workspace')
    snapshot = Service(store).demo()['snapshot_id']
    root = tmp_path/'graph'
    root.mkdir()
    packet = {'run_id': 'fixture_graph', 'run_root': str(root), 'store_root': str(store.root),
        'snapshot_id': snapshot, 'question': '修改日志配置后是否需要重启服务',
        'config': RetrievalConfig().to_dict(), 'limits': limits_from_env(), 'task_type': 'qa',
        'planning_mode': 'adaptive' if options.get('lean') else 'template', 'test_options': options}
    flow = LeaderPlanning(FeedbackFlow(DocumentFlow(packet, {})), 'qa', packet['limits'])
    graph = ResearchGraph(packet, flow, ModelSettings(), emit=lambda e: None, simulated=True)
    graph.model_factory = scripted_factory(flow, packet)
    try:
        result = asyncio.run(graph.run())
        return result, flow, store, root
    finally:
        graph.ledger.db.close()


def test_five_langchain_agents_run_in_parallel_and_checkpoint_locally(tmp_path):
    result, flow, store, root = run_graph(tmp_path, revision=True)
    team = result['team']
    assert result['approved'] and result['revision_count'] == 1
    assert {r['role'] for r in team['roles'] if r['called']} == {LEADER, EVIDENCE, ANALYST, WRITER, AUDITOR}
    assert team['backend'] == 'langchain-langgraph' and team['task_verification']['verified']
    assert team['parallel']['model_calls_actually_overlapped']
    assert team['parallel']['peak_parallel_specialist_requests'] == 2
    assert team['usage']['model_calls'] == 0 and team['usage']['usage_status'] == 'simulated'
    assert plan_gate(result['leader_plan'], team, 'qa', ceiling=limits_from_env())['ok']
    with sqlite3.connect(root/'checkpoints.sqlite3') as db:
        assert db.execute('SELECT COUNT(*) FROM checkpoints').fetchone()[0] > 5
    byid = {t['task_id']: t for t in team['task_verification']['tasks']}
    for edge in team['task_verification']['dependencies']:
        assert byid[edge['task_id']]['started_ms'] >= byid[edge['depends_on']]['completed_ms']


def test_leader_can_skip_analyst_but_not_auditor(tmp_path):
    result, _, _, _ = run_graph(tmp_path, lean=True)
    called = {r['role'] for r in result['team']['roles'] if r['called']}
    assert called == {LEADER, EVIDENCE, WRITER, AUDITOR}
    assert 'docs_benchmark' not in result['team']['task_graph']
    assert result['approved'] and plan_gate(result['leader_plan'], result['team'], 'qa')['ok']


def test_leader_cannot_replace_user_token_cap_with_a_cost_guess(tmp_path, monkeypatch):
    from scitrace_langchain.testing_models import TaskFixtures
    original = TaskFixtures.result
    def underestimated(self, role, task, context):
        value = original(self, role, task, context)
        if task == 'docs_plan': value['budget']['max_tokens'] = 60000
        return value
    monkeypatch.setattr(TaskFixtures, 'result', underestimated)
    with pytest.raises(GraphStop) as error:
        run_graph(tmp_path)
    assert error.value.code == 'invalid_plan'
    events = [json.loads(line) for line in (tmp_path/'graph/events.jsonl').read_text(encoding='utf-8').splitlines()]
    assert not any(e['type'] == 'model_call_started' and e['role'] != LEADER for e in events)


def test_extra_dependency_serializes_specialists(tmp_path):
    result, _, _, _ = run_graph(tmp_path, serial=True)
    assert result['approved']
    assert not result['team']['parallel']['model_calls_actually_overlapped']
    assert result['team']['task_graph']['docs_benchmark']['depends_on'] == ['docs_evidence']


def test_langchain_read_only_tool_is_actually_executed(tmp_path):
    result, _, _, _ = run_graph(tmp_path, use_read_tool=True)
    events = result['team']['events']
    assert result['approved']
    assert any(e['type'] == 'tool_started' and e['tool_name'] == 'lookup_chunk' for e in events)
    assert result['team']['usage']['framework_model_calls'] > 6


def test_three_feedback_routes_are_source_verified_and_preserved(tmp_path):
    result, _, store, _ = run_graph(tmp_path, feedback=True, revision=True)
    assert result['approved'] and result['revision_count'] == 1
    assert len(result['feedback']['requests']) == len(result['feedback']['responses']) == 3
    chunks = store.snapshot(result['evidence'][0].get('snapshot_id', store.snapshots()[0]['id']))[1]
    assert feedback_gate(result['feedback'], result['evidence'], chunks, result['team'])['ok']
    assert {'docs_initial_evidence', 'docs_writer_evidence', 'docs_writer_update', 'docs_audit_evidence'} <= set(result['team']['graph_tasks_completed'])


def test_bounded_discussion_retains_both_sides_and_unresolved_question(tmp_path):
    result, _, _, _ = run_graph(tmp_path, discussion=True)
    discussion = result['feedback']['discussions'][0]
    assert result['approved'] and discussion['status'] == 'unresolved'
    assert len(discussion['positions']) == len(discussion['replies']) == 2
    assert discussion['unresolved']
    assert {'docs_discuss_analyst', 'docs_discuss_auditor'} <= set(result['team']['graph_tasks_completed'])


@pytest.mark.parametrize('options,code', [
    ({'bad_plan': True}, 'invalid_plan'),
    ({'bad_evidence': True}, 'invalid_handoff'),
    ({'forged_quote': True}, 'invalid_handoff'),
    ({'truncated': True}, 'truncated'),
    ({'usage_tokens': 100000}, 'global_budget'),
    ({'missing_usage': True}, 'missing_usage'),
])
def test_invalid_plan_sources_outputs_or_budget_never_publish(tmp_path, options, code):
    with pytest.raises(GraphStop) as error:
        run_graph(tmp_path, **options)
    assert error.value.code == code
    events = [json.loads(line) for line in (tmp_path/'graph/events.jsonl').read_text(encoding='utf-8').splitlines()]
    assert not any(e['type'] == 'stage_completed' and e.get('stage') == 'docs_finalize' for e in events)
    if code in {'invalid_plan', 'missing_usage'}:
        assert not any(e['type'] == 'model_call_started' and e['role'] != LEADER for e in events)


def test_directed_lookup_tool_cannot_read_a_different_candidate(tmp_path):
    store = Store(tmp_path)
    snapshot = Service(store).demo()['snapshot_id']
    flow = DocumentFlow({'store_root': str(store.root), 'snapshot_id': snapshot,
        'question': '日志', 'config': RetrievalConfig().to_dict()}, {})
    ids = list(flow.candidates)
    tool = role_tools(EVIDENCE, flow, {}, {}, allowed_ids=ids[:1])[0]
    assert tool.invoke({'chunk_id': ids[0]})['found']
    assert not tool.invoke({'chunk_id': ids[1]})['found']
    assert not tool.invoke({'chunk_id': 'chunk_foreign'})['found']


def test_runtime_has_no_jiuwenswarm_sdk_dependency():
    import scitrace_langchain.graph_runtime as runtime
    source = Path(runtime.__file__).read_text(encoding='utf-8')
    assert 'from langgraph.graph import StateGraph' in source
    assert 'openjiuwen' not in source and 'jiuwenswarm' not in source
    assert importlib.util.find_spec('openjiuwen') is None


def test_one_bounded_contract_repair_recovers_and_is_receipted(tmp_path, monkeypatch):
    from scitrace_langchain.testing_models import TaskFixtures
    original = TaskFixtures.result
    calls = {'docs_benchmark': 0}
    def oversized_once(self, role, task, context):
        value = original(self, role, task, context)
        if task == 'docs_benchmark':
            calls['docs_benchmark'] += 1
            if calls['docs_benchmark'] == 1:
                value = {'observations': ['x' * 2001], 'limitations': ['No gold labels']}
        return value
    monkeypatch.setattr(TaskFixtures, 'result', oversized_once)
    result, flow, store, root = run_graph(tmp_path)
    assert result['approved']
    assert calls['docs_benchmark'] == 2
    repairs = result['team']['contract_repairs']
    assert len(repairs) == 1 and repairs[0]['task_id'] == 'docs_benchmark'
    assert repairs[0]['validation_code'] == 'document_list_contract'
    events = [json.loads(line) for line in (root / 'events.jsonl').read_text(encoding='utf-8').splitlines()]
    assert any(e['type'] == 'contract_repair_started' and e['stage'] == 'docs_benchmark' for e in events)
    assert result['team']['task_verification']['verified']

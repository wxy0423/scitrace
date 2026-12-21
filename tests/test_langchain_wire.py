"""Keep real ChatDeepSeek SDK/ToolStrategy; replace HTTP I/O only."""
import asyncio
import json
from pathlib import Path

import httpx

from scitrace_langchain.document_flow import DocumentFlow
from scitrace_langchain.feedback import FeedbackFlow
from scitrace_langchain.graph_models import make_chat
from scitrace_langchain.graph_runtime import ResearchGraph
from scitrace_langchain.model import ModelSettings
from scitrace_langchain.planning import LeaderPlanning
from scitrace_langchain.retrieval import RetrievalConfig
from scitrace_langchain.service import Service
from scitrace_langchain.store import Store
from scitrace_langchain.team_bridge import limits_from_env
from scitrace_langchain.testing_models import TaskFixtures


def test_actual_langchain_deepseek_serialization_toolstrategy_usage_and_revision(tmp_path):
    store = Store(tmp_path/'workspace')
    snapshot = Service(store).demo()['snapshot_id']
    root = tmp_path/'graph'; root.mkdir()
    packet = {'run_id': 'wire_fixture', 'run_root': str(root), 'store_root': str(store.root),
        'snapshot_id': snapshot, 'question': '日志配置是否需要重启', 'config': RetrievalConfig().to_dict(),
        'limits': limits_from_env(), 'task_type': 'qa', 'planning_mode': 'template', 'test_options': {'revision': True}}
    flow = LeaderPlanning(FeedbackFlow(DocumentFlow(packet, {})), 'qa', packet['limits'])
    fixture = TaskFixtures(flow, packet)
    seen = []
    async def run():
        graph = ResearchGraph(packet, flow, ModelSettings(model='wire-fixture', api_key='fixture-no-network'),
            emit=lambda e: None, simulated=True)
        clients = []
        def factory(role, task, context):
            async def respond(request):
                assert request.url.host == 'api.deepseek.com'
                value = json.loads(request.content)
                assert value['thinking'] == {'type': 'disabled'}
                assert value['stream'] is False
                assert value['max_tokens'] > 0
                names = {t['function']['name'] for t in value['tools']}
                assert 'TaskResult' in names
                assert not names & {'build_team', 'member_complete_task', 'create_task'}
                for message in value['messages']:
                    for call in message.get('tool_calls', []):
                        assert isinstance(call['function']['arguments'], str)
                seen.append({'role': role, 'task': task, 'tool_names': names})
                await asyncio.sleep(.03)
                return httpx.Response(200, json={'id': 'wire-'+str(len(seen)), 'object': 'chat.completion',
                    'created': 0, 'model': 'wire-fixture', 'choices': [{'index': 0,
                        'message': {'role': 'assistant', 'content': '', 'tool_calls': [{'id': 'result-'+task,
                            'type': 'function', 'function': {'name': 'TaskResult',
                                'arguments': json.dumps(fixture.result(role, task, context), ensure_ascii=False)}}]},
                        'finish_reason': 'tool_calls'}], 'usage': {'prompt_tokens': 20, 'completion_tokens': 10, 'total_tokens': 30}})
            client = httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False)
            clients.append(client)
            return make_chat(graph.settings, async_client=client)
        graph.model_factory = factory
        try:
            result = await graph.run()
            assert result['approved'] and result['revision_count'] == 1
            assert result['team']['usage']['framework_model_calls'] == len(seen) == 8
            assert result['team']['usage']['total_tokens'] == 30*len(seen)
            assert result['team']['parallel']['model_calls_actually_overlapped']
            assert result['team']['task_verification']['verified']
            assert 'lookup_chunk' in next(c for c in seen if c['task'] == 'docs_evidence')['tool_names']
            assert not any('lookup_chunk' in c['tool_names'] for c in seen if c['role'] == 'writer_agent')
        finally:
            graph.ledger.db.close()
            for client in clients: await client.aclose()
    asyncio.run(run())

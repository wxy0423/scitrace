"""Explicit no-network LangChain chat-model fixture. Never selected by HTTP."""
from __future__ import annotations

import asyncio
import copy
import json
from typing import Any, Callable

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from .document_flow import LEADER, EVIDENCE, ANALYST, WRITER, AUDITOR


class ScriptedChatModel(BaseChatModel):
    result_factory: Callable = Field(exclude=True)
    delay: float = .02
    tool_names: list[str] = Field(default_factory=list)
    usage_tokens: int = 30
    finish_reason: str = 'tool_calls'
    missing_usage: bool = False
    use_read_tool: bool = False
    read_chunk_id: str = ''

    @property
    def _llm_type(self): return 'explicit-offline-fixture'

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):
        names = [t.get('function', t).get('name') if isinstance(t, dict) else t.name for t in tools]
        return self.model_copy(update={'tool_names': names})

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        name = next(n for n in self.tool_names if n == 'TaskResult')
        args = self.result_factory()
        if self.use_read_tool and not any(getattr(m, 'type', '') == 'tool' and getattr(m, 'name', '') == 'lookup_chunk' for m in messages):
            name, args = 'lookup_chunk', {'chunk_id': self.read_chunk_id}
        message = AIMessage(content='', tool_calls=[{'name': name, 'args': args,
            'id': 'fixture_result', 'type': 'tool_call'}],
            response_metadata={'finish_reason': self.finish_reason},
            usage_metadata=None if self.missing_usage else {'input_tokens': self.usage_tokens-10,
                'output_tokens': 10, 'total_tokens': self.usage_tokens})
        return ChatResult(generations=[ChatGeneration(message=message)])

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        await asyncio.sleep(self.delay)
        return self._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


class TaskFixtures:
    def __init__(self, flow, packet):
        self.flow, self.packet = flow, packet
        self.options = packet.get('test_options', {})

    def result(self, role, task, context):
        from .planning import template
        if task == 'docs_plan':
            table = template(self.packet['task_type'])
            lean = self.options.get('lean') and self.packet['task_type'] == 'qa'
            table = {k: v for k, v in table.items() if not lean or v[0] != ANALYST}
            roles = [r for r in (LEADER, EVIDENCE, ANALYST, WRITER, AUDITOR) if not lean or r != ANALYST]
            plan = {'enabled_roles': roles, 'tasks': [{'task_id': k, 'assignee': r,
                'depends_on': [d for d in deps if d in table], 'objective': '依据给定原文完成 ' + k}
                for k, (r, deps) in table.items()], 'budget': {k: self.packet['limits'][k] for k in ('max_calls', 'max_tokens')},
                'reason': '显式离线测试：检查任务权限与独立审查，不能用作真实模型质量评价。'}
            if self.options.get('bad_plan'): plan['enabled_roles'].append('shell_agent')
            if self.options.get('serial'):
                next(t for t in plan['tasks'] if t['task_id'] == 'docs_benchmark')['depends_on'] = ['docs_evidence']
            return plan
        if task == 'docs_finalize': return {'approved': True, 'reason': '显式脚本发布检查，不代表真实研究结论正确。'}
        if self.packet['task_type'] == 'literature_discovery':
            from .scripted_discovery import task_result
            value = task_result(self.flow, task, context.get('upstream_results', {}))
            if self.options.get('wrong_discovery_field') and task == 'docs_answer':
                value['assessments'][0]['citations'][0]['field'] = 'abstract'
            return value
        results = context.get('upstream_results', {})
        if task in {'docs_initial_evidence', 'docs_writer_evidence', 'docs_audit_evidence'}:
            request = context['request']
            chunk = next(iter(context['original_chunks']), None)
            return {'request_id': request['id'], 'status': 'partial' if chunk else 'not_found',
                'answer': chunk['text'] if chunk else '', 'selected_ids': [chunk['id']] if chunk else [],
                'citations': [{'chunk_id': chunk['id'], 'quote': chunk['text']}] if chunk else [],
                'unresolved': ['范围外资料仍待核实']}
        if task in {'docs_discuss_analyst', 'docs_discuss_auditor'}:
            discussion = context['discussion']
            citation = discussion['positions'][0]['citations'][0]
            chunk = next(c for c in context['original_chunks'] if c['id'] == citation['chunk_id'])
            return {'discussion_id': discussion['id'], 'assessment': 'inconclusive', 'position': chunk['text'][:1000],
                'citations': [citation], 'unresolved': ['缺少相同条件下的比较']}
        if self.packet['task_type'] != 'qa':
            value = self.complex_result('docs_answer' if task == 'docs_writer_update' else task, results)
        elif role == EVIDENCE:
            value = {'selected_ids': list(self.flow.candidates)[:self.flow.max_selected], 'gaps': []}
            if self.options.get('bad_evidence'): value['selected_ids'].append('chunk_foreign')
        elif role == ANALYST:
            value = {'observations': ['核对程序提供的真实本地检索列表'], 'limitations': ['无人工标签，不能推断回答准确率']}
        elif role == WRITER:
            selected = context.get('selected_original_chunks', [])
            value = {'abstain': not bool(selected), 'claims': [{'text': selected[0]['text'],
                'citations': [{'chunk_id': selected[0]['id'], 'quote': selected[0]['text']}]}] if selected else []}
            if self.options.get('forged_quote') and value['claims']:
                value['claims'][0]['citations'][0]['quote'] = 'This quotation is never present in any source.'
        else: value = {'approved': True, 'findings': []}
        if task in {'docs_review', 'docs_rereview'}:
            if self.options.get('revision') and task == 'docs_review':
                value = {'approved': False, 'findings': ['显式测试要求一次修订复审']}
        if self.options.get('feedback') and task in {'docs_benchmark', 'docs_answer', 'docs_review'}:
            if task == 'docs_review': value = {'approved': False, 'findings': ['需定向核对现有来源']}
            value['evidence_requests'] = [{'question': '请核对当前原文中的日志条件', 'query': '日志',
                'sources': [], 'kind': 'support'}]
        if self.options.get('discussion') and task == 'docs_benchmark':
            chunks = list(self.flow.candidates.values())[:2]
            value['discussion_request'] = {'question': '这两条原文能否支持同一适用条件？',
                'positions': [{'claim': c['text'][:240], 'citations': [{'chunk_id': c['id'], 'quote': c['text']}]} for c in chunks]}
        return value

    def complex_result(self, task, results):
        flow = self.flow
        task_type = self.packet['task_type']
        if task_type == 'article_review': return self.article_result(task, results)
        if task == 'docs_scope':
            return {'title': '显式资料分析测试', 'subquestions': [{'id': 'q1', 'question': 'fall detection method protocol logging'}]}
        if task in {'docs_evidence', 'docs_synthesis'}:
            selected = list(flow.candidates)[:flow.max_selected]
            return {'selected_ids': selected, 'gaps': ['仅核对所给片段'],
                'coverage': [{'facet_id': 'q1', 'status': 'partial' if selected else 'missing', 'evidence_ids': selected[:1]}]}
        if task == 'docs_followup': return {'queries': [{'facet_id': 'q1', 'query': 'fall detection protocol method'}]}
        if task == 'docs_benchmark': return {'observations': ['核对给定数据与协议'], 'limitations': ['未进行实验验证']}
        if task == 'docs_challenge': return {'checks': ['不同来源不可混淆'], 'conflicts': []}
        if task in {'docs_review', 'docs_rereview'}: return {'approved': True, 'findings': []}
        evidence = flow.evidence(results)
        if task_type == 'evidence_matrix':
            rows = []
            for source in flow.sources:
                chunk = next((c for c in evidence if c['source'] == source), None)
                rows.append({'source': source, 'cells': [{'field_id': f['id'],
                    'status': 'extracted' if chunk and f['id'] != 'unreported' else 'not_found',
                    'value': chunk['text'] if chunk and f['id'] != 'unreported' else '',
                    'citations': [{'chunk_id': chunk['id'], 'quote': chunk['text']}] if chunk and f['id'] != 'unreported' else []}
                    for f in flow.fields]})
            return {'summary': '显式逐来源矩阵，未知项保留。', 'rows': rows}
        from .investigation import SECTIONS
        c = evidence[0] if evidence else None
        return {'abstain': not bool(c), 'claims': [{'text': c['text'], 'section': SECTIONS[task_type][0],
            'kind': 'fact', 'facet_ids': ['q1'], 'citations': [{'chunk_id': c['id'], 'quote': c['text']}]}] if c else [],
            'unresolved_facets': ['q1']}

    def article_result(self, task, results):
        flow = self.flow
        if task == 'docs_scope': return {'title': '示例审校', 'subquestions': [{'id': 'q1', 'question': 'fall detection real world evidence'}]}
        if task in {'docs_evidence', 'docs_synthesis'}:
            ids = list(flow.candidates)[:flow.max_selected]
            return {'selected_ids': ids, 'gaps': [] if ids else ['未提供独立证据'],
                'coverage': [{'facet_id': 'q1', 'status': 'partial' if ids else 'missing', 'evidence_ids': ids[:1]}]}
        if task == 'docs_followup': return {'queries': [{'facet_id': 'q1', 'query': 'fall detection real world'}]}
        if task == 'docs_benchmark':
            return {'issues': [{'id': 'i'+str(n), 'category': h['category'], 'severity': 'warning',
                'paragraph_id': h['paragraph_id'], 'quote': h['quote'], 'reason': h['reason'],
                'evidence_status': 'internal', 'citations': [], 'replacement': h['replacement']}
                for n, h in enumerate(flow.hints, 1)], 'limitations': ['仅为显式软件测试']}
        if task == 'docs_challenge': return {'issues': [], 'limitations': ['未进行外部实证核验'], 'checks': [], 'conflicts': []}
        if task in {'docs_answer', 'docs_revise'}:
            return {'summary': '检查已提供原稿和独立片段，实验真值保留待核实。',
                'issues': copy.deepcopy(results['docs_benchmark']['issues'])}
        return {'approved': True, 'findings': []}


def scripted_factory(flow, packet):
    fixture = TaskFixtures(flow, packet)
    def factory(role, task, context):
        options = packet.get('test_options', {})
        return ScriptedChatModel(result_factory=lambda: fixture.result(role, task, context),
            delay=.15 if role in {EVIDENCE, ANALYST} else .02,
            finish_reason='length' if options.get('truncated') and role == WRITER else 'tool_calls',
            usage_tokens=options.get('usage_tokens', 30), missing_usage=bool(options.get('missing_usage')),
            use_read_tool=bool(options.get('use_read_tool')) and role == EVIDENCE and task == 'docs_evidence',
            read_chunk_id=next(iter(getattr(flow, 'candidates', {})), ''))
    return factory

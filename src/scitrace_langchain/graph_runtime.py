"""Event-driven StateGraph with parallel Send branches and persisted receipts."""
from __future__ import annotations

import asyncio
import copy
import json
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, TypedDict

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import StateGraph, START, END
from langgraph.types import Send

from .document_flow import LEADER, EVIDENCE, ANALYST, WRITER, AUDITOR
from .graph_models import invoke_role, make_chat, role_tools
from .model import native_output_limits
from .planning import check_plan, template

ROLES = {LEADER: ('Research Leader', '规划、权限与预算、协调与最终发布'),
    EVIDENCE: ('Evidence Agent', '原文选择、定向补证和实际检索请求'),
    ANALYST: ('Retrieval Analyst', '子问题、查询计划、检索诊断与条件分析'),
    WRITER: ('Writer Agent', '有引用的回答、矩阵、审校报告与限定修订'),
    AUDITOR: ('Auditor Agent', '独立检查来源、条件、冲突与发布门禁')}


class GraphStop(RuntimeError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def merge_outputs(left, right):
    if set(left) & set(right): raise GraphStop('duplicate_result', '同一任务不能重复提交结果')
    return {**left, **right}


class GraphState(TypedDict, total=False):
    task_id: str
    results: dict
    raw_outputs: Annotated[dict, merge_outputs]
    completed: list[str]
    ready: list[str]
    finished: bool
    task_graph: dict
    final: dict


class GraphLedger:
    def __init__(self, packet, emit, simulated=False):
        self.limits, self.emit, self.simulated = dict(packet['limits']), emit, simulated
        self.root = Path(packet['run_root'])
        self.started = time.monotonic()
        self.events, self.calls, self.results, self.handoffs, self.validation = [], {}, {}, [], {}
        self.table, self.completed, self.intervals = {}, set(), {}
        self.failure = None
        self.repairs = []
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.root / 'tasks.sqlite3')
        self.db.executescript('''CREATE TABLE tasks(task_id TEXT PRIMARY KEY, assignee TEXT, status TEXT,
            started_ms REAL, completed_ms REAL); CREATE TABLE edges(task_id TEXT, depends_on TEXT,
            PRIMARY KEY(task_id,depends_on));''')

    def event(self, kind, **payload):
        with self.lock:
            event = {'type': kind, 'elapsed_ms': round((time.monotonic()-self.started)*1000, 3), **payload}
            self.events.append(event)
            with (self.root / 'events.jsonl').open('a', encoding='utf-8') as out:
                out.write(json.dumps(event, ensure_ascii=False) + '\n')
            self.emit(event)
            return event

    def usage(self):
        calls = list(self.calls.values())
        reported = all(c.get('usage_status') in {'reported', 'simulated'} for c in calls)
        return {'model_calls': 0 if self.simulated else len(calls), 'framework_model_calls': len(calls),
            'input_tokens': sum(c.get('input_tokens', 0) for c in calls) if reported else None,
            'output_tokens': sum(c.get('output_tokens', 0) for c in calls) if reported else None,
            'total_tokens': sum(c.get('total_tokens', 0) for c in calls) if reported else None,
            'observed_total_tokens': sum(c.get('total_tokens', 0) for c in calls),
            'usage_status': 'simulated' if self.simulated else 'provider_reported' if reported else 'incomplete',
            'model_seconds': round(sum(c.get('seconds', 0) for c in calls), 6)}

    def begin_call(self, ident, role, task):
        with self.lock:
            if self.failure: raise GraphStop('already_stopped', '本次图运行已经停止')
            if len(self.calls) >= self.limits['max_calls'] or self.usage()['observed_total_tokens'] >= self.limits['max_tokens']:
                raise GraphStop('global_budget', 'LangGraph 达到调用或已观察 Token 上限')
            quota = self.limits['leader_calls'] if role == LEADER else self.limits['specialist_calls']
            if sum(c['role'] == role for c in self.calls.values()) >= quota:
                raise GraphStop('role_budget', '角色达到请求次数上限')
            self.calls[ident] = {'call_id': ident, 'role': role, 'stage': task, 'task_id': task,
                'started_ms': round((time.monotonic()-self.started)*1000, 3), 'usage_status': 'pending'}
            self.event('model_call_started', **self.calls[ident])

    def end_call(self, ident, message):
        with self.lock:
            call = self.calls[ident]
            call['completed_ms'] = round((time.monotonic()-self.started)*1000, 3)
            call['seconds'] = (call['completed_ms']-call['started_ms'])/1000
            finish = message.response_metadata.get('finish_reason')
            usage = message.usage_metadata
            if usage:
                call.update(input_tokens=usage['input_tokens'], output_tokens=usage['output_tokens'],
                    total_tokens=usage['total_tokens'], usage_status='simulated' if self.simulated else 'reported')
            else: call['usage_status'] = 'missing'
            call['finish_reason'] = finish
            self.event('model_call_completed', **call)
            if finish in {'length', 'max_tokens'}: raise GraphStop('truncated', '角色输出被截断，未自动重试')
            if not usage: raise GraphStop('missing_usage', '模型未返回用量，已停止后续请求')
            if any(type(usage.get(k)) is not int or usage[k] < 0 for k in ('input_tokens', 'output_tokens', 'total_tokens')):
                raise GraphStop('invalid_usage', '模型用量不是有效的非负整数')
            if self.usage()['observed_total_tokens'] > self.limits['max_tokens']:
                raise GraphStop('global_budget', '已观察 Token 超出上限；包含并发在途回执')

    def fail_call(self, ident):
        if ident in self.calls:
            self.calls[ident].update(usage_status='failed', completed_ms=round((time.monotonic()-self.started)*1000, 3))

    def add_tasks(self, batch):
        allowed = getattr(self, 'allowed_tasks', {})
        for task, (role, deps) in batch.items():
            if task in self.table or role not in ROLES or (allowed and allowed.get(task) != role):
                raise GraphStop('task_permissions', '任务重复或执行角色越权')
            if any(dep not in self.table and dep not in batch for dep in deps):
                raise GraphStop('foreign_dependency', '任务引用未知依赖')
        table = {**self.table, **batch}
        visited = set()
        while len(visited) < len(table):
            ready = {k for k, (_, deps) in table.items() if k not in visited and set(deps) <= visited}
            if not ready: raise GraphStop('dependency_cycle', '任务依赖包含环')
            visited |= ready
        for task, (role, deps) in batch.items():
            self.table[task] = (role, tuple(deps))
            self.db.execute('INSERT INTO tasks VALUES(?,?,?,NULL,NULL)', (task, role, 'pending'))
            self.db.executemany('INSERT INTO edges VALUES(?,?)', [(task, dep) for dep in deps])
        self.db.commit()

    def report(self):
        calls = list(self.calls.values())
        roles = []
        for role, (name, description) in ROLES.items():
            selected = [c for c in calls if c['role'] == role]
            roles.append({'role': role, 'name': name, 'responsibility': description, 'called': bool(selected),
                'model_calls': len(selected), 'total_tokens': sum(c.get('total_tokens', 0) for c in selected)
                    if all(c.get('usage_status') in {'reported', 'simulated'} for c in selected) else None,
                'seconds': sum(c.get('seconds', 0) for c in selected),
                'enabled_for_tasks': role in getattr(self, 'enabled_roles', ROLES)})
        tasks = [dict(zip(('task_id', 'assignee', 'status', 'started_ms', 'completed_ms'), row))
            for row in self.db.execute('SELECT * FROM tasks')]
        dependencies = [{'task_id': task, 'depends_on': dep, 'resolved': dep in self.completed}
            for task, dep in self.db.execute('SELECT * FROM edges')]
        verified = bool(tasks) and all(t['status'] == 'completed' for t in tasks) and all(e['resolved'] for e in dependencies)
        pairs, specialist_pairs, intervals = [], [], []
        for i, left in enumerate(calls):
            if left['role'] == LEADER or 'completed_ms' not in left: continue
            intervals.extend([(left['started_ms'], 1), (left['completed_ms'], -1)])
            for right in calls[i+1:]:
                if right['role'] in {LEADER, left['role']} or 'completed_ms' not in right: continue
                overlap = min(left['completed_ms'], right['completed_ms'])-max(left['started_ms'], right['started_ms'])
                if overlap <= 0: continue
                pair = {'roles': [left['role'], right['role']], 'call_ids': [left['call_id'], right['call_id']], 'overlap_ms': overlap}
                specialist_pairs.append(pair)
                if {left['role'], right['role']} == {EVIDENCE, ANALYST}: pairs.append(pair)
        active = peak = 0
        for _, delta in sorted(intervals): active += delta; peak = max(peak, active)
        a, b = (self.intervals.get(k, {}) for k in ('docs_evidence', 'docs_benchmark'))
        overlap = max(0, min(a.get('completed_ms', 0), b.get('completed_ms', 0))-max(a.get('started_ms', 0), b.get('started_ms', 0)))
        return {'backend': 'langchain-langgraph', 'execution_mode': 'langgraph_stategraph',
            'execution_path': 'StateGraph → Send role branches → LangChain create_agent → ToolStrategy → commit → dependency events',
            'is_simulated': self.simulated, 'roles': roles, 'calls': calls, 'events': self.events,
            'handoffs': self.handoffs, 'contract_repairs': list(self.repairs),
            'usage': self.usage(), 'failure': self.failure,
            'graph_tasks_completed': sorted(self.completed),
            'task_graph': {k: {'role': r, 'depends_on': list(d)} for k, (r, d) in self.table.items()},
            'task_verification': {'backend': 'langgraph-sqlite', 'verified': verified, 'tasks': tasks, 'dependencies': dependencies},
            'parallel': {'task_overlap_ms': overlap, 'model_calls_actually_overlapped': bool(pairs),
                'model_call_overlap_pairs': pairs, 'specialist_model_overlap_pairs': specialist_pairs,
                'peak_parallel_specialist_requests': peak, 'task_intervals': self.intervals},
            'checkpoint': {'backend': 'AsyncSqliteSaver', 'thread_id': self.root.name,
                'resume_enabled': False, 'scope': 'local persisted graph state; no automatic replay of paid calls'}}


class ResearchGraph:
    def __init__(self, packet, flow, settings, *, emit, simulated=False, model_factory=None):
        self.packet, self.flow, self.settings = packet, flow, settings
        self.ledger = GraphLedger(packet, emit, simulated)
        self.model_factory = model_factory
        self.simulated = simulated
        self.output_limits = native_output_limits(flow.payloads)

    def model(self, role, task, context):
        if self.model_factory: return self.model_factory(role, task, context)
        return make_chat(self.settings, max_tokens=self.output_limits.get(role, 4096))

    async def call(self, role, task, payload, context, tools=()):
        async with asyncio.timeout(self.ledger.limits['stage_seconds']):
            return await invoke_role(self.model(role, task, context), role=role, task=task, payload=payload,
                context=context, ledger=self.ledger, tools=tools)

    async def plan(self, state):
        policy = self.flow.policy() if getattr(self.flow, 'planning_enabled', False) else {
            'task_slots': [{'task_id': k, 'assignee': r, 'depends_on': list(d)} for k, (r, d) in template(self.packet['task_type']).items()]}
        properties = {'enabled_roles': {'type': 'array', 'items': {'type': 'string', 'enum': list(ROLES)}},
            'tasks': {'type': 'array', 'items': {'type': 'object', 'properties': {
                'task_id': {'type': 'string'}, 'assignee': {'type': 'string'},
                'depends_on': {'type': 'array', 'items': {'type': 'string'}}, 'objective': {'type': 'string'}},
                'required': ['task_id', 'assignee', 'depends_on', 'objective']}},
            'budget': {'type': 'object', 'properties': {'max_calls': {'type': 'integer'},
                'max_tokens': {'type': 'integer', 'const': self.packet['limits']['max_tokens']}},
                'required': ['max_calls', 'max_tokens']}, 'reason': {'type': 'string'}}
        self.ledger.event('stage_started', stage='docs_plan', role=LEADER)
        plan = await self.call(LEADER, 'docs_plan', {'question': self.packet['question'], 'policy': policy,
            'limits': self.ledger.limits, 'planning_mode': self.packet['planning_mode']},
            {'contract': 'Choose roles and exact task slots within the policy. Keep all five roles in template mode; '
                'only qa/adaptive may omit Analyst. Preserve required edges, reserve calls for feedback and one revision. '
                'Budget max_calls >= 4 + 2*task count and no greater than limits.max_calls. '
                'Copy limits.max_tokens exactly: the Token safety ceiling is application-owned, not a cost estimate. '
                'Do not reduce it based on task simplicity; tool schemas, repeated context and bounded repair also consume input Tokens.',
                'result_schema': {'type': 'object', 'properties': properties, 'required': list(properties)}})
        try: table = check_plan(plan, self.packet['task_type'], self.ledger.limits)
        except ValueError as exc:
            raise GraphStop('invalid_plan', 'Leader 计划未通过权限、依赖或预算检查：' + str(exc)) from None
        if plan['budget']['max_tokens'] != self.packet['limits']['max_tokens']:
            raise GraphStop('invalid_plan', 'Leader 必须保留用户配置的 Token 安全上限')
        if self.packet['planning_mode'] == 'template' and set(plan['enabled_roles']) != set(ROLES):
            raise GraphStop('invalid_plan', '固定模板必须保留五角色')
        if getattr(self.flow, 'planning_enabled', False): self.flow.accept_plan(plan)
        self.ledger.plan = plan
        self.ledger.enabled_roles = plan['enabled_roles']
        self.ledger.allowed_tasks = getattr(self.flow, 'allowed_tasks', {k: r for k, (r, _) in table.items()})
        self.ledger.limits.update(plan['budget'])
        self.ledger.event('leader_plan_accepted', plan=plan)
        self.ledger.handoffs.append({'stage': 'docs_plan', 'role': LEADER, 'result': plan, 'role_output_verified': True})
        self.ledger.event('stage_completed', stage='docs_plan', role=LEADER)
        return {'results': {}, 'completed': [], 'raw_outputs': {}, 'finished': False}

    async def dispatch(self, state):
        ledger = self.ledger
        batch = self.flow.next_batch(set(ledger.table), ledger.completed, ledger.results)
        if batch: ledger.add_tasks(batch)
        ready = [k for k, (_, deps) in ledger.table.items() if k not in ledger.completed and set(deps) <= ledger.completed]
        finished = self.flow.ready_to_finish(set(ledger.table), ledger.completed, ledger.results)
        if not ready and not finished: raise GraphStop('dependency_deadlock', '图中没有可执行任务，且发布条件未满足')
        owners = [ledger.table[t][0] for t in ready]
        if len(set(owners)) != len(owners): raise GraphStop('role_collision', '同一角色不能并行执行两个交接任务')
        return {'ready': ready, 'finished': finished, 'task_graph': {k: [r, list(d)] for k, (r, d) in ledger.table.items()}}

    def route(self, state):
        if state['finished']: return 'finalize'
        return [Send(self.ledger.table[task][0], {'task_id': task, 'results': copy.deepcopy(self.ledger.results)}) for task in state['ready']]

    def task_payload(self, task, role):
        # A feedback reply's narrow candidates supersede the initial role pool.
        if task in {'docs_initial_evidence', 'docs_writer_evidence', 'docs_audit_evidence',
                'docs_discuss_analyst', 'docs_discuss_auditor'}:
            return {}
        return copy.deepcopy(self.flow.payloads.get(role, {}))

    async def work(self, state):
        task = state['task_id']
        role = self.ledger.table[task][0]
        start = (time.monotonic()-self.ledger.started)*1000
        self.ledger.intervals[task] = {'role': role, 'started_ms': start}
        self.ledger.db.execute('UPDATE tasks SET status=?,started_ms=? WHERE task_id=?', ('running', start, task))
        self.ledger.db.commit()
        self.ledger.event('stage_started', stage=task, role=role)
        context = self.flow.context_for(role, task, state['results'])
        visible_validation = {k: v for k, v in self.ledger.validation.items()
            if k in {'docs_answer', 'docs_writer_update', 'docs_revise'}}
        context['application_validation'] = copy.deepcopy(visible_validation)
        if role in {WRITER, AUDITOR} and hasattr(self.flow, 'evidence'):
            try: context['selected_original_chunks'] = copy.deepcopy(self.flow.evidence(state['results']))
            except KeyError: pass
        output = await self.call(role, task, self.task_payload(task, role), context,
            role_tools(role, self.flow, state['results'], visible_validation,
                allowed_ids=context.get('request', {}).get('search', {}).get('candidate_ids')))
        self.ledger.intervals[task]['completed_ms'] = (time.monotonic()-self.ledger.started)*1000
        return {'raw_outputs': {task: output}}

    @staticmethod
    def handoff_failure(task, exc):
        return {'code': 'invalid_handoff', 'task_id': task,
            'validation_code': getattr(exc, 'code', 'contract_rejected'), 'field': getattr(exc, 'field', 'result'),
            'reason': str(exc)[:300]}

    def repair_allowed(self, task):
        if any(repair['task_id'] == task for repair in self.ledger.repairs): return False
        # FeedbackFlow stores synthesis responses before delegating validation,
        # so a second validation of that task is not idempotent.
        if task == 'docs_synthesis' and getattr(self.flow, 'requests', None): return False
        return True

    async def repair_handoff(self, task, role, exc):
        """One visible, budgeted repair for a rejected handoff contract.

        Provider errors, truncation and budget failures still stop at once. A
        contract violation is often a formatting slip in an otherwise
        completed task: re-run that single task with the validator's message,
        record the attempt in the receipt, and validate the new result just as
        strictly before storing or publishing anything.
        """
        ledger = self.ledger
        record = {'task_id': task, 'role': role,
            'validation_code': getattr(exc, 'code', 'contract_rejected'),
            'field': getattr(exc, 'field', 'result'), 'reason': str(exc)[:300]}
        ledger.repairs.append(record)
        ledger.event('contract_repair_started', stage=task, **record)
        context = self.flow.context_for(role, task, ledger.results)
        visible = {k: v for k, v in ledger.validation.items()
            if k in {'docs_answer', 'docs_writer_update', 'docs_revise'}}
        context['application_validation'] = copy.deepcopy(visible)
        if role in {WRITER, AUDITOR} and hasattr(self.flow, 'evidence'):
            try: context['selected_original_chunks'] = copy.deepcopy(self.flow.evidence(ledger.results))
            except KeyError: pass
        context['contract_repair'] = ('The previous result for this exact task failed the application contract: '
            + str(exc)[:300] + '. Submit one corrected structured result for the same task. '
            'Do not invent evidence, quotes or fields; keep the same scope and bounds.')
        return await self.call(role, task, self.task_payload(task, role), context,
            role_tools(role, self.flow, ledger.results, visible,
                allowed_ids=context.get('request', {}).get('search', {}).get('candidate_ids')))

    async def commit(self, state):
        ledger = self.ledger
        for task in state['ready']:
            value = state['raw_outputs'][task]
            role = ledger.table[task][0]
            try:
                checked = self.flow.validate(task, value, ledger.results)
            except (ValueError, TypeError, KeyError) as exc:
                if not self.repair_allowed(task):
                    ledger.failure = self.handoff_failure(task, exc)
                    raise GraphStop('invalid_handoff', '角色交接未通过合同或来源检查，未发布答案') from None
                value = await self.repair_handoff(task, role, exc)
                try:
                    checked = self.flow.validate(task, value, ledger.results)
                except (ValueError, TypeError, KeyError) as exc2:
                    ledger.failure = self.handoff_failure(task, exc2)
                    raise GraphStop('invalid_handoff', '角色交接在限定一次修复后仍未通过合同或来源检查，未发布答案') from None
            ledger.results[task] = copy.deepcopy(value)
            ledger.validation[task] = checked
            ledger.completed.add(task)
            ledger.handoffs.append({'stage': task, 'role': role, 'result': copy.deepcopy(value),
                'role_output_verified': True, 'validation': copy.deepcopy(checked)})
            end = (time.monotonic()-ledger.started)*1000
            ledger.db.execute('UPDATE tasks SET status=?,completed_ms=? WHERE task_id=?', ('completed', end, task))
            ledger.db.commit()
            ledger.event('stage_completed', stage=task, role=role)
        return {'results': copy.deepcopy(ledger.results), 'completed': sorted(ledger.completed)}

    async def finalize(self, state):
        current = self.ledger.results.get('docs_rereview', self.ledger.results.get('docs_review', {}))
        context = {'contract': 'Approve only if current independent audit and application gates pass. '
            'A revision supersedes the first draft, but unresolved defects cannot be ignored.',
            'result_schema': {'type': 'object', 'properties': {'approved': {'type': 'boolean'}, 'reason': {'type': 'string'}},
                'required': ['approved', 'reason']}}
        self.ledger.event('stage_started', stage='docs_finalize', role=LEADER)
        latest = next((k for k in ('docs_revise', 'docs_writer_update', 'docs_answer') if k in self.ledger.results), None)
        payload = {'current_audit': current, 'current_application_validation': self.ledger.validation.get(latest),
            'completed': sorted(self.ledger.completed)}
        if self.packet['task_type'] == 'literature_discovery':
            payload['release_checks'] = self.flow.context_for(LEADER, 'docs_finalize', self.ledger.results).get('release_checks')
        value = await self.call(LEADER, 'docs_finalize', payload, context)
        if type(value.get('approved')) is not bool or not isinstance(value.get('reason'), str):
            raise GraphStop('invalid_release', 'Leader 发布决定格式错误')
        self.ledger.handoffs.append({'stage': 'docs_finalize', 'role': LEADER, 'result': value, 'role_output_verified': True})
        self.ledger.event('stage_completed', stage='docs_finalize', role=LEADER)
        return {'final': value}

    async def run(self):
        builder = StateGraph(GraphState)
        builder.add_node('plan', self.plan)
        builder.add_node('dispatch', self.dispatch)
        builder.add_node('commit', self.commit)
        builder.add_node('finalize', self.finalize)
        for role in ROLES:
            if role != LEADER:
                builder.add_node(role, self.work)
                builder.add_edge(role, 'commit')
        builder.add_edge(START, 'plan')
        builder.add_edge('plan', 'dispatch')
        builder.add_conditional_edges('dispatch', self.route, ['finalize', EVIDENCE, ANALYST, WRITER, AUDITOR])
        builder.add_edge('commit', 'dispatch')
        builder.add_edge('finalize', END)
        async with AsyncSqliteSaver.from_conn_string(str(self.ledger.root / 'checkpoints.sqlite3')) as saver:
            graph = builder.compile(checkpointer=saver)
            async with asyncio.timeout(self.packet['limits']['timeout_seconds']-3):
                state = await graph.ainvoke({}, config={'configurable': {'thread_id': self.packet['run_id']}, 'recursion_limit': 128})
        result = self.flow.finish(SimpleNamespace(ledger=self.ledger), state['final'])
        result['team'] = self.ledger.report()
        return result

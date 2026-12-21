"""Leader-authored task plans checked against a domain capability template.

The roster is a five-role template. Activation means permission to execute
tasks, not permission to invent agents, tools, URLs or arbitrary Python code.
"""
from __future__ import annotations

import copy

from .document_flow import LEADER, EVIDENCE, ANALYST, WRITER, AUDITOR

PROTOCOL = 'leader-plan-v1'
ROLES = {LEADER, EVIDENCE, ANALYST, WRITER, AUDITOR}


def template(task_type):
    if task_type == 'literature_discovery':
        from .paper_discovery import DISCOVERY_DAG
        return dict(DISCOVERY_DAG)
    if task_type == 'qa':
        return {'docs_evidence': (EVIDENCE, ()), 'docs_benchmark': (ANALYST, ()),
                'docs_answer': (WRITER, ('docs_evidence', 'docs_benchmark')),
                'docs_review': (AUDITOR, ('docs_answer',))}
    from .investigation import INVESTIGATION_DAG
    return dict(INVESTIGATION_DAG)


def check_plan(plan, task_type, limits):
    if not isinstance(plan, dict) or set(plan) != {'enabled_roles', 'tasks', 'budget', 'reason'}:
        raise ValueError('计划需要 enabled_roles/tasks/budget/reason')
    roles = plan['enabled_roles']
    mandatory = ROLES - ({ANALYST} if task_type == 'qa' else set())
    if (not isinstance(roles, list) or any(not isinstance(r, str) for r in roles)
            or len(roles) != len(set(roles)) or not mandatory <= set(roles) <= ROLES):
        raise ValueError('角色超出模板或缺少证据、写作、独立审核；复杂任务还需要 Analyst')
    if not isinstance(plan['reason'], str) or not 1 <= len(plan['reason'].strip()) <= 1200:
        raise ValueError('计划需要简短选择依据')
    expected = {k:v for k,v in template(task_type).items() if v[0] in roles}
    expected = {k:(r, tuple(d for d in deps if d in expected)) for k,(r,deps) in expected.items()}
    tasks = plan['tasks']
    if not isinstance(tasks, list) or len(tasks) != len(expected):
        raise ValueError('任务数量不符合所选角色的能力模板')
    table = {}
    for t in tasks:
        if not isinstance(t, dict) or set(t) != {'task_id', 'assignee', 'depends_on', 'objective'}:
            raise ValueError('任务需要固定 ID、执行者、依赖和具体目标')
        ident, owner, deps = t['task_id'], t['assignee'], t['depends_on']
        if (not isinstance(ident, str) or ident not in expected or ident in table or owner != expected[ident][0]
                or not isinstance(deps, list) or any(not isinstance(d,str) or d not in expected for d in deps)
                or len(deps) != len(set(deps)) or not set(expected[ident][1]) <= set(deps)
                or not isinstance(t['objective'], str) or not 1 <= len(t['objective'].strip()) <= 600):
            raise ValueError('计划违反任务权限或必需依赖')
        table[ident] = (owner, tuple(deps))
    done = set()
    while len(done) < len(table):
        ready = {k for k,(_,d) in table.items() if k not in done and set(d) <= done}
        if not ready: raise ValueError('计划依赖包含环')
        done |= ready
    budget = plan['budget']
    if not isinstance(budget, dict) or set(budget) != {'max_calls', 'max_tokens'}:
        raise ValueError('计划需要调用与 Token 上限')
    for key, minimum in [('max_calls', 4 + 2*len(tasks)), ('max_tokens', 5000)]:
        if type(budget[key]) is not int or not minimum <= budget[key] <= limits[key]:
            raise ValueError('计划预算不足或超过用户配置的上限')
    return table


class LeaderPlanning:
    def __init__(self, flow, task_type, limits):
        self.flow, self.task_type, self.limits = flow, task_type, dict(limits)
        self.plan = None
        self.plan_rejection = None
        self.planning_enabled = True

    def __getattr__(self, name): return getattr(self.flow, name)

    def policy(self):
        from .model import native_output_limits
        return {'protocol':PROTOCOL, 'role_templates':sorted(ROLES),
                'optional_roles':[ANALYST] if self.task_type == 'qa' else [],
                'task_slots':[{'task_id':k,'assignee':r,'depends_on':list(d)} for k,(r,d) in template(self.task_type).items()],
                'budget_ceiling':{k:self.limits[k] for k in ('max_calls','max_tokens')},
                'input_limits':{k:self.flow.payloads[EVIDENCE][k] for k in ('max_selected','document_scope') if k in self.flow.payloads[EVIDENCE]},
                'per_response_output_limits':native_output_limits(self.flow.payloads),
                'role_scope':{'Evidence':'Select original chunks and report gaps; the output contract determines the fields.',
                    'Analyst':'Interpret measured retrieval and supplied original chunks; no independent experimental verification.',
                    'Writer':'Write the bounded answer/report using selected evidence.',
                    'Auditor':'Independently audit the proposed answer against original evidence.'},
                'rules':'Submit the complete plan through TaskResult. Choose enabled_roles including Leader/Evidence/Writer/Auditor. '
                        'For qa Analyst is optional: omit docs_benchmark and its edges when unnecessary. '
                        'All other tasks require all five roles. Write a specific objective for every task slot. '
                        'You may add dependencies (e.g. serialize investigation), but never remove required edges or create cycles. '
                        'Budget needs max_calls >= 4 + 2 * task count within the call ceiling. '
                        'Copy budget_ceiling.max_tokens exactly; the application owns this hard Token cap. '
                        'reserve enough for coordination, feedback and one revision. Do not claim a budget is sufficient without a cost estimate. '
                        'Plain summaries do not by themselves require an Analyst; use it only for substantive comparison or diagnostics. '
                        'Task objectives must conform to each role output contract; do not invent an additional digest/table format. '
                        'No arbitrary tools, members or tasks.'}

    def accept_plan(self, plan):
        if self.plan is not None: raise ValueError('计划已经锁定')
        try:table = check_plan(plan, self.task_type, self.limits)
        except ValueError as exc:
            # check_plan uses fixed application messages, never model text.
            self.plan_rejection={'reason':str(exc),'task_count':len(plan.get('tasks',[])) if isinstance(plan,dict) and isinstance(plan.get('tasks'),list) else None}
            raise
        self.plan = copy.deepcopy(plan)
        self.flow.initial_dag = {k:v for k,v in table.items() if k not in {'docs_answer','docs_review'}}
        self.flow.dag = self.flow.initial_dag
        self.flow.allowed_tasks = {k:r for k,r in self.flow.allowed_tasks.items() if r in plan['enabled_roles']}
        self.flow.leader_plan = self.plan
        return table

    def next_batch(self, created, completed, results):
        if self.plan is None:return {}
        table = self.flow.next_batch(created, completed, results)
        # Keep the Leader's reviewed dependency choices for all planned slots.
        definitions = {t['task_id']:t for t in self.plan['tasks']}
        return {k:(r,tuple(dict.fromkeys((*d,*definitions.get(k,{}).get('depends_on',[])))))
                for k,(r,d) in table.items()}

    def context_for(self, role, task, results):
        value = self.flow.context_for(role, task, results)
        definition = next((t for t in self.plan['tasks'] if t['task_id']==task),None) if self.plan else None
        if definition:value['leader_objective']=definition['objective']
        return value

    def report_plan(self):
        return {'protocol':PROTOCOL,'task_type':self.task_type,'proposal':copy.deepcopy(self.plan),
                **({'rejection':copy.deepcopy(self.plan_rejection)} if self.plan_rejection else {}),
                'budget_ceiling':{k:self.limits[k] for k in ('max_calls','max_tokens')},
                'activation_scope':'task_execution; five templates remain registered'}

    def finish(self, team, final):
        result = self.flow.finish(team, final)
        result['leader_plan'] = self.report_plan()
        return result


def plan_gate(report, team, task_type, *, ceiling=None):
    if report is None:return None
    try:
        if report['protocol'] != PROTOCOL or report['task_type'] != task_type:raise ValueError('protocol')
        plan = report['proposal']
        check_plan(plan, task_type, report['budget_ceiling'])
        if ceiling is not None:check_plan(plan,task_type,ceiling)
        receipt = [e for e in team.get('events',[]) if e.get('type') == 'leader_plan_accepted']
        if len(receipt)!=1 or receipt[0].get('plan')!=plan:raise ValueError('receipt')
        completed = set()
        for e in team.get('events',[]):
            if e.get('type')=='stage_completed':completed.add(e.get('stage'))
        if not {t['task_id'] for t in plan['tasks']} <= completed:raise ValueError('unfinished')
        tasks={t['task_id']:t for t in plan['tasks']}
        for h in team.get('handoffs',[]):
            if h.get('stage') in tasks and h.get('role')!=tasks[h['stage']]['assignee']:raise ValueError('owner')
        graph=team.get('task_graph',{})
        for ident,t in tasks.items():
            actual=graph.get(ident,{})
            if actual.get('role')!=t['assignee'] or not set(t['depends_on'])<=set(actual.get('depends_on',[])):raise ValueError('planned_edges')
        native=team.get('task_verification') or {}
        if not native.get('verified') or {t['task_id'] for t in native.get('tasks',[])}!=set(graph):raise ValueError('native_receipt')
        for t in native['tasks']:
            if t['status']!='completed' or t['assignee']!=graph[t['task_id']]['role']:raise ValueError('native_task')
        edges={(k,d) for k,v in graph.items() for d in v['depends_on']}
        if {(e['task_id'],e['depends_on']) for e in native.get('dependencies',[])}!=edges or any(not e['resolved'] for e in native.get('dependencies',[])):raise ValueError('native_edges')
        # Parent-side receipts cannot promote a template role that was skipped.
        if any(h.get('role') not in plan['enabled_roles'] for h in team.get('handoffs',[]) if h.get('stage') not in {'docs_plan','docs_finalize'}):raise ValueError('inactive')
    except (ValueError,KeyError,TypeError,AttributeError):
        return {'ok':False,'errors':[{'code':'invalid_leader_plan'}]}
    return {'ok':True,'errors':[],'scope':'权限、任务依赖与配置预算；不证明计划最优'}

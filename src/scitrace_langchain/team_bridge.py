"""LangGraph worker boundary. No JiuwenSwarm or openJiuwen dependency."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
from uuid import uuid4

PREFIX = 'SCITRACE_LANGGRAPH_EVENT\t'


class TeamFailure(RuntimeError):
    def __init__(self, message, result):
        self.result = result
        super().__init__(message)


def limits_from_env():
    values = {}
    for name, default, low, high in [('max_calls', 64, 5, 64), ('max_tokens', 240000, 5000, 500000),
            ('timeout_seconds', 600, 30, 1800), ('stage_seconds', 120, 10, 300)]:
        value = int(os.getenv('SCITRACE_TEAM_' + name.upper(), str(default)))
        if not low <= value <= high:
            raise ValueError('Team 预算超出允许范围：' + name)
        values[name] = value
    return {**values, 'leader_calls': 12, 'specialist_calls': 10}


def public_status():
    from .feedback import LIMITS, PROTOCOL
    available = all(importlib.util.find_spec(p) for p in ('langchain', 'langgraph', 'langchain_deepseek'))
    return {'available': bool(available), 'runtime': 'LangChain agents / LangGraph StateGraph',
        'limits': limits_from_env(), 'execution_mode': 'langgraph_stategraph',
        'task_types': ['qa', 'research', 'implementation', 'article_review', 'evidence_matrix', 'literature_discovery'],
        'planning': {'modes': ['template', 'adaptive'], 'protocol': 'leader-plan-v1'},
        'feedback': {'protocol': PROTOCOL, 'limits': LIMITS, 'scope': 'snapshot_only'},
        'setup_hint': '运行 start.ps1 -Setup；模型配置后使用 -WithTeam。无需 JiuwenSwarm SDK。'}


class LangGraphBridge:
    def __init__(self, settings):
        self.settings = settings

    def run(self, store, snapshot_id, question, config, *, progress=None, cancel_event=None,
            task_type='qa', manuscript_id=None, matrix_fields=None, planning_mode='template',
            paper_options=None, scripted=False, test_options=None):
        if not scripted and not (self.settings.api_key and self.settings.model):
            raise ValueError('请在新项目服务的终端配置 API_KEY 与 MODEL_NAME；不会回退到模拟输出')
        limits = limits_from_env()
        run_id = 'langgraph_' + uuid4().hex
        run_root = store.root / 'langgraph_runs' / run_id
        run_root.mkdir(parents=True)
        packet = {'run_id': run_id, 'run_root': str(run_root), 'store_root': str(store.root),
            'snapshot_id': snapshot_id, 'question': question, 'config': config.to_dict(), 'limits': limits,
            'task_type': task_type, 'manuscript_id': manuscript_id, 'matrix_fields': matrix_fields,
            'planning_mode': planning_mode, 'paper_options': paper_options}
        # Test switches are Python-only, never exposed in HTTP request schemas.
        if scripted:
            packet['test_options'] = test_options or {}
        env = os.environ.copy()
        for name in list(env):
            if name.startswith(('LANGSMITH_', 'LANGCHAIN_')) or any(s in name.upper() for s in ('API_KEY', 'ACCESS_TOKEN')):
                env.pop(name, None)
        env.update(API_BASE=self.settings.api_base, API_KEY='scripted-no-network' if scripted else self.settings.api_key,
            MODEL_NAME=self.settings.model or 'scripted-test-model', PYTHONUTF8='1', PYTHONIOENCODING='utf-8',
            PYTHONPATH=str(Path(__file__).resolve().parents[1]), LANGSMITH_TRACING='false', LANGCHAIN_TRACING_V2='false')
        command = [sys.executable, '-m', 'scitrace_langchain.team_worker'] + (['--scripted'] if scripted else [])
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding='utf-8', errors='replace', env=env, cwd=run_root, bufsize=1,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        inbox, events, result = queue.Queue(), [], None
        def read():
            try:
                for line in process.stdout:
                    if line.startswith(PREFIX): inbox.put(line[len(PREFIX):])
            finally: inbox.put(None)
        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        started = time.monotonic()
        try:
            process.stdin.write(json.dumps(packet, ensure_ascii=False) + '\n')
            process.stdin.close()
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    result = {'cancelled': True, 'error': 'LangGraph 任务已取消，未发布答案'}
                    break
                if time.monotonic() - started > limits['timeout_seconds']:
                    result = {'error': 'LangGraph 全流程达到时限，工作进程已停止'}
                    break
                try: item = inbox.get(timeout=.3)
                except queue.Empty: continue
                if item is None: break
                event = json.loads(item)
                if event.get('type') == 'final_result': result = event['result']
                else:
                    events.append(event)
                    if progress: progress(event)
            if not result or not (result.get('cancelled') or result.get('error')):
                process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            result = {'error': 'LangGraph 工作进程未及时结束，已停止'}
        finally:
            if process.poll() is None:
                process.terminate()
                try: process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill(); process.wait(timeout=3)
            reader.join(timeout=2)
            process.stdout.close()
        if result is None: result = {'error': 'LangGraph 工作进程没有返回有效结果，未执行回退'}
        result.setdefault('team', {}).update(run_id=run_id, limits=limits, is_simulated=scripted)
        if result.get('error'):
            team = result['team']
            if not team.get('events'): team['events'] = events
            if 'usage' not in team:
                calls = [e for e in events if e['type'] == 'model_call_started']
                totals = [e for e in events if e['type'] == 'model_call_completed']
                team['usage'] = {'model_calls': 0 if scripted else len(calls), 'framework_model_calls': len(calls),
                    'usage_status': 'incomplete_worker_trace', 'total_tokens': None,
                    'observed_total_tokens': sum(e.get('total_tokens', 0) for e in totals)}
            raise TeamFailure(result['error'], result)
        return result

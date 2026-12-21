"""Launch this checkout's start.ps1 and verify local HTTP without model calls."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time
from urllib.error import URLError
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--port', type=int, default=18770)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('Use a fresh output directory.')
    args.output.mkdir(parents=True)
    output = args.output.resolve()
    root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    for key in list(env):
        if any(v in key.upper() for v in ('API_KEY', 'ACCESS_TOKEN', 'MODEL_NAME')):
            env.pop(key, None)
    log_path = output/'server.log'
    started = time.monotonic()
    server_pid = None
    base = f'http://127.0.0.1:{args.port}'

    def request(path, value=None):
        data = None if value is None else json.dumps(value).encode()
        req = Request(base+path, data=data, headers={'Content-Type': 'application/json'})
        with urlopen(req, timeout=8) as response:
            text = response.read().decode('utf-8')
            return json.loads(text) if response.headers.get_content_type() == 'application/json' else text

    with log_path.open('w', encoding='utf-8') as log:
        process = subprocess.Popen(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass',
            '-File', str(root/'start.ps1'), '-Port', str(args.port), '-DataDir', str(output/'workspace')],
            cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        try:
            # Use only the PID printed by the new process in its private log.
            while time.monotonic()-started < 45:
                logged = log_path.read_text(encoding='utf-8', errors='replace')
                match = re.search(r'Started server process \[(\d+)\]', logged)
                if match:
                    server_pid = int(match[1])
                    try:
                        status = request('/api/status')
                        break
                    except (URLError, OSError):
                        pass
                if process.poll() is not None:
                    raise RuntimeError('New start.ps1 exited before serving; see its isolated server.log')
                time.sleep(.2)
            else:
                raise RuntimeError('New start.ps1 startup timeout')
            assert status['version'] == '0.1.0'
            assert not status['model']['configured']
            assert status['team']['execution_mode'] == 'langgraph_stategraph'
            assert status['team']['available']
            assert 'SciTrace' in request('/') and 'LangChain' in request('/')
            assert 'LangChain' in request('/help')
            assert 'StateGraph' in request('/static/architecture.svg')
            demo = request('/api/demo', {})
            snapshot = request('/api/snapshots/'+demo['snapshot_id'])
            assert len(snapshot['documents']) == 10
            answer = request('/api/ask', {'snapshot_id': demo['snapshot_id'],
                'question': '修改日志配置后是否需要重启服务', 'mode': 'extractive'})
            assert answer['gate']['ok'] and answer['evidence']
            replay = request('/api/replay/'+answer['id'], {})
            assert replay['matches_saved_gate'] and replay['audit']['ok']
            result = {'passed': True, 'launch': 'start.ps1', 'version': status['version'],
                'runtime': status['team']['runtime'], 'port': args.port, 'demo_documents': 10,
                'extractive_gate_ok': True, 'replay_ok': True, 'model_configured': False,
                'paid_model_calls': 0, 'server_stopped_after_check': True}
            (output/'summary.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
            print(json.dumps(result, ensure_ascii=False))
        finally:
            if server_pid is not None:
                try:
                    os.kill(server_pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=8)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

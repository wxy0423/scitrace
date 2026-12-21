import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time

from fastapi.testclient import TestClient
import pytest

from scitrace_langchain.api import create_app
from scitrace_langchain.model import ModelSettings
from scitrace_langchain.team_bridge import LangGraphBridge, TeamFailure, PREFIX
from scitrace_langchain.retrieval import RetrievalConfig
from scitrace_langchain.service import Service
from scitrace_langchain.store import Store


def test_update_keeps_history_sources_and_reports_changes(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        a = c.post('/api/import', json={'documents': [{'source':'a.md','text':'# Alpha\nTimeout defaults to 30 seconds.'}, {'source':'b.txt','text':'Keep this independent document.'}]}).json()['snapshot_id']
        answer = c.post('/api/ask', json={'snapshot_id':a,'question':'Timeout'}).json()
        result = c.post(f'/api/snapshots/{a}/update', json={'documents':[{'source':'a.md','text':'# Alpha\nTimeout defaults to 60 seconds.'},{'source':'c.md','text':'A new source document.'}], 'remove_sources':['b.txt']}).json()
        b = result['snapshot_id']
        assert b != a and result['changes']['summary'] == {'added':1,'removed':1,'modified':1,'unchanged':0}
        assert c.get('/api/snapshot-diff',params={'baseline':a,'candidate':b}).json()['summary']['modified'] == 1
        old = c.get(f'/api/snapshots/{a}/document',params={'source':'a.md','start':2}).json()
        new = c.get(f'/api/snapshots/{b}/document',params={'source':'a.md','start':2}).json()
        assert '30' in old['lines'][0]['text'] and '60' in new['lines'][0]['text']
        assert c.post(f"/api/replay/{answer['id']}",json={}).json()['matches_saved_gate']
        assert c.get(f'/api/snapshots/{b}/document',params={'source':'../private.txt'}).status_code == 400
        assert c.get(f'/api/snapshots/{b}/document',params={'source':'a.md','start':999}).status_code == 400
        assert c.post(f'/api/snapshots/{b}/update',json={'remove_sources':['a.md','c.md']}).status_code == 400
        assert c.post(f'/api/snapshots/{b}/update',json={'documents':[{'source':'a.md','text':'Conflict'}],'remove_sources':['a.md']}).status_code == 400


def test_search_pagination_and_links_survive_restart(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        snap = c.post('/api/import',json={'documents':[{'source':'manual.md','text':'# Logs\nAudit logs remain local.'}]}).json()['snapshot_id']
        ids = [c.post('/api/ask',json={'snapshot_id':snap,'question':q}).json()['id'] for q in ['audit logs','AUDIT history','日志']]
        page = c.get('/api/answers',params={'q':'audit','limit':1}).json()
        assert page['total'] == 2 and len(page['items']) == 1
        assert page['items'][0]['id'] != c.get('/api/answers',params={'q':'audit','limit':1,'offset':1}).json()['items'][0]['id']
        assert c.get('/api/answers',params={'q':"' OR 1=1 --"}).json()['total'] == 0
        assert c.get('/api/answers',params={'mode':'team'}).json()['total'] == 0
        assert c.get('/api/answers',params={'limit':1000}).status_code == 422
    with TestClient(create_app(tmp_path)) as c:
        assert c.get(f'/api/records/{ids[0]}').json()['id'] == ids[0]
        assert c.get('/api/status').json()['workspace']['records']['answer'] == 3


def test_consistent_backup_can_restore_audit_and_history(tmp_path):
    original = Service(Store(tmp_path/'original'))
    snap = original.store.ingest([{'source':'manual.md','text':'# Backup\nBackup preserves the audit chain.'}])['snapshot_id']
    answer = original.ask(snap,'backup')
    backup = tmp_path/'restored'/'scitrace.sqlite3'
    result = original.store.backup(backup)
    restored = Service(Store(backup.parent))
    assert result['bytes'] > 0 and restored.store.get(answer['id']) == answer
    assert restored.replay(answer['id'])['matches_saved_gate']
    with pytest.raises(FileExistsError):
        original.store.backup(backup)


def test_backup_closes_both_sqlite_handles_without_waiting_for_gc(tmp_path,monkeypatch):
    # sqlite3.Connection.__exit__ commits/rolls back; it does not close.
    # Retain references to make the Windows temporary-file leak deterministic.
    service=Service(Store(tmp_path/'workspace'))
    original=sqlite3.connect
    opened=[]
    class TrackedConnection(sqlite3.Connection):
        explicitly_closed=False
        def close(self):
            self.explicitly_closed=True
            return super().close()
    def connect(*args,**kwargs):
        result=original(*args,**kwargs,factory=TrackedConnection)
        opened.append(result)
        return result
    monkeypatch.setattr(sqlite3,'connect',connect)
    try:
        service.store.backup(tmp_path/'download'/'backup.sqlite3')
        assert len(opened)==2 and all(c.explicitly_closed for c in opened)
    finally:
        for connection in opened:connection.close()


def test_browser_backup_download_restores_sources_answers_and_audit(tmp_path):
    with TestClient(create_app(tmp_path/'workspace')) as c:
        snap=c.post('/api/import',json={'documents':[{'source':'manual.md','text':'# Backup\nBackup preserves the document history.'}]}).json()['snapshot_id']
        record=c.post('/api/ask',json={'snapshot_id':snap,'question':'backup history'}).json()
        rejected=c.post('/api/backup',json={},headers={'Origin':'https://untrusted.invalid'})
        assert rejected.status_code==403
        response=c.post('/api/backup',json={})
        assert response.status_code==200
        assert response.content.startswith(b'SQLite format 3')
        assert response.headers['cache-control']=='no-store'
        assert 'attachment' in response.headers['content-disposition']
        restored=tmp_path/'restored';restored.mkdir()
        (restored/'scitrace.sqlite3').write_bytes(response.content)
        service=Service(Store(restored))
        assert service.store.get(record['id'])==record
        assert service.replay(record['id'])['matches_saved_gate']
        assert service.store.audit()['ok']
        assert c.get('/api/records/'+record['id']).json()['id']==record['id']


def test_native_cancel_terminates_worker_and_retains_observed_usage(tmp_path,monkeypatch):
    import scitrace_langchain.team_bridge as bridge
    worker = tmp_path/'native_worker.py'
    worker.write_text('import json,sys,time\njson.loads(sys.stdin.readline())\n'
        f'print({PREFIX!r}+json.dumps({{"type":"model_call_started","call_id":1,"role":"research_leader","stage":"docs_plan"}}),flush=True)\n'
        f'print({PREFIX!r}+json.dumps({{"type":"model_call_completed","call_id":1,"total_tokens":17,"usage_status":"reported"}}),flush=True)\n'
        'time.sleep(30)\n',encoding='utf-8')
    monkeypatch.setattr(bridge,'__file__',str(tmp_path/'bridge.py'))
    real_popen, processes = subprocess.Popen, []
    def launch(*args,**kwargs):
        p = real_popen([sys.executable,str(worker)],**kwargs)
        processes.append(p)
        return p
    monkeypatch.setattr(bridge.subprocess,'Popen',launch)
    cancelled = threading.Event()
    def progress(event):
        if event['type'] == 'model_call_completed':
            cancelled.set()
    with pytest.raises(TeamFailure) as error:
        LangGraphBridge(ModelSettings(model='test-only',api_key='test-only-no-network')).run(Store(tmp_path/'workspace'),'snapshot_test','test',RetrievalConfig(),progress=progress,cancel_event=cancelled)
    assert error.value.result['cancelled']
    usage = error.value.result['team']['usage']
    assert usage['model_calls'] == 1 and usage['observed_total_tokens'] == 17 and usage['total_tokens'] is None
    assert processes[0].poll() is not None


def test_running_job_can_be_cancelled_and_releases_team_slot(tmp_path):
    started, stopped = threading.Event(), threading.Event()
    class WaitingTeam:
        def run(self,*args,progress=None,cancel_event=None):
            started.set()
            assert cancel_event.wait(5)
            stopped.set()
            raise TeamFailure('Explicit cancelled fixture',{'cancelled':True,'evidence':[],'team':{'events':[],'incomplete':True}})
    with TestClient(create_app(tmp_path,team=WaitingTeam())) as c:
        snap = c.post('/api/import',json={'documents':[{'source':'a.md','text':'A document about cancelling tasks.'}]}).json()['snapshot_id']
        body = {'snapshot_id':snap,'question':'cancel','mode':'team'}
        job = c.post('/api/ask',json=body).json()['job_id']
        assert started.wait(3)
        assert c.post('/api/ask',json=body).status_code == 429
        c.post(f'/api/jobs/{job}/cancel',json={})
        assert stopped.wait(3)
        for _ in range(200):
            saved = c.get(f'/api/jobs/{job}').json()
            if saved['status'] == 'cancelled':
                break
            time.sleep(.01)
        assert saved['status'] == 'cancelled'
        record = c.get('/api/records/'+saved['result_id']).json()
        assert record['status'] == 'cancelled' and record['answer']['abstain']
        assert c.get('/api/jobs').json()[0]['id'] == job
        assert c.post(f'/api/jobs/{job}/cancel',json={}).json()['status'] == 'cancelled'


def test_restart_marks_unfinished_jobs_interrupted(tmp_path):
    with TestClient(create_app(tmp_path)):
        pass
    with sqlite3.connect(tmp_path/'scitrace.sqlite3') as db:
        db.execute('INSERT INTO jobs VALUES(?,?)',('job_old',json.dumps({'id':'job_old','status':'running','completed':2})))
    with TestClient(create_app(tmp_path)) as c:
        saved = c.get('/api/jobs/job_old').json()
        assert saved['status'] == 'interrupted' and saved['completed'] == 2

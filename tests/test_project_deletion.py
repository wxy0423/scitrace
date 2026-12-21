"""Deletion retains shared research artifacts and the verifiable audit history."""
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from scitrace_langchain.api import create_app
from scitrace_langchain.projects import Projects
from scitrace_langchain.store import Store


def test_deleted_project_cannot_receive_work_and_shared_artifacts_survive(tmp_path):
    store=Store(tmp_path);projects=Projects(store)
    a=projects.create('删除用的软件测试项目','fall detection')
    b=projects.create('保留的软件测试项目','fall detection')
    snap=store.ingest([{'source':'fixture.md','text':'Software test reference, no scientific claim.'}])['snapshot_id']
    for p in (a,b):projects.attach(p['id'],snap,'snapshot')
    answer=store.save('answer',{'project_id':a['id'],'snapshot_id':snap,'fixture':True})
    projects.attach(a['id'],answer['id'],'answer')
    with pytest.raises(ValueError,match='完整输入'):projects.delete(a['id'],'wrong')
    assert len(projects.list())==2
    receipt=projects.delete(a['id'],a['title'])
    assert receipt['status']=='deleted'
    assert [p['id'] for p in projects.list()]==[b['id']]
    assert store.get(answer['id'])==answer and store.snapshot(snap)
    assert projects.contains(b['id'],snap,'snapshot')
    assert store.get(a['id'])==a  # Immutable history is deliberately retained.
    for action in (lambda:projects.get(a['id']),lambda:projects.attach(a['id'],snap,'snapshot'),
                   lambda:projects.merge(a['id'],[snap]),lambda:projects.delete(a['id'],a['title'])):
        with pytest.raises(ValueError,match='已删除'):action()
    assert store.audit()['ok']
    backup=tmp_path/'backup'/'scitrace.sqlite3';store.backup(backup)
    assert [p['id'] for p in Projects(Store(backup.parent)).list()]==[b['id']]


def test_delete_api_confirmation_busy_job_and_retained_history(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        project=client.post('/api/projects',json={'title':'测试项目','topic':'fixture'}).json()
        ident=project['id'];url='/api/projects/'+ident+'/delete'
        assert client.post(url,json={'confirm_title':'other'}).status_code==400
        store=client.app.state.service.store
        job={'project_id':ident,'status':'running'}
        with store.connect() as db:db.execute('INSERT INTO jobs VALUES(?,?)',('job_fixture',json.dumps(job)))
        assert '任务' in client.post(url,json={'confirm_title':project['title']}).json()['detail']
        assert client.get('/api/projects').json()==[project]
        with store.connect() as db:
            db.execute('UPDATE jobs SET payload=? WHERE id=?',(json.dumps({**job,'status':'completed'}),'job_fixture'))
        result=client.post(url,json={'confirm_title':project['title']})
        assert result.status_code==200 and result.json()['status']=='deleted'
        assert client.get('/api/projects').json()==[]
        assert client.get('/api/projects/'+ident).status_code==400
        assert store.audit()['ok']


def test_real_job_lifecycle_records_project_and_blocks_deletion(tmp_path):
    entered=threading.Event();release=threading.Event()
    class WaitingWorker:
        def run(self,*args,**kwargs):
            entered.set()
            if not release.wait(5):raise ValueError('test worker timed out')
            raise ValueError('deliberate test stop; no model was called')
    with TestClient(create_app(tmp_path,team=WaitingWorker())) as c:
        p=c.post('/api/projects',json={'title':'任务生命周期测试','topic':'software fixture'}).json()
        snap=c.post('/api/import',json={'documents':[{'source':'fixture.md','text':'Software test reference text.'}]}).json()['snapshot_id']
        c.post('/api/projects/'+p['id']+'/attach',json={'target_id':snap,'target_kind':'snapshot'}).raise_for_status()
        job=c.post('/api/ask',json={'snapshot_id':snap,'project_id':p['id'],'question':'fixture?','mode':'team'}).json()
        try:
            assert entered.wait(3)
            state=c.get('/api/jobs/'+job['job_id']).json()
            assert state['project_id']==p['id']
            result=c.post('/api/projects/'+p['id']+'/delete',json={'confirm_title':p['title']})
            assert result.status_code==400 and '任务' in result.json()['detail']
        finally:release.set()
        for _ in range(200):
            state=c.get('/api/jobs/'+job['job_id']).json()
            if state['status'] in {'completed','failed','cancelled'}:break
            time.sleep(.01)
        assert state['status'] in {'completed','failed'}
        assert c.post('/api/projects/'+p['id']+'/delete',json={'confirm_title':p['title']}).status_code==200


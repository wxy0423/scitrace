"""Project-scoped libraries and reversible deletion must preserve historical evidence."""
import json

import pytest
from fastapi.testclient import TestClient

from scitrace_langchain.api import create_app
from scitrace_langchain.projects import Projects
from scitrace_langchain.service import Service
from scitrace_langchain.store import Store


def add(client,source,text,project=None):
    response=client.post('/api/import',json={'documents':[{'source':source,'text':text}], 'project_id':project})
    response.raise_for_status()
    return response.json()['snapshot_id']


def test_project_filter_and_upload_update_membership(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        a=c.post('/api/projects',json={'title':'项目 A','topic':'fall detection'}).json()['id']
        b=c.post('/api/projects',json={'title':'项目 B','topic':'fusion'}).json()['id']
        s=add(c,'a.md','Project A source evidence.',a)
        other=add(c,'b.md','Project B source evidence.',b)
        unlinked=add(c,'free.md','Unassigned source evidence.')
        assert [x['id'] for x in c.get('/api/snapshots',params={'project_id':a}).json()]==[s]
        assert [x['id'] for x in c.get('/api/snapshots',params={'project_id':b}).json()]==[other]
        assert len(c.get('/api/snapshots').json())==3
        changed=c.post(f'/api/snapshots/{s}/update',json={'project_id':a,'documents':[{'source':'new.md','text':'Additional source.'}]}).json()['snapshot_id']
        assert {x['id'] for x in c.get('/api/snapshots',params={'project_id':a}).json()}=={s,changed}
        assert c.post(f'/api/snapshots/{unlinked}/update',json={'project_id':a,'documents':[{'source':'bad.md','text':'Wrong scope'}]}).status_code==400
        assert c.get('/api/snapshots',params={'project_id':'project_missing'}).status_code==400
        # Explicit reuse is allowed, but not accidental cross-project import.
        c.post(f'/api/projects/{b}/attach',json={'target_id':s,'target_kind':'snapshot'}).raise_for_status()
        assert {x['id'] for x in c.get('/api/snapshots',params={'project_id':b}).json()}=={s,other}
        demo=c.post('/api/demo',json={'project_id':a}).json()['snapshot_id']
        assert demo in {x['id'] for x in c.get('/api/snapshots',params={'project_id':a}).json()}


def test_delete_restore_shared_version_retains_sources_replay_and_backup(tmp_path):
    with TestClient(create_app(tmp_path/'original')) as c:
        a=c.post('/api/projects',json={'title':'项目 A','topic':'fixture'}).json()['id']
        b=c.post('/api/projects',json={'title':'项目 B','topic':'fixture'}).json()['id']
        s=add(c,'manual.md','# Log\nConfiguration changes require restarting the service.',a)
        c.post(f'/api/projects/{b}/attach',json={'target_id':s,'target_kind':'snapshot'}).raise_for_status()
        r=c.post('/api/ask',json={'snapshot_id':s,'project_id':a,'question':'configuration restarting'}).json()
        preview=c.get(f'/api/snapshots/{s}/deletion-preview').json()
        assert len(preview['projects'])==2 and preview['historical_answers']==1 and preview['can_delete']
        before=c.get('/api/snapshots').json()[0]['version_number']
        assert c.post(f'/api/snapshots/{s}/delete',json={'confirm_id':'wrong'}).status_code==400
        deleted=c.post(f'/api/snapshots/{s}/delete',json={'confirm_id':s})
        assert deleted.status_code==200 and deleted.json()['status']=='deleted'
        assert c.get('/api/snapshots').json()==[]
        assert c.get(f'/api/projects/{a}').json()['references']==[]
        assert c.get(f'/api/projects/{b}').json()['references']==[]
        assert c.get(f'/api/snapshots/{s}/document',params={'source':'manual.md'}).status_code==200
        assert c.post(f"/api/replay/{r['id']}",json={}).json()['matches_saved_gate']
        for body in ({'snapshot_id':s,'question':'restart'}, {'snapshot_id':s,'question':'restart','mode':'team'}):
            assert c.post('/api/ask',json=body).status_code==400
        assert c.post('/api/evaluations',json={'snapshot_id':s}).status_code==400
        assert c.post(f'/api/projects/{a}/attach',json={'target_id':s,'target_kind':'snapshot'}).status_code==400
        assert c.post(f'/api/snapshots/{s}/update',json={'remove_sources':['manual.md']}).status_code==400
        assert c.post('/api/import',json={'documents':[{'source':'manual.md','text':'# Log\nConfiguration changes require restarting the service.'}]}).status_code==400
        assert c.post(f'/api/snapshots/{s}/delete',json={'confirm_id':s}).status_code==400
        listed=c.get('/api/snapshots',params={'include_deleted':True}).json()
        assert listed[0]['deleted'] and listed[0]['version_number']==before
        c.app.state.service.store.backup(tmp_path/'backup'/'scitrace.sqlite3')
        restored_store=Store(tmp_path/'backup')
        assert restored_store.snapshots()==[] and Service(restored_store).replay(r['id'])['matches_saved_gate']
        assert c.post(f'/api/snapshots/{s}/restore',json={}).json()['status']=='active'
        assert [x['id'] for x in c.get('/api/snapshots',params={'project_id':a}).json()]==[s]
        assert c.get('/api/snapshots').json()[0]['version_number']==before
        assert c.get('/api/audit').json()['ok']


@pytest.mark.parametrize('status',['queued','running','cancelling'])
def test_snapshot_deletion_blocks_busy_jobs_and_does_not_append_failure_receipts(tmp_path,status):
    with TestClient(create_app(tmp_path)) as c:
        s=add(c,'test.md','Public software fixture.')
        store=c.app.state.service.store
        with store.connect() as db:
            db.execute('INSERT INTO jobs VALUES(?,?)',('job_fixture',json.dumps({'snapshot_id':s,'status':status})))
        events=store.audit()['events']
        assert not c.get(f'/api/snapshots/{s}/deletion-preview').json()['can_delete']
        assert c.post(f'/api/snapshots/{s}/delete',json={'confirm_id':s}).status_code==400
        assert store.audit()['events']==events and store.snapshots()
        with store.connect() as db:db.execute('UPDATE jobs SET payload=? WHERE id=?',(json.dumps({'snapshot_id':s,'status':'completed'}),'job_fixture'))
        assert c.post(f'/api/snapshots/{s}/delete',json={'confirm_id':s},headers={'origin':'https://invalid.test'}).status_code==403
        assert c.post(f'/api/snapshots/{s}/delete',json={'confirm_id':s}).status_code==200


def test_deleted_versions_cannot_be_used_as_new_paper_collection_or_download_base(tmp_path):
    from test_academic import fixture_catalog
    from scitrace_langchain.open_access import OpenAccess
    store=Store(tmp_path);projects=Projects(store)
    p=projects.create('检索复用测试','fall detection')
    catalog=fixture_catalog(store);search=catalog.search('fall detection',venues=['Sensors'])
    projects.attach(p['id'],search['id'],'paper_search')
    snapshot=store.ingest([{'source':'old.md','text':'Software fixture reference text.'}])['snapshot_id']
    projects.attach(p['id'],snapshot,'snapshot');store.set_snapshot_deleted(snapshot,True,confirm_id=snapshot)
    with pytest.raises(ValueError,match='已删除'):
        catalog.collection(search['id'],[search['papers'][0]['id']],base_snapshot_id=snapshot)
    # Refuse before invoking any real network transport or downloading a PDF.
    with pytest.raises(ValueError,match='已删除'):
        OpenAccess(store).acquire(search['id'],search['papers'][0]['id'],p['id'],base_snapshot_id=snapshot)

from copy import deepcopy

import pytest

from scitrace_langchain.document_flow import LEADER,EVIDENCE,ANALYST,WRITER,AUDITOR,DocumentFlow
from scitrace_langchain.feedback import FeedbackFlow
from scitrace_langchain.planning import LeaderPlanning,check_plan,template,plan_gate
from scitrace_langchain.retrieval import RetrievalConfig,Retriever
from scitrace_langchain.service import Service
from scitrace_langchain.store import Store
from scitrace_langchain.team_bridge import TeamFailure

LIMITS={'max_calls':64,'max_tokens':240000}


def proposal(kind='qa',lean=False):
    tasks={k:v for k,v in template(kind).items() if not lean or v[0]!=ANALYST}
    return {'enabled_roles':[r for r in (LEADER,EVIDENCE,ANALYST,WRITER,AUDITOR) if not lean or r!=ANALYST],
        'tasks':[{'task_id':k,'assignee':r,'depends_on':[d for d in deps if d in tasks],
                  'objective':'核对用户问题对应的文档条件'} for k,(r,deps) in tasks.items()],
        'reason':'按问题裁剪，保留独立审核','budget':dict(LIMITS)}


def test_lean_only_omits_optional_analyst():
    table=check_plan(proposal(lean=True),'qa',LIMITS)
    assert set(table)=={'docs_evidence','docs_answer','docs_review'}
    assert table['docs_answer'][1]==('docs_evidence',)
    with pytest.raises(ValueError):check_plan(proposal('research',lean=True),'research',LIMITS)


@pytest.mark.parametrize('change',[
    lambda p:p['enabled_roles'].remove(AUDITOR),
    lambda p:p['enabled_roles'].append('shell_agent'),
    lambda p:p['tasks'][0].update(assignee=WRITER),
    lambda p:p['tasks'][2].update(depends_on=[]),
    lambda p:p['tasks'][0].update(depends_on=['docs_review']),
    lambda p:p['tasks'][0].update(depends_on=['unknown']),
    lambda p:p['tasks'].append(deepcopy(p['tasks'][0])),
    lambda p:p['tasks'][0].update(tool='exec'),
    lambda p:p['budget'].update(max_tokens=999999),
    lambda p:p['budget'].update(max_calls=8),
    lambda p:p['budget'].update(max_calls=True),
])
def test_invalid_plan_rejected(change):
    p=proposal();change(p)
    with pytest.raises(ValueError):check_plan(p,'qa',LIMITS)


def test_plan_can_serialize_and_stays_locked(tmp_path):
    service=Service(Store(tmp_path));snapshot=service.demo()['snapshot_id']
    base=DocumentFlow({'store_root':str(tmp_path),'snapshot_id':snapshot,'question':'logging restart',
                       'config':RetrievalConfig().to_dict()}, {})
    flow=LeaderPlanning(FeedbackFlow(base),'qa',LIMITS)
    assert not flow.next_batch(set(),set(),{})
    p=proposal();p['tasks'][1]['depends_on']=['docs_evidence']
    flow.accept_plan(p)
    assert flow.next_batch(set(),set(),{})['docs_benchmark'][1]==('docs_evidence',)
    assert flow.context_for(EVIDENCE,'docs_evidence',{})['leader_objective']
    with pytest.raises(ValueError):flow.accept_plan(p)


def test_plan_requires_native_completion_receipt():
    p=proposal(lean=True)
    report={'protocol':'leader-plan-v1','task_type':'qa','proposal':p,'budget_ceiling':LIMITS}
    assert not plan_gate(report,{},'qa')['ok']


def test_adaptive_failure_preserves_native_diagnosis(tmp_path):
    class FailedTeam:
        def run(self,*args,**kwargs):
            raise TeamFailure('LangGraph Team 任务修改不符合受限依赖图；阶段 docs_dag',
                {'team':{'failure':{'code':'invalid_task_mutation','stage':'docs_dag','role':LEADER},
                         'roles':[],'events':[]}})
    service=Service(Store(tmp_path),team=FailedTeam())
    snapshot=service.demo()['snapshot_id']
    record=service.ask(snapshot,'总结这些文章的内容',mode='team',planning_mode='adaptive')
    assert record['status']=='team_error'
    assert record['error']=='LangGraph Team 任务修改不符合受限依赖图；阶段 docs_dag'
    assert record['answer']=={'abstain':True,'claims':[]}


def test_auto_routes_per_query_and_does_not_read_labels(tmp_path):
    service=Service(Store(tmp_path));snapshot=service.demo()['snapshot_id']
    retriever=Retriever(service.store)
    for query in ['MCPConfiguration','修改日志配置后是否需要重启服务？','API_BASE','zxqv987654']:
        hits,encoder=retriever.search(snapshot,query,RetrievalConfig(method='auto'))
        d=encoder['retrieval_decision']
        assert d['requested_method']=='auto' and d['uses_relevance_labels'] is False
        assert 0<=d['bm25_weight']<=1 and d['method'] in {'bm25','dense','hybrid'}
        hits2,encoder2=retriever.search(snapshot,query,RetrievalConfig(method=d['method'],bm25_weight=d['bm25_weight']))
        assert [c['id'] for c in hits]==[c['id'] for c in hits2]
    run=service.evaluate(snapshot,service.demo_cases(),RetrievalConfig(method='auto'))
    assert run['resources']['model_calls']==0
    assert all(r['retrieval_decision']['requested_method']=='auto' for r in run['rows'])


def test_paper_append_preserves_existing_documents(tmp_path):
    from scitrace_langchain.papers import PaperCatalog
    store=Store(tmp_path);catalog=PaperCatalog(store)
    base=store.ingest([{'source':'protocol.md','text':'# Protocol\nIndependent evaluation protocol retained.'}])['snapshot_id']
    paper={'id':'paper_test','title':'A study','doi':'10.1000/test','authors':['A'], 'year':2025,
           'venue':'Test','url':'https://doi.org/10.1000/test','reading_scope':'metadata_only','abstract':''}
    search=store.save('paper_search',{'papers':[paper]})
    result=catalog.collection(search['id'],[paper['id']],base_snapshot_id=base)
    manifest=store.snapshot(result['snapshot_id'])[0]
    assert {d['source'] for d in manifest['documents']}=={'protocol.md','papers/paper_test.md'}
    assert len(store.snapshot(base)[0]['documents'])==1
    again=catalog.collection(search['id'],[paper['id']],base_snapshot_id=result['snapshot_id'])
    assert len(store.snapshot(again['snapshot_id'])[0]['documents'])==2


def test_api_auto_and_project_append_boundary(tmp_path):
    from fastapi.testclient import TestClient
    from scitrace_langchain.api import create_app
    app=create_app(tmp_path);store=app.state.service.store
    snapshot=store.ingest([{'source':'manual.md','text':'# Configuration\nAPI_BASE specifies the model endpoint; never publish credentials.'}])['snapshot_id']
    p={'id':'paper_test','title':'A study','doi':'10.1000/test','authors':[], 'year':2025,
       'venue':'Test','url':'https://doi.org/10.1000/test','reading_scope':'metadata_only','abstract':''}
    search=store.save('paper_search',{'papers':[p]})
    with TestClient(app) as client:
        answer=client.post('/api/ask',json={'snapshot_id':snapshot,'question':'API_BASE','config':{'method':'auto'}})
        assert answer.status_code==200 and answer.json()['encoder']['retrieval_decision']['method']=='bm25'
        project=client.post('/api/projects',json={'title':'Owned','topic':'Testing'}).json()['id']
        client.post(f'/api/projects/{project}/attach',json={'target_id':search['id'],'target_kind':'paper_search'})
        payload={'selected_ids':[p['id']],'project_id':project,'base_snapshot_id':snapshot}
        assert client.post(f"/api/papers/{search['id']}/collection",json=payload).status_code==400
        client.post(f'/api/projects/{project}/attach',json={'target_id':snapshot,'target_kind':'snapshot'})
        response=client.post(f"/api/papers/{search['id']}/collection",json=payload)
        assert response.status_code==200
        result=response.json()
        assert len(store.snapshot(result['snapshot_id'])[0]['documents'])==2
        from scitrace_langchain.projects import Projects
        assert Projects(store).contains(project,result['snapshot_id'],'snapshot')

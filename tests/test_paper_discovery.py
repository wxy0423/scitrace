import copy
from types import SimpleNamespace

import pytest

from scitrace_langchain.api import PaperSearchInput
from scitrace_langchain.paper_discovery import DiscoveryFlow,PaperDiscovery,screening_gate,validate_query_plan
from scitrace_langchain.projects import Projects
from scitrace_langchain.scripted_discovery import fixture_catalog,task_result
from scitrace_langchain.store import Store


def options(**updates):
    return PaperSearchInput(topic='跌倒检测 模态融合 深度学习',**updates).model_dump(exclude={'project_id','discovery_mode'})


class Bridge:
    def __init__(self,mutation=None):self.mutation=mutation;self.calls=0
    def run(self,store,snapshot,question,config,**kw):
        self.calls+=1
        f=DiscoveryFlow({'store_root':str(store.root),'paper_options':kw['paper_options']},{},catalog=fixture_catalog(store))
        results={};handoffs=[];created=set();completed=set()
        while not f.ready_to_finish(created,completed,results):
            batch=f.next_batch(created,completed,results);assert batch
            created.update(batch)
            for task,(role,_) in batch.items():
                value=task_result(f,task,results)
                f.context_for(role,task,results)
                f.validate(task,value,results);results[task]=value;completed.add(task)
                handoffs.append({'stage':task,'role':role,'result':copy.deepcopy(value),'role_output_verified':True})
        final={'approved':True,'reason':'Offline fixture'}
        value=f.finish(SimpleNamespace(ledger=SimpleNamespace(results=results)),final)
        handoffs.append({'stage':'docs_finalize','result':final})
        value['team']={'is_simulated':True,'handoffs':handoffs,'usage':{'model_calls':0}}
        if self.mutation:self.mutation(value)
        return value


def test_native_flow_searches_real_adapter_and_keeps_direct_and_related_separate(tmp_path):
    store=Store(tmp_path);project=Projects(store).create('测试项目','fall detection')
    result=PaperDiscovery(store,Bridge()).run(options(),project_id=project['id'])
    assert result.get('retrieval_phase')=='agent_reviewed',result
    assert len(result['papers'])==len(result['related_papers'])==1
    assert result['papers'][0]['relation']=='direct' and result['related_papers'][0]['relation']=='related'
    assert result['filters']=={k:v for k,v in options().items() if k!='topic'}
    assert result['agent_screening_gate']['ok'] and result['query_audit']['approved']
    assert result['model_calls']==0 and result['team']['is_simulated']
    assert Projects(store).contains(project['id'],result['id'],'paper_search')
    collection=fixture_catalog(store).collection(result['id'],[result['related_papers'][0]['id']])
    text=store.snapshot(collection['snapshot_id'])[0]['documents'][0]['text']
    assert 'Related-direction candidate only' in text
    assert store.audit()['ok']


@pytest.mark.parametrize('mutation',[
    lambda r:r['screening']['assessments'][0].update(paper_id='invented'),
    lambda r:r['screening']['assessments'][0].update(relation='related'),
    lambda r:r['screening']['assessments'][0]['citations'][0].update(quote='An invented supporting quote.'),
    lambda r:r.update(query_audit={'approved':True,'findings':['hidden defect']}),
    lambda r:r['team']['handoffs'].pop(),
])
def test_parent_blocks_forged_sources_classification_audit_or_finalization(tmp_path,mutation):
    result=PaperDiscovery(Store(tmp_path),Bridge(mutation)).run(options())
    assert result['id'].startswith('paper_discovery_') and result['status']=='failed'
    assert not result.get('papers')


def test_hard_filters_stay_in_force_when_everything_is_filtered(tmp_path):
    result=PaperDiscovery(Store(tmp_path),Bridge()).run(options(min_citations=100))
    assert result.get('retrieval_phase')=='agent_reviewed',result
    assert result['papers']==result['related_papers']==[]
    assert result['filters']['min_citations']==100
    assert result['diagnostic_candidates'] and not result['diagnostic_candidates'][0]['selectable']


def test_planner_cannot_drop_original_concepts_create_urls_or_unbounded_queries(tmp_path):
    f=DiscoveryFlow({'store_root':str(tmp_path),'paper_options':options()},{})
    assert set(f.allowed_tasks)=={'docs_scope','docs_scope_revise','docs_scope_recheck','docs_challenge',
        'docs_evidence','docs_answer','docs_review','docs_revise','docs_rereview'}
    assert f.events==[] and not hasattr(f,'plan')
    raw=task_result(f,'docs_scope',{})
    assert len(validate_query_plan(raw,options())['queries'])<=5
    broken=copy.deepcopy(raw);broken['concepts'].pop()
    with pytest.raises(ValueError):validate_query_plan(broken,options())
    broken=copy.deepcopy(raw);broken['queries']=['https://private.invalid/']
    with pytest.raises(ValueError):validate_query_plan(broken,options())
    broken=copy.deepcopy(raw);broken['queries']=['query']*4
    with pytest.raises(ValueError):validate_query_plan(broken,options())


def test_invalid_year_range_or_missing_catalog_is_rejected_before_model(tmp_path):
    b=Bridge();s=PaperDiscovery(Store(tmp_path),b)
    with pytest.raises(ValueError):s.run(options(year_from=2026,year_to=2024))
    with pytest.raises(ValueError,match='目录'):s.run(options(quality_filter='cas_1'))
    assert b.calls==0


def test_rejected_query_has_one_repair_before_any_external_search(tmp_path,monkeypatch):
    f=DiscoveryFlow({'store_root':str(tmp_path),'paper_options':options()},{});
    results={};created=set(f.dag);completed=set()
    plan=task_result(f,'docs_scope',results);f.validate('docs_scope',plan,results)
    results['docs_scope']=plan;completed.add('docs_scope')
    results['docs_challenge']={'approved':False,'findings':['融合策略不等于模态融合。']};completed.add('docs_challenge')
    batch=f.next_batch(created,completed,results)
    assert set(batch)=={'docs_scope_revise','docs_scope_recheck'} and f.search is None
    with pytest.raises(ValueError,match='尚未通过审核'):f.validate('docs_evidence',{'execute':True},results)
    created.update(batch)
    f.validate('docs_scope_revise',plan,results);results['docs_scope_revise']=plan;completed.add('docs_scope_revise')
    assert f.next_batch(created,completed,results)=={}
    results['docs_scope_recheck']={'approved':False,'findings':['保留未解决条件。']};completed.add('docs_scope_recheck')
    assert not f.next_batch(created,completed,results) and f.ready_to_finish(created,completed,results)
    assert f.search is None
    results['docs_scope_recheck']={'approved':True,'findings':[]}
    batch=f.next_batch(created,completed,results)
    assert batch['docs_evidence'][1]==('docs_scope_recheck',)


def test_background_discovery_api_and_basic_compatibility(tmp_path):
    import time
    from fastapi.testclient import TestClient
    from scitrace_langchain.api import create_app
    from scitrace_langchain.model import CompatibleModel,ModelSettings
    store=Store(tmp_path);bridge=Bridge()
    model=CompatibleModel(ModelSettings(api_key='test-not-a-real-key',model='fixture'))
    with TestClient(create_app(tmp_path,model=model,team=bridge,papers=fixture_catalog(store))) as c:
        basic=c.post('/api/papers/search',json={'topic':'跌倒检测'}).json()
        assert basic['model_calls']==0 and not bridge.calls
        job=c.post('/api/papers/search',json={'topic':'跌倒检测 模态融合 深度学习','discovery_mode':'team'}).json()
        assert 'job_id' in job
        for _ in range(300):
            value=c.get('/api/jobs/'+job['job_id']).json()
            if value['status'] not in {'queued','running'}:break
            time.sleep(.01)
        assert value['status']=='completed',value
        assert value['task_type']=='literature_discovery'
        record=c.get('/api/records/'+value['result_id']).json()
        assert record['retrieval_phase']=='agent_reviewed' and bridge.calls==1
        history=c.get('/api/papers').json()
        assert {r['id'] for r in history}=={record['id'],basic['id']}
        assert all(r.get('retrieval_phase')!='agent_unreviewed' for r in history)
        bib=c.get('/api/papers/'+record['id']+'/bibtex')
        assert bib.status_code==200 and record['related_papers'][0]['title'] in bib.text
    with TestClient(create_app(tmp_path/'unconfigured',team=Bridge())) as c:
        assert c.post('/api/papers/search',json={'topic':'跌倒检测','discovery_mode':'team'}).status_code==400


def test_leader_release_context_uses_current_revision_not_superseded_gate(tmp_path):
    from scitrace_langchain.document_flow import LEADER
    f=DiscoveryFlow({'store_root':str(tmp_path),'paper_options':options()}, {},catalog=fixture_catalog(Store(tmp_path)))
    plan=task_result(f,'docs_scope',{});f.validate('docs_scope',plan,{})
    results={'docs_scope':plan,'docs_challenge':{'approved':True,'findings':[]}}
    f.validate('docs_evidence',{'execute':True},results)
    good=task_result(f,'docs_answer',results);bad=copy.deepcopy(good)
    bad['assessments'][0]['citations'][0]['quote']='invented quote'
    results.update(docs_answer=bad,docs_review={'approved':False,'findings':['quote_mismatch']},
        docs_revise=good,docs_rereview={'approved':True,'findings':[]})
    checks=f.context_for(LEADER,None,results)['release_checks']
    assert checks['current_application_gate']['ok'] and checks['current_audit']['approved']
    assert checks['current_writer_stage']=='docs_revise' and checks['superseded_stages']==['docs_answer','docs_review']
    assert not screening_gate(results['docs_answer'],f.pool())['ok']


def test_wrong_quote_field_and_inconsistent_auditor_approval_take_one_bounded_revision(tmp_path):
    from scitrace_langchain.document_flow import AUDITOR,WRITER
    f=DiscoveryFlow({'store_root':str(tmp_path),'paper_options':options()}, {},catalog=fixture_catalog(Store(tmp_path)))
    plan=task_result(f,'docs_scope',{});f.validate('docs_scope',plan,{})
    results={'docs_scope':plan,'docs_challenge':{'approved':True,'findings':[]}}
    f.validate('docs_evidence',{'execute':True},results)
    good=task_result(f,'docs_answer',results);bad=copy.deepcopy(good)
    bad['assessments'][0]['citations'][0]['field']='abstract'  # Exact title falsely labelled as abstract.
    assert not screening_gate(bad,f.pool())['ok']
    results.update(docs_evidence={'execute':True},docs_answer=bad)
    context=f.context_for(AUDITOR,'docs_review',results)
    assert not context['application_gate']['ok']
    approved={'approved':True,'findings':[]}
    receipt=f.validate('docs_review',approved,results)
    assert receipt['effective_approved'] is False and receipt['provider_approved'] is True
    assert approved=={'approved':True,'findings':[]}  # Original model audit stays intact.
    results['docs_review']=approved
    created=completed=set(DISCOVERY_TASKS)
    assert not f.ready_to_finish(created,completed,results)
    batch=f.next_batch(created,completed,results)
    assert set(batch)=={'docs_revise','docs_rereview'}
    context=f.context_for(WRITER,'docs_revise',results)
    assert not context['effective_audit']['approved'] and context['effective_audit']['application_gate']['errors']
    assert not f.finish(SimpleNamespace(ledger=SimpleNamespace(results=results)),{'approved':True})['approved']
    f.validate('docs_revise',good,results);results['docs_revise']=good
    assert f.validate('docs_rereview',approved,results)['effective_approved']
    results['docs_rereview']=approved
    assert f.next_batch(created|set(batch),completed|set(batch),results)=={}
    assert f.finish(SimpleNamespace(ledger=SimpleNamespace(results=results)),{'approved':True})['approved']


DISCOVERY_TASKS=('docs_scope','docs_challenge','docs_evidence','docs_answer','docs_review')


def test_failed_revision_never_releases_even_when_both_models_approve(tmp_path):
    f=DiscoveryFlow({'store_root':str(tmp_path),'paper_options':options()}, {},catalog=fixture_catalog(Store(tmp_path)))
    plan=task_result(f,'docs_scope',{});f.validate('docs_scope',plan,{})
    results={'docs_scope':plan,'docs_challenge':{'approved':True,'findings':[]}}
    f.validate('docs_evidence',{'execute':True},results)
    bad=task_result(f,'docs_answer',results);bad['assessments'][0]['citations'][0]['quote']='An invented source passage.'
    results.update(docs_evidence={'execute':True},docs_answer=bad,docs_review={'approved':True,'findings':[]},
        docs_revise=copy.deepcopy(bad),docs_rereview={'approved':True,'findings':[]})
    for stage in ('docs_review','docs_rereview'):
        assert not f.validate(stage,results[stage],results)['effective_approved']
    created=set(DISCOVERY_TASKS)|{'docs_revise','docs_rereview'}
    assert not f.next_batch(created,created,results)
    assert not f.finish(SimpleNamespace(ledger=SimpleNamespace(results=results)),{'approved':True})['approved']


def test_failed_parent_record_preserves_candidate_stage_and_actual_quote_error(tmp_path):
    def failed(value):
        value.pop('screening')
        value['error']='Explicit software fixture of a stopped Auditor handoff.'
        value['team']['failure']={'code':'invalid_handoff','task_id':'docs_review'}
        writer=next(h['result'] for h in value['team']['handoffs'] if h['stage']=='docs_answer')
        writer['assessments'][0]['citations'][0]['field']='abstract'
    result=PaperDiscovery(Store(tmp_path),Bridge(failed)).run(options())
    assert result['status']=='failed' and result['failed_stage']=='docs_review'
    assert result['candidate_counts']=={'direct':1,'related':1}
    error=result['candidate_screening_gate']['errors'][0]
    assert error['code']=='quote_mismatch' and error['found_in_field']=='title' and error['labelled_field']=='abstract'
    assert not result.get('papers')

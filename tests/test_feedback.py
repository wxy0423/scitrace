"""Directed route budgets, quote provenance, native-batch policy and replay."""
import copy
from types import SimpleNamespace

import pytest

from scitrace_langchain.document_flow import ANALYST,AUDITOR,EVIDENCE,WRITER
from scitrace_langchain.feedback import FeedbackFlow,validate_feedback
from scitrace_langchain.matrix_flow import MatrixFlow
from scitrace_langchain.retrieval import RetrievalConfig
from scitrace_langchain.service import Service
from scitrace_langchain.store import Store


def make(tmp_path):
    store=Store(tmp_path)
    snapshot=store.ingest([
        {'source':'fall-a.md','text':'Fall detection method uses thresholds. Protocol uses held-out participants.'},
        {'source':'fall-b.md','text':'Fall detection method uses a temporal classifier. Data contains simulated falls.'},
    ])['snapshot_id']
    base=MatrixFlow({'store_root':str(tmp_path),'snapshot_id':snapshot,'question':'fall detection method',
        'config':RetrievalConfig().to_dict(),'task_type':'evidence_matrix',
        'matrix_fields':[{'id':'method','label':'Method','question':'What method is used?'}]}, {})
    return store,snapshot,FeedbackFlow(base)


def request(source=None):
    return {'question':'What evaluation protocol is provided?','query':'fall detection protocol',
        'sources':[source] if source else [],'kind':'protocol'}


def reply(flow,r,missing=False):
    ids=[] if missing else r['search']['candidate_ids'][:1]
    return {'request_id':r['id'],'status':'partial' if ids else 'not_found',
        'answer':flow.candidates[ids[0]]['text'] if ids else 'Not found in the supplied local passages.',
        'selected_ids':ids,'citations':[{'chunk_id':i,'quote':flow.candidates[i]['text']} for i in ids],
        'unresolved':['Real-world validation remains to be verified.']}


def output(flow,task,results,exercise):
    ids=list(flow.candidates)
    if task=='docs_scope':return {'title':'Fall detection comparison','subquestions':[{'id':'q1','question':'fall detection method protocol'}]}
    if task in {'docs_evidence','docs_synthesis'}:
        value={'selected_ids':ids,'gaps':[],'coverage':[{'facet_id':'q1','status':'partial','evidence_ids':ids}]}
        if task=='docs_synthesis':value['feedback_responses']=[reply(flow,r) for r in flow.requests.values()]
        return value
    if task=='docs_benchmark':
        value={'observations':['Protocol requires confirmation'],'limitations':['No semantic truth measurement']}
        if exercise:
            value['evidence_requests']=[request('fall-a.md')]
            value['discussion_request']={'question':'Are the two method results comparable?',
                'positions':[{'claim':flow.candidates[i]['text'],'citations':[{'chunk_id':i,'quote':flow.candidates[i]['text']}]} for i in ids[:2]]}
        return value
    if task=='docs_challenge':return {'checks':[],'conflicts':[]}
    if task=='docs_followup':return {'queries':[]}
    if task in {'docs_answer','docs_writer_update','docs_revise'}:
        rows=[]
        for source in flow.sources:
            c=next(c for c in flow.evidence(results) if c['source']==source)
            rows.append({'source':source,'cells':[{'field_id':'method','status':'extracted','value':c['text'],
                'citations':[{'chunk_id':c['id'],'quote':c['text']}]}]})
        value={'summary':'Compare only supplied passages.','rows':rows}
        if task=='docs_answer' and exercise:value['evidence_requests']=[request()]
        return value
    if task in {'docs_review','docs_rereview'}:
        value={'approved':not (exercise and task=='docs_review'),'findings':['Need independent support'] if exercise and task=='docs_review' else []}
        if exercise and task=='docs_review':value['evidence_requests']=[request()]
        return value
    if task in {'docs_writer_evidence','docs_audit_evidence'}:return reply(flow,flow.requests['feedback_docs_answer' if task=='docs_writer_evidence' else 'feedback_docs_review'])
    if task in {'docs_discuss_analyst','docs_discuss_auditor'}:
        position=flow.discussions[0]['positions'][0 if task=='docs_discuss_analyst' else 1]
        return {'discussion_id':'discussion_1','assessment':'inconclusive','position':position['claim'],
            'citations':position['citations'],'unresolved':['Different protocols prevent a reliable ranking.']}
    raise AssertionError(task)


def complete(tmp_path,exercise=True):
    store,snapshot,f=make(tmp_path);results={};created=set();completed=set();handoffs=[];tables=[]
    for _ in range(8):
        batch=f.next_batch(created,completed,results)
        if not batch:break
        assert not set(batch)&created
        tables.append(batch);created.update(batch)
        for task,(role,deps) in batch.items():
            assert set(deps)<=completed
            f.context_for(role,task,results)
            value=output(f,task,results,exercise)
            f.validate(task,value,results);results[task]=value;completed.add(task)
            handoffs.append({'stage':task,'role':role,'result':copy.deepcopy(value)})
    assert f.ready_to_finish(created,completed,results)
    value=f.finish(SimpleNamespace(ledger=SimpleNamespace(results=results)),{'approved':True,'reason':'Test'})
    value['team']={'is_simulated':True,'handoffs':handoffs,'roles':[{'role':r,'called':True} for r in
        ['research_leader',EVIDENCE,ANALYST,WRITER,AUDITOR]],'usage':{'model_calls':0,'total_tokens':0}}
    return store,snapshot,f,results,value,tables


def test_all_directed_routes_discussion_parent_gate_backup_and_replay(tmp_path):
    store,snapshot,f,results,value,tables=complete(tmp_path)
    report=value['feedback']
    assert len(report['requests'])==len(report['responses'])==3
    assert report['discussions'][0]['status']=='unresolved'
    assert len(report['discussions'][0]['replies'])==2
    assert set(tables[1])=={'docs_discuss_analyst','docs_discuss_auditor'}
    assert 'docs_writer_update' in tables[3] and tables[4]['docs_review'][1]==('docs_writer_update',)
    assert tables[5]['docs_revise'][1]==('docs_review','docs_audit_evidence')
    class Worker:
        def run(self,*args,**kwargs):return value
    service=Service(store,team=Worker())
    record=service.ask(snapshot,'fall detection',mode='team',task_type='evidence_matrix',matrix_fields=f.fields)
    assert record['status']=='success' and record['feedback_gate']['ok']
    assert service.replay(record['id'])['matches_saved_gate']
    backup=tmp_path/'backup'/'scitrace.sqlite3';store.backup(backup)
    assert Service(Store(backup.parent)).replay(record['id'])['matches_saved_gate']
    graph=service.export_graph(record['id'])
    assert {'evidence_request','evidence_response','bounded_discussion','discussion_position'}<={n['kind'] for n in graph['nodes']}


def test_no_requests_adds_no_feedback_or_discussion_tasks(tmp_path):
    _,_,f,results,value,tables=complete(tmp_path,exercise=False)
    assert len(results)==8 and len(tables)==3
    assert not value['feedback']['requests'] and not value['feedback']['discussions']


def test_synthesis_nested_quarantined_reply_is_not_sent_to_writer_or_auditor(tmp_path):
    _,_,f=make(tmp_path);results={}
    for task in ('docs_scope','docs_evidence','docs_benchmark','docs_challenge','docs_followup','docs_synthesis'):
        value=output(f,task,results,exercise=False)
        if task=='docs_benchmark':value['evidence_requests']=[request()]
        if task=='docs_synthesis':value['feedback_responses'][0]['answer']='This method achieves 9999% accuracy.'
        f.validate(task,value,results);results[task]=value
    original=copy.deepcopy(results)
    assert f.response_checks['feedback_docs_benchmark']['status']=='unverified'
    assert '9999' not in str(f.context_for(WRITER,'docs_answer',results))
    answer=output(f,'docs_answer',results,exercise=False)
    f.validate('docs_answer',answer,results);results['docs_answer']=answer
    assert '9999' not in str(f.context_for(AUDITOR,'docs_review',results))
    assert {k:results[k] for k in original}==original


@pytest.mark.parametrize('mutation',[
    lambda r:r.update(to_role='writer_agent'),
    lambda r:r.update(sources=['other-project.md']),
    lambda r:r.update(query='x'*401),
])
def test_invalid_routes_and_scope_stop_before_search(tmp_path,mutation):
    _,_,f=make(tmp_path);r=request();mutation(r)
    with pytest.raises(ValueError):f.register_request('docs_benchmark',{'evidence_requests':[r]})
    assert not f.requests


def test_request_and_response_budgets_and_unknown_support(tmp_path):
    _,_,f=make(tmp_path)
    with pytest.raises(ValueError):f.register_request('docs_benchmark',{'evidence_requests':[request(),request()]})
    f.register_request('docs_benchmark',{'evidence_requests':[request('fall-a.md')]})
    r=f.requests['feedback_docs_benchmark']
    assert all(f.candidates[i]['source']=='fall-a.md' for i in r['search']['candidate_ids'])
    with pytest.raises(ValueError):f.register_request('docs_benchmark',{'evidence_requests':[request()]})
    with pytest.raises(ValueError):f.register_request('docs_revise',{'evidence_requests':[request()]})
    a=reply(f,r);a['answer']='The detector is 99% accurate.'
    assessment=f.response(a,r,{})
    assert assessment['status']=='unverified' and not f.extra_ids
    # A failed content check is retained but cannot be reused or promoted.
    with pytest.raises(ValueError):f.response(a,r,{})
    _,_,f=make(tmp_path);f.register_request('docs_benchmark',{'evidence_requests':[request('fall-a.md')]})
    r=f.requests['feedback_docs_benchmark']
    a=reply(f,r,missing=True);a['unresolved']=[]
    with pytest.raises(ValueError):f.response(a,r,{})
    f.response(reply(f,r,missing=True),r,{})
    assert f.report()['responses'][0]['status']=='not_found'


@pytest.mark.parametrize('path',['response_quote','response_route','hidden_disagreement','extra_round','handoff'])
def test_parent_rejects_forged_feedback_even_if_worker_approved(tmp_path,path):
    store,snapshot,f,results,value,_=complete(tmp_path)
    report=copy.deepcopy(value['feedback']);team=copy.deepcopy(value['team'])
    if path=='response_quote':report['responses'][0]['citations'][0]['quote']='An invented source quotation.'
    elif path=='response_route':report['requests'][0]['to_role']=WRITER
    elif path=='hidden_disagreement':report['discussions'][0]['unresolved']=[]
    elif path=='extra_round':report['discussions'].append(copy.deepcopy(report['discussions'][0]))
    else:team['handoffs']=[]
    assert not validate_feedback(report,value['evidence'],store.snapshot(snapshot)[1],team)['ok']


def test_second_dispute_is_retained_but_not_scheduled(tmp_path):
    _,_,f=make(tmp_path);ids=list(f.candidates)
    dispute={'question':'Are the protocols equivalent?','positions':[
        {'claim':f.candidates[i]['text'],'citations':[{'chunk_id':i,'quote':f.candidates[i]['text']}]} for i in ids[:2]]}
    f.register_discussion('docs_benchmark',{'discussion_request':dispute},{})
    f.register_discussion('docs_challenge',{'discussion_request':dispute},{})
    assert f.report()['discussions'][1]['status']=='deferred_budget'
    assert f.report()['discussions'][1]['unresolved']==[dispute['question']]
    with pytest.raises(ValueError):f.validate('docs_revise',{'discussion_request':dispute},{})


def test_feedback_api_background_job_history_and_static_renderer(tmp_path):
    import time
    from fastapi.testclient import TestClient
    from scitrace_langchain.api import create_app
    store,snapshot,f,_,value,_=complete(tmp_path)
    class Worker:
        def run(self,*args,**kwargs):return value
    with TestClient(create_app(store.root,team=Worker())) as c:
        assert c.get('/static/feedback.js').status_code==200
        assert '/static/feedback.js' in c.get('/').text
        status=c.get('/api/status').json()
        assert status['team']['feedback']['limits']['discussion_rounds']==1
        job=c.post('/api/ask',json={'question':'fall detection','snapshot_id':snapshot,'mode':'team',
            'task_type':'evidence_matrix','matrix_fields':f.fields}).json()
        for _ in range(300):
            state=c.get('/api/jobs/'+job['job_id']).json()
            if state['status'] in {'completed','failed'}:break
            time.sleep(.01)
        assert state['status']=='completed',state
        record=c.get('/api/records/'+state['result_id']).json()
        assert record['feedback_gate']['ok'] and len(record['feedback']['responses'])==3
        assert c.post('/api/replay/'+record['id'],json={}).json()['matches_saved_gate']


def test_short_qa_routes_analyst_question_to_evidence_before_writer(tmp_path):
    from scitrace_langchain.document_flow import DocumentFlow
    store=Store(tmp_path);snapshot=store.ingest([{'source':'fall.md','text':'Fall detection protocol uses independent participants.'}])['snapshot_id']
    f=FeedbackFlow(DocumentFlow({'store_root':str(tmp_path),'snapshot_id':snapshot,'question':'fall detection',
        'config':RetrievalConfig().to_dict()},{}))
    f.register_request('docs_benchmark',{'evidence_requests':[request()]})
    created=completed=set(f.initial_dag)
    batch=f.next_batch(created,completed,{'docs_benchmark':{}})
    assert set(batch)=={'docs_initial_evidence'} and batch['docs_initial_evidence'][0]==EVIDENCE
    c=f.context_for(EVIDENCE,'docs_initial_evidence',{})
    assert c['request']['id']=='feedback_docs_benchmark'
    f.validate('docs_initial_evidence',reply(f,c['request']),{})
    assert len(f.report()['responses'])==1


def test_feedback_dereferences_chunk_ids_within_snapshot_and_source_scope(tmp_path):
    _,_,f=make(tmp_path)
    chunks=list(f.candidates.values());ident=chunks[0]['id'];other=chunks[1]['id']
    r={'question':'What is the original text?', 'query':ident+' '+other+' content',
       'sources':[chunks[0]['source']],'kind':'data'}
    f.register_request('docs_benchmark',{'evidence_requests':[r]})
    result=f.requests['feedback_docs_benchmark']['search']
    assert result['candidate_ids']==[ident]
    assert result['direct_ids']==[ident] and result['lookup']=='snapshot_chunk_id'
    assert result['external_requests']==0
    context=f.context_for(EVIDENCE,'docs_initial_evidence',{})
    assert [c['id'] for c in context['original_chunks']]==[ident]
    assert context['result_schema']['properties']['request_id']['enum']==['feedback_docs_benchmark']
    assert context['result_schema']['properties']['selected_ids']['items']['enum']==[ident]
    valid=reply(f,context['request'])
    f.validate('docs_initial_evidence',valid,{})


def test_empty_feedback_uses_explicit_not_found_contract_and_safe_error(tmp_path):
    from scitrace_langchain.feedback import FeedbackValidationError
    _,_,f=make(tmp_path)
    r=request();r['query']='zxqvnooverlap987654'
    f.register_request('docs_benchmark',{'evidence_requests':[r]})
    context=f.context_for(EVIDENCE,'docs_initial_evidence',{})
    assert context['original_chunks']==[]
    assert context['result_schema']['properties']['status']['enum']==['not_found']
    bad=reply(f,context['request'],missing=True);bad['selected_ids']=['chunk_foreign']
    with pytest.raises(FeedbackValidationError) as error:f.validate('docs_initial_evidence',bad,{})
    assert error.value.code=='feedback_foreign_passage'
    assert error.value.field=='selected_ids'
    assert not f.responses and not f.extra_ids
    f.validate('docs_initial_evidence',reply(f,context['request'],missing=True),{})


def test_feedback_request_binds_reply_schema_to_current_task(tmp_path):
    from scitrace_langchain.feedback import FeedbackValidationError
    _,_,f=make(tmp_path);f.register_request('docs_benchmark',{'evidence_requests':[request()]})
    with pytest.raises(FeedbackValidationError) as error:
        f.validate('docs_initial_evidence',{'selected_ids':[],'gaps':[]},{})
    assert error.value.code=='feedback_response_schema' and error.value.field=='result'
    assert not f.responses


def test_worker_cannot_hide_unresolved_requests_by_omitting_feedback_summary(tmp_path):
    store,snapshot,f,_,value,_=complete(tmp_path)
    value.pop('feedback')
    class Worker:
        def run(self,*args,**kwargs):return value
    record=Service(store,team=Worker()).ask(snapshot,'fall detection',mode='team',task_type='evidence_matrix',matrix_fields=f.fields)
    assert record['status']=='blocked' and record['feedback_gate']['errors']==[{'code':'missing_directed_feedback'}]


def test_qa_analyst_has_the_passages_underlying_measured_ranks(tmp_path):
    from scitrace_langchain.document_flow import DocumentFlow
    store=Store(tmp_path);snapshot=store.ingest([{'source':'report.md','text':'Fall risk was measured after 12 weeks.'}])['snapshot_id']
    f=DocumentFlow({'store_root':str(tmp_path),'snapshot_id':snapshot,'question':'fall risk',
                    'config':RetrievalConfig().to_dict()}, {})
    chunks=f.payloads[ANALYST]['candidate_chunks']
    assert {c['id'] for c in chunks}==set(f.candidates)
    assert chunks[0]['text']==f.candidates[chunks[0]['id']]['text']

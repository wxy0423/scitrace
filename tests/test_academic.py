"""Public-metadata boundaries, manuscript separation and explicit minimal edits."""
import copy
import json
from pathlib import Path
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from scitrace_langchain.api import create_app
from scitrace_langchain.article_flow import ArticleReviewFlow
from scitrace_langchain.manuscripts import create_manuscript,get_manuscript,local_checks,validate_review,apply_revision
from scitrace_langchain.papers import PaperCatalog,bibliography
from scitrace_langchain.retrieval import RetrievalConfig
from scitrace_langchain.service import Service
from scitrace_langchain.store import Store


def raw_paper(doi='10.1234/fall',venue='Sensors',year=2020):
    return {'DOI':doi,'title':['Fall detection study'],'container-title':[venue],'published':{'date-parts':[[year]]},
        'author':[{'given':'A','family':'Researcher'}],'type':'journal-article','is-referenced-by-count':12,
        'abstract':'<jats:p>Simulated falls require real-world verification.</jats:p>'}


def fixture_catalog(store):
    def response(request):
        if request.url.path=='/works':return httpx.Response(200,json={'message':{'items':[
            raw_paper(),raw_paper(),raw_paper('10.1234/other','Other venue'),raw_paper('10.1234/old',year=2000)]}})
        if 'not-found' in request.url.path:return httpx.Response(404)
        return httpx.Response(200,json={'message':raw_paper()})
    return PaperCatalog(store,transport=httpx.MockTransport(response))


def article(store):
    return create_manuscript(store,'Fall test','We detect detect falls.\n\nTP=80, FN=20, Recall=99%.\n\nAll falls are detected.')


def language_review(a):
    hint=next(h for h in local_checks(a) if h['category']=='language')
    return {'summary':'Check these suggestions.','issues':[{'id':'i1','category':'language','severity':'suggestion',
        'paragraph_id':hint['paragraph_id'],'quote':hint['quote'],'reason':'Repeated word.',
        'evidence_status':'internal','citations':[],'replacement':hint['replacement']}]}


def test_review_evidence_reads_manuscript_without_using_it_as_independent_proof(tmp_path):
    from scitrace_langchain.document_flow import EVIDENCE
    store = Store(tmp_path)
    manuscript = article(store)
    snapshot = store.ingest([{'source': 'reference.md', 'text': 'Independent falls require real-world verification.'}])['snapshot_id']
    flow = ArticleReviewFlow({'store_root': str(tmp_path), 'snapshot_id': snapshot,
        'manuscript_id': manuscript['id'], 'question': 'Check the draft',
        'config': RetrievalConfig().to_dict(), 'task_type': 'article_review'}, {})
    context = flow.context_for(EVIDENCE, 'docs_evidence', {})
    assert context['manuscript']['paragraphs'] == manuscript['paragraphs']
    assert 'independent reference candidates' in context['manuscript_scope']
    assert all(c['version'] != manuscript['sha256'] for c in flow.candidates.values())


def test_crossref_dedup_filters_reading_scope_and_bibliography(tmp_path):
    store=Store(tmp_path);catalog=fixture_catalog(store)
    result=catalog.search('fall detection',year_from=2010,venues=['Sensors'])
    assert len(result['papers'])==1 and len(result['excluded'])==2
    p=result['papers'][0]
    assert p['reading_scope']=='abstract' and p['peer_review_status']=='not_independently_verified'
    assert '<jats:' not in p['abstract'] and p['url'].startswith('https://doi.org/')
    collection=catalog.collection(result['id'],[p['id']])
    manifest,_=store.snapshot(collection['snapshot_id'])
    assert 'Publisher-deposited abstract' in manifest['documents'][0]['text']
    assert '@article' in bibliography(collection['papers']) and '10.1234/fall' in bibliography(collection['papers'])
    assert catalog.lookup('10.1234/fall')['found']
    assert not catalog.lookup('10.1234/not-found')['found']


def test_metadata_failure_never_becomes_fixture_success(tmp_path):
    catalog=PaperCatalog(Store(tmp_path),transport=httpx.MockTransport(lambda r:httpx.Response(503)))
    with pytest.raises(ValueError,match='HTTP 503'):catalog.search('fall detection')
    with pytest.raises(ValueError,match='DOI'):catalog.lookup('http://127.0.0.1/private')


@pytest.mark.parametrize('payload',[{'message':None},{'message':[]},{'message':{'items':None}}])
def test_malformed_metadata_response_is_a_clear_failure(tmp_path,payload):
    catalog=PaperCatalog(Store(tmp_path),transport=httpx.MockTransport(lambda r:httpx.Response(200,json=payload)))
    with pytest.raises(ValueError,match='有效结果'):catalog.search('fall detection')


def test_anchored_rules_and_explicit_application_preserve_original_and_numbers(tmp_path):
    store=Store(tmp_path);a=article(store);review=language_review(a)
    assert {h['category'] for h in local_checks(a)}=={'language','consistency'}
    assert validate_review(review,a,[])['ok']
    record=store.save('answer',{'task_type':'article_review','status':'success','manuscript_id':a['id'],
        'article_review':review,'evidence':[]})
    revised=apply_revision(store,record['id'],['i1'])
    assert 'detect detect' not in revised['text'] and 'Recall=99%' in revised['text']
    assert get_manuscript(store,a['id'])['text']==a['text']
    assert revised['parent_manuscript_id']==a['id']
    with pytest.raises(ValueError):apply_revision(store,record['id'],[])


@pytest.mark.parametrize('returned_id',[None,'manuscript_wrong'])
def test_failed_review_replay_preserves_the_same_request_binding_check(tmp_path,returned_id):
    from scitrace_langchain.team_bridge import TeamFailure
    store=Store(tmp_path);a=article(store)
    class FailedWorker:
        def run(self,*args,**kwargs):
            raise TeamFailure('Explicit test failure',{'evidence':[],
                'manuscript_id':returned_id,'team':{'is_simulated':True,'usage':{'model_calls':0}}})
    r=Service(store,team=FailedWorker()).ask('','Review test',mode='team',task_type='article_review',manuscript_id=a['id'])
    assert r['status']=='team_error'
    assert Service(store).replay(r['id'])['matches_saved_gate']
    assert get_manuscript(store,a['id'])==a


def test_factual_issue_requires_independent_evidence_and_exact_anchor(tmp_path):
    store=Store(tmp_path);a=article(store);review=language_review(a)
    issue=review['issues'][0];issue.update(category='factual',evidence_status='contradicted',replacement='')
    assert not validate_review(review,a,[])['ok']
    own=store.ingest([{'source':'copy.md','text':a['text']}])['snapshot_id']
    c=store.snapshot(own)[1][0]
    issue['citations']=[{'chunk_id':c['id'],'quote':c['text']}]
    assert 'invalid_review_citation' in {e['code'] for e in validate_review(review,a,[c])['errors']}
    issue.update(category='language',evidence_status='internal',citations=[],replacement='detect 100%')
    assert 'invented_revision_number' in {e['code'] for e in validate_review(review,a,[])['errors']}
    issue['quote']='An invented manuscript passage.'
    assert 'invalid_article_anchor' in {e['code'] for e in validate_review(review,a,[])['errors']}


def test_unresolved_internal_numeric_results_cannot_be_rewritten(tmp_path):
    store=Store(tmp_path);a=article(store);r=language_review(a)
    p=next(p for p in a['paragraphs'] if 'Recall' in p['text'])
    r['issues'][0].update(category='consistency',paragraph_id=p['id'],quote='Recall=99%',replacement='Recall=99%')
    assert 'unverified_result_rewrite' in {e['code'] for e in validate_review(r,a,[])['errors']}


def test_malformed_citation_is_blocked_instead_of_crashing(tmp_path):
    store=Store(tmp_path);a=article(store);r=language_review(a)
    r['issues'][0]['citations']=[{'chunk_id':'unknown','quote':['bad']}]
    assert not validate_review(r,a,[])['ok']


def test_overlapping_changes_and_unpublished_review_are_not_applied(tmp_path):
    store=Store(tmp_path);a=article(store);r=language_review(a)
    r['issues'].append({**r['issues'][0],'id':'i2'})
    record=store.save('answer',{'task_type':'article_review','status':'success','manuscript_id':a['id'],
        'article_review':r,'evidence':[]})
    with pytest.raises(ValueError,match='重叠'):apply_revision(store,record['id'],['i1','i2'])
    failed=store.save('answer',{**record,'status':'blocked'})
    with pytest.raises(ValueError,match='已发布'):apply_revision(store,failed['id'],['i1'])


def test_article_flow_can_run_without_reference_snapshot(tmp_path):
    store=Store(tmp_path);a=article(store)
    f=ArticleReviewFlow({'store_root':str(tmp_path),'snapshot_id':'','question':'fall detection review',
        'task_type':'article_review','config':RetrievalConfig().to_dict(),'manuscript_id':a['id']},{})
    assert not f.candidates and f.hints
    assert 'manuscript' in f.context_for('experiment_agent','docs_scope',{})
    assert f.payloads['writer_agent']['skill']['sha256']


def test_api_article_review_jobs_apply_and_replay(tmp_path):
    store=Store(tmp_path);a=article(store);review=language_review(a)
    class CompletedWorker:
        def run(self,*args,**kwargs):
            assert kwargs['manuscript_id']==a['id'] and kwargs['task_type']=='article_review'
            return {'manuscript_id':a['id'],'article_review':review,'approved':True,'evidence':[],
                'proposed_answer':{'abstain':True,'claims':[]},'review':{'approved':True,'findings':[]},
                'final_decision':{'approved':True},'team':{'is_simulated':True,
                'usage':{'model_calls':0,'total_tokens':0},'roles':[{'role':r,'called':True} for r in
                ['research_leader','literature_ideation_agent','experiment_agent','writer_agent','auditor_agent']]}}
    with TestClient(create_app(tmp_path,team=CompletedWorker(),papers=fixture_catalog(store))) as client:
        assert client.get('/api/manuscripts').json()[0]['id']==a['id']
        assert len(client.get('/api/manuscripts/'+a['id']+'/checks').json()['issues'])==2
        job=client.post('/api/ask',json={'question':'Review fall detection manuscript','mode':'team',
            'task_type':'article_review','manuscript_id':a['id']}).json()
        for _ in range(300):
            state=client.get('/api/jobs/'+job['job_id']).json()
            if state['status'] in {'completed','failed'}:break
            time.sleep(.01)
        assert state['status']=='completed',state
        record=client.get('/api/records/'+state['result_id']).json()
        assert record['status']=='success' and record['report_gate']['ok']
        graph=client.get('/api/graph/'+record['id']).json()
        assert any(n['kind']=='review_issue' and n['quote']=='detect detect' for n in graph['nodes'])
        assert not any(not n['id'] for n in graph['nodes'])
        assert client.post('/api/replay/'+record['id'],json={}).json()['matches_saved_gate']
        revision=client.post('/api/reviews/'+record['id']+'/apply',json={'issue_ids':['i1']}).json()
        assert revision['parent_manuscript_id']==a['id']
        search=client.post('/api/papers/search',json={'topic':'fall detection','venues':['Sensors'],'year_from':2010}).json()
        assert search['papers']
        assert client.get('/api/papers/'+search['id']+'/bibtex').status_code==200
        demo=client.post('/api/academic/demo',json={}).json()
        assert demo['model_calls']==0 and demo['manuscript']['is_test_fixture']
        assert demo['snapshot_id'] and 'Recall=99%' in demo['manuscript']['text']
        assert client.post('/api/ask',json={'question':'Check','mode':'team','task_type':'article_review'}).status_code==400

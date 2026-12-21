"""Joint-concept precision, bounded retrieval and transparent Scholar handoff."""
from urllib.parse import parse_qs,urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from scitrace_langchain.api import create_app
from scitrace_langchain.paper_query import prepare_query,matches,scholar_url
from scitrace_langchain.papers import PaperCatalog
from scitrace_langchain.store import Store


def raw(doi,title,abstract='',kind='journal-article',citations=20,venue='Example Journal'):
    return {'DOI':doi,'title':[title],'abstract':abstract,'type':kind,
        'container-title':[venue],'published':{'date-parts':[[2025]]},'is-referenced-by-count':citations}


@pytest.mark.parametrize('query',['跌倒检测 深度学习','跌倒检测, 深度学习','fall detection, deep learning',
    'fall detection deep learning','fall detection AND deep learning','基于深度学习的跌倒检测论文'])
def test_joint_query_keeps_two_concepts(query):
    plan=prepare_query(query)
    assert {g['label'] for g in plan['groups']}=={'跌倒检测','深度学习'}
    assert len(plan['groups'])==2 and 1<=len(plan['queries'])<=3
    assert matches({'title':'CNN based fall detection','abstract':''},plan)[0]
    assert not matches({'title':'Fall detection using thresholds','abstract':''},plan)[0]
    assert not matches({'title':'Deep learning for image compression','abstract':''},plan)[0]


def test_explicit_cnn_is_not_broadened_to_every_deep_learning_family():
    plan=prepare_query('跌倒检测 CNN')
    assert {g['label'] for g in plan['groups']}=={'跌倒检测','CNN'}
    assert not matches({'title':'LSTM fall detection'},plan)[0]
    assert matches({'title':'Convolutional neural network fall detection'},plan)[0]
    assert not matches({'title':'fall detection using abcnnxyz'},plan)[0]


def test_unknown_subject_is_retained_and_scholar_query_is_encoded():
    plan=prepare_query('跌倒检测, 深度学习, 隐私保护')
    assert plan['groups'][-1]['label']=='隐私保护' and not plan['groups'][-1]['dictionary_expansion']
    url=scholar_url(plan,2025,2026);parts=urlsplit(url);q=parse_qs(parts.query)
    assert parts.hostname=='scholar.google.com' and q['as_ylo']==['2025'] and q['as_yhi']==['2026']
    assert 'fall detection' in q['q'][0] and 'deep learning' in q['q'][0] and '隐私保护' in q['q'][0]


def test_or_is_explicit_not_silent_relaxation():
    plan=prepare_query('跌倒检测,深度学习','any')
    assert matches({'title':'Deep learning for compression'},plan)[0]
    assert ' OR ' in plan['scholar_query']
    assert not matches({'title':'A history of medieval pottery'},plan)[0]


@pytest.mark.parametrize('value',['??','a,b,c,d,e,f','',None])
def test_invalid_or_unbounded_query_rejected(value):
    with pytest.raises(ValueError):prepare_query(value)


def test_crossref_joint_filters_dedup_bounds_and_receipts(tmp_path):
    calls=[]
    def response(request):
        calls.append(dict(request.url.params))
        return httpx.Response(200,json={'message':{'items':[
            raw('10.1234/good','CNN based fall detection','We use a convolutional neural network.'),
            raw('10.1234/good','CNN based fall detection','Duplicate.'),
            raw('10.1234/fall','Fall detection using thresholds'),
            raw('10.1234/deep','Deep learning for compression'),
            raw('10.1234/pre','Deep learning fall detection',kind='posted-content'),
            raw('10.1234/low','Deep learning fall detection',citations=2),
            raw('10.1234/missing','Deep learning fall detection'),
        ]}})
    catalog=PaperCatalog(Store(tmp_path),transport=httpx.MockTransport(response))
    result=catalog.search('跌倒检测 深度学习',publication_scope='published',min_citations=10,require_abstract=True)
    assert [p['doi'] for p in result['papers']]==['10.1234/good']
    assert len(calls)==3 and len(result['requests'])==3 and result['candidate_count']==6
    assert all(int(c['rows'])<=80 for c in calls)
    assert all('跌倒' not in c['query.bibliographic'] for c in calls)
    assert all(m['matched'] for m in result['papers'][0]['concept_matches'])
    assert result['papers'][0]['screening']['ccf_rank']=='not_verified'
    assert result['model_calls']==0 and len(result['excluded'])==5
    # The matched record still uses the existing collection and citation path.
    collection=catalog.collection(result['id'],[result['papers'][0]['id']])
    assert catalog.store.snapshot(collection['snapshot_id'])[1]


def test_exact_venue_is_not_publisher_substring(tmp_path):
    catalog=PaperCatalog(Store(tmp_path),transport=httpx.MockTransport(lambda r:httpx.Response(200,json={'message':{'items':[
        raw('10.1234/a','Fall detection',venue='IEEE Journal Example'),
        raw('10.1234/b','Fall detection',venue='IEEE Conference Other'),
    ]}})))
    assert len(catalog.search('跌倒检测',venues=['IEEE Journal Example'],venue_match='exact')['papers'])==1
    assert not catalog.search('跌倒检测',venues=['IEEE'],venue_match='exact')['papers']
    assert len(catalog.search('跌倒检测',venues=['IEEE'],venue_match='contains')['papers'])==2


def test_multimodal_fusion_english_expansion_and_hyphenated_terms():
    plan=prepare_query('跌倒检测 模态融合 深度学习')
    assert len(plan['groups'])==3
    assert all(not any('\u3400'<=c<='\u9fff' for c in q) for q in plan['queries'])
    assert matches({'title':'Deep learning for multi-modal sensor fusion in fall detection'},plan)[0]
    assert not matches({'title':'Deep learning for nuclear fusion'},plan)[0]


def test_paper_types_are_filtered_before_candidate_limit_and_zero_has_diagnostics(tmp_path):
    calls=[]
    def response(r):
        calls.append(dict(r.url.params))
        return httpx.Response(200,json={'message':{'items':[raw('10.1234/fall','Fall detection',citations=0)]}})
    result=PaperCatalog(Store(tmp_path),transport=httpx.MockTransport(response)).search('跌倒检测',
        publication_scope='published',min_citations=20)
    assert 'type:journal-article' in calls[0]['filter'] and 'type:proceedings-article' in calls[0]['filter']
    assert 'type:posted-content' not in calls[0]['filter']
    assert result['screening_summary']['first_rejection_counts']['引用次数未达到门槛或来源未提供次数']==1
    assert result['diagnostic_candidates'][0]['doi']=='10.1234/fall'
    assert result['filters']['min_citations']==20 and not result['papers']


def test_preview_is_local_and_scholar_handoff_does_not_claim_import(tmp_path):
    store=Store(tmp_path)
    catalog=PaperCatalog(store,transport=httpx.MockTransport(lambda r:pytest.fail('Preview must not query a provider')))
    with TestClient(create_app(tmp_path,papers=catalog)) as client:
        result=client.post('/api/papers/plan',json={'topic':'跌倒检测 深度学习','year_from':2025,'year_to':2026})
        assert result.status_code==200
        value=result.json()
        assert value['external_requests']==value['model_calls']==0 and value['scholar_url'].startswith('https://scholar.google.com/')
        assert not client.get('/api/papers').json()
        assert client.post('/api/papers/plan',json={'topic':'fall','year_from':2026,'year_to':2025}).status_code==400
        assert client.post('/api/papers/search',json={'topic':'fall','min_citations':-1}).status_code==422

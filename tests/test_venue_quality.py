"""Quality signals must be sourced, exact, versioned and distinct from paper validity."""
import httpx
import pytest
from fastapi.testclient import TestClient

from scitrace_langchain.api import create_app
from scitrace_langchain.papers import PaperCatalog, paper
from scitrace_langchain.store import Store
from scitrace_langchain.venue_quality import VenueQuality, accepts, validate_entries


def entry(**kwargs):
    return {'scheme':'JCR','venue':'Example Journal','rank':'Q1','publication_type':'journal','year':2025,
        'category':'COMPUTER SCIENCE, ARTIFICIAL INTELLIGENCE','edition':'Test fixture, not real ranking',
        'source_url':'https://example.org/jcr-fixture','checked_at':'2026-10-19',**kwargs}


def raw(doi='10.1234/example',venue='Example Journal',citations=50,kind='journal-article'):
    return {'DOI':doi,'title':['Deep learning for fall detection'],'container-title':[venue],
        'type':kind,'is-referenced-by-count':citations,'published':{'date-parts':[[2025]]}}


def test_exact_names_no_rank_inheritance_for_preprints_or_similar_titles(tmp_path):
    quality=VenueQuality(Store(tmp_path))
    known=paper(raw(venue='Pattern Recognition'))
    assert accepts(quality.signals(known),'ccf_ab')
    assert not accepts(quality.signals(known),'ccf_a')
    letters=quality.signals(paper(raw(venue='Pattern Recognition Letters')))
    assert {s['rank'] for s in letters}=={'C'} and not accepts(letters,'ccf_ab')
    assert not quality.signals(paper(raw(venue='IEEE Transactions on Pattern Analysis and Machine Intelligence',kind='posted-content')))
    assert all(s['edition'] and s['source_url'] and s['checked_at'] for s in quality.signals(known))
    assert not quality.signals(known,year=2025)


def test_jcr_categories_conflicts_and_scie_are_separate(tmp_path):
    quality=VenueQuality(Store(tmp_path))
    quality.import_catalog('fixture',[entry(),entry(category='ENGINEERING',rank='Q3'),
        entry(scheme='SCIE',rank='indexed',category='')])
    p=paper(raw())
    signals=quality.signals(p)
    assert accepts(signals,'scie') and not accepts(signals,'jcr_q1')
    assert accepts(quality.signals(p,category=entry()['category']),'jcr_q1')
    assert not accepts(quality.signals(p,year=2024),'scie')
    # Same year/category conflicts cannot be resolved in favor of Q1 silently.
    quality.import_catalog('conflict',[entry(rank='Q2')])
    conflicting=quality.signals(p,category=entry()['category'])
    assert not accepts(conflicting,'jcr_q12')
    assert all(s['status']=='conflicting_catalogs' for s in conflicting)


def test_issn_and_latest_metric_year_with_explicit_provenance(tmp_path):
    quality=VenueQuality(Store(tmp_path))
    quality.import_catalog('old',[entry(year=2024,rank='Q3',issns=['1234-567X'])])
    saved=quality.import_catalog('new',[entry(issns=['1234-567X'])])
    p=paper({**raw(venue='Provider alternate title'),'ISSN':['1234-567x']})
    signals=quality.signals(p)
    assert accepts(signals,'jcr_q1') and signals[0]['match_basis']=='ISSN'
    assert signals[0]['catalog_sha256']==saved['sha256']
    assert signals[0]['provenance']=='user_supplied_not_independently_verified'
    assert not accepts(quality.signals(p,year=2024),'jcr_q1')
    assert quality.store.audit()['ok']


def test_conference_alias_does_not_upgrade_workshops_or_journal_articles(tmp_path):
    quality=VenueQuality(Store(tmp_path))
    quality.import_catalog('fixture',[entry(scheme='CCF',venue='Example Research Conference',rank='A',publication_type='conference',aliases=['ERC'])])
    assert accepts(quality.signals(paper(raw(venue='2025 Example Research Conference',kind='proceedings-article'))),'ccf_a')
    assert not quality.signals(paper(raw(venue='2025 Example Research Conference Workshops',kind='proceedings-article')))
    assert not quality.signals(paper(raw(venue='ERC',kind='journal-article')))


@pytest.mark.parametrize('change',[{'scheme':'SCI'},{'scheme':[]},{'rank':[]},{'rank':'Q9'},
    {'category':''},{'year':True},{'source_url':'javascript:alert(1)'},{'source_url':'https://user:pass@example.org'},
    {'checked_at':'2100-01-01'},{'checked_at':'bad-date'},{'issns':['bad']},{'aliases':['P']},
    {'publication_type':'conference'},{'extra':'unsupported'}])
def test_invalid_catalog_not_persisted(tmp_path,change):
    quality=VenueQuality(Store(tmp_path))
    with pytest.raises(ValueError):quality.import_catalog('bad',[entry(**change)])
    assert len(quality.catalogs())==1


def test_rank_and_citation_filters_preflight_and_saved_reference(tmp_path):
    store=Store(tmp_path);calls=[]
    def response(request):
        calls.append(request)
        return httpx.Response(200,json={'message':{'items':[
            raw('10.1234/a','Pattern Recognition',80),raw('10.1234/b','Pattern Recognition',2),
            raw('10.1234/c','Unlisted Journal',500)]}})
    catalog=PaperCatalog(store,transport=httpx.MockTransport(response))
    with pytest.raises(ValueError,match='没有发起外部检索'):catalog.search('跌倒检测 深度学习',quality_filter='jcr_q1')
    assert not calls
    result=catalog.search('跌倒检测 深度学习',quality_filter='ccf_ab',min_citations=10,sort='citations')
    assert [p['doi'] for p in result['papers']]==['10.1234/a'] and len(result['excluded'])==2
    assert result['papers'][0]['screening']['ccf_rank']=='B'
    assert result['quality_catalogs'][0]['entry_count']==681
    saved=catalog.collection(result['id'],[result['papers'][0]['id']])
    text=store.snapshot(saved['snapshot_id'])[0]['documents'][0]['text']
    assert 'CCF B' in text and 'Crossref cited-by count: 80' in text
    # Category spelling normalization must agree in preflight and matching.
    VenueQuality(store).import_catalog('fixture',[entry(venue='Pattern Recognition',category='Computer Science & AI')])
    assert catalog.search('跌倒检测 深度学习',quality_filter='jcr_q1',quality_category='computer science and AI')['papers']


def test_catalog_api_is_local_persists_in_backup_and_rejects_invalid(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        assert len(client.get('/api/papers/catalogs').json())==1
        result=client.post('/api/papers/catalogs',json={'title':'fixture','entries':[entry()]})
        assert result.status_code==200
        assert result.json()['provenance']=='user_supplied_not_independently_verified'
        assert len(client.get('/api/papers/catalogs').json())==2
        assert client.post('/api/papers/catalogs',json={'title':'bad','entries':[entry(source_url='file:///private')]}).status_code==400
        assert client.post('/api/papers/search',json={'topic':'fall detection','quality_filter':'invented'}).status_code==422
    copyfile=tmp_path/'backup.sqlite3';Store(tmp_path).backup(copyfile)
    from sqlite3 import connect
    with connect(copyfile) as db:
        assert db.execute("SELECT count(*) FROM records WHERE kind='venue_catalog'").fetchone()[0]==2

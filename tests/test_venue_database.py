"""Real CCF seed and database migration, rollback, ambiguity, replay and scale contracts."""
import copy
import json
import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

from scitrace_langchain.api import create_app
from scitrace_langchain.papers import PaperCatalog
from scitrace_langchain.store import Store
from scitrace_langchain.venue_import import read_catalog
from scitrace_langchain.venue_quality import VenueQuality,accepts,validate_entries


def row(**kw):
    return {'venue':'Fixture Journal','scheme':'JCR','rank':'Q1','publication_type':'journal','year':2025,
        'release_year':2026,'category':'FIXTURE CATEGORY','edition':'Test fixture only',
        'source_url':'https://example.org/fixture','checked_at':'2026-10-19',**kw}


def test_real_ccf_seed_counts_and_identity_with_missing_metadata(tmp_path):
    d=VenueQuality(Store(tmp_path)).database;s=d.stats()
    assert s['counts']['venues']==677 and s['counts']['venue_ratings']==681
    assert s['counts']['venue_identifiers']==0 and s['pending_schemes']==['SCIE','JCR']
    assert d.browse(kind='journal')['total']==291
    assert d.browse(kind='conference')['total']==386
    iclr=d.compare({'publication_type':'proceedings-article','venue':'2026 International Conference on Learning Representations'})
    assert accepts(iclr['signals'],'ccf_a')
    icmi=d.compare({'publication_type':'proceedings-article','venue':'Proceedings of the 19th ACM International Conference on Multimodal Interaction'})
    assert {r['rank'] for r in icmi['signals']}=={'C'}
    pr=d.browse(query='Pattern Recognition',kind='journal')
    exact=next(v for v in pr['items'] if v['name']=='Pattern Recognition')
    assert not exact['official_url'] and not exact['identifiers']
    assert exact['bibliography_url'].startswith('http')
    assert exact['ratings'][0]['source_locator'].startswith('PDF page ')
    assert d.integrity()['ok']
    assert VenueQuality(Store(tmp_path)).database.stats()['counts']==s['counts']


def test_source_versions_and_deactivation_leave_old_checks_immutable(tmp_path):
    q=VenueQuality(Store(tmp_path));d=q.database
    q.import_catalog('old',[row(year=2024,rank='Q3')])
    p={'venue':'Fixture Journal','publication_type':'journal-article','doi':'10.1234/old','title':'Fixture'}
    old=d.compare(p);cid=d.save_checks([(p,old)])[0];saved=d.check(cid)
    latest=q.import_catalog('new',[row()])
    assert accepts(d.compare(p)['signals'],'jcr_q1')
    assert not accepts(d.compare(p,year=2024)['signals'],'jcr_q1')
    d.set_active(latest['id'],False)
    assert {s['rank'] for s in d.compare(p)['signals']}=={'Q3'}
    assert d.check(cid)==saved
    d.set_active(latest['id'],True)
    assert accepts(d.compare(p)['signals'],'jcr_q1')
    assert q.store.audit()['ok']


def test_legacy_immutable_catalog_migration_is_idempotent(tmp_path):
    store=Store(tmp_path);entries=validate_entries([row()])
    from scitrace_langchain.venue_database import entry_hash
    legacy=store.save('venue_catalog',{'title':'legacy','entries':entries,'sha256':entry_hash(entries),
        'provenance':'user_supplied_not_independently_verified'})
    d=VenueQuality(store).database
    assert d.stats()['counts']['venue_ratings']==682 and store.get(legacy['id'])==legacy
    assert accepts(d.compare({'venue':'Fixture Journal','publication_type':'journal-article'})['signals'],'jcr_q1')
    again=VenueQuality(store).database
    assert again.stats()['counts']['venue_ratings']==682
    assert store.audit()['ok']


def test_whole_import_rolls_back_identity_conflicts_and_deduplicates(tmp_path):
    q=VenueQuality(Store(tmp_path));d=q.database
    first=q.import_catalog('fixture',[row(issns=['1234-567X'])])
    assert q.import_catalog('fixture',[row(issns=['1234-567X'])])['duplicate']
    before=d.stats()['counts'];events=q.store.audit()['events']
    with pytest.raises(ValueError,match='ISSN'):
        q.import_catalog('bad batch',[row(venue='Should Roll Back'),row(issns=['9876-543X'])])
    assert d.stats()['counts']==before and q.store.audit()['events']==events
    assert not d.browse(query='Should Roll Back')['total']
    assert d.catalog(first['id'])['entry_count']==1


def test_ambiguous_alias_and_disagreeing_identifiers_do_not_assign_rank(tmp_path):
    q=VenueQuality(Store(tmp_path));d=q.database
    q.import_catalog('ambiguous',[row(venue='Journal One',aliases=['SAME'],issns=['1234-567X']),
        row(venue='Journal Two',aliases=['SAME'],issns=['9876-543X'])])
    p={'venue':'SAME','publication_type':'journal-article'}
    check=d.compare(p)
    assert check['status']=='ambiguous' and len(check['candidates'])==2 and not check['signals']
    check=d.compare({**p,'venue':'Journal One','issns':['9876-543X']})
    assert check['status']=='identifier_name_conflict' and not check['signals']
    check=d.compare({**p,'venue':'Journal One','issns':['1111-1111']})
    assert check['status']=='identifier_name_conflict' and not check['signals']


def test_json_defaults_csv_and_more_than_legacy_thousand_rows(tmp_path):
    defaults={k:v for k,v in row().items() if k!='venue'}
    title,entries=read_catalog('bulk.json',json.dumps({'title':'bulk','defaults':defaults,
        'entries':[{'venue':f'Fixture Journal {i}'} for i in range(1005)]}))
    q=VenueQuality(Store(tmp_path));saved=q.import_catalog(title,entries)
    assert saved['entry_count']==1005
    assert q.database.browse(query='Fixture Journal',limit=5,offset=1000)['total']==1005
    csv='\ufeffvenue,rank,issns,aliases\r\nCSV Journal,Q2,1234-567X|9876-543X,CSVJ|CSV Journal Alternate\r\n'
    _,values=read_catalog('test.csv',csv,defaults=defaults)
    assert values[0]['rank']=='Q2' and len(values[0]['issns'])==2
    assert values[0]['release_year']==2026
    with pytest.raises(ValueError):read_catalog('test.csv','Journal title,Q\nUnknown,Q1',defaults=defaults)
    with pytest.raises(ValueError,match='第 1 条'):read_catalog('bad.json',json.dumps({'title':'bad','entries':[row(rank='Q1;Q2')]}))


def test_search_checks_include_excluded_papers_and_old_search_can_be_recompared(tmp_path):
    store=Store(tmp_path);q=VenueQuality(store);d=q.database
    def response(request):
        return httpx.Response(200,json={'message':{'items':[
            {'DOI':'10.1234/matched','title':['Deep learning fall detection'],'container-title':['Pattern Recognition'],'type':'journal-article','is-referenced-by-count':50},
            {'DOI':'10.1234/other','title':['Deep learning fall detection'],'container-title':['Unlisted Journal'],'type':'journal-article','is-referenced-by-count':20}]}})
    search=PaperCatalog(store,transport=httpx.MockTransport(response)).search('跌倒检测 深度学习',quality_filter='ccf_ab')
    assert len(search['papers'])==1 and len(search['excluded'])==1
    cid=search['papers'][0]['quality_check_id'];check=d.check(cid)
    assert store.get(search['id'])==search and check['signals'][0]['rank']=='B'
    assert d.stats()['counts']['venue_checks']==2
    source=q.import_catalog('new opinion',[row(venue='Pattern Recognition',scheme='CCF',rank='A',category='人工智能',year=2026)])
    repeat=d.recompare_search(search)
    assert len(repeat['checks'])==1 and not accepts(repeat['checks'][0]['signals'],'ccf_ab')
    assert d.stats()['counts']['venue_papers']==2
    assert d.check(cid)==check and store.get(search['id'])==search
    d.set_active(source['id'],False)
    assert store.audit()['ok']


def test_database_backup_restores_ratings_papers_checks_and_catalog_state(tmp_path):
    store=Store(tmp_path/'original');q=VenueQuality(store);d=q.database
    source=q.import_catalog('fixture',[row()]);p={'venue':'Fixture Journal','publication_type':'journal-article'}
    cid=d.save_checks([(p,d.compare(p))])[0];before=d.check(cid)
    d.set_active(source['id'],False)
    target=tmp_path/'restored'/'scitrace.sqlite3';store.backup(target)
    restored=VenueQuality(Store(target.parent)).database
    assert restored.check(cid)==before
    assert next(c for c in restored.summaries() if c['id']==source['id'])['active'] is False
    assert restored.integrity()['ok'] and Store(target.parent).audit()['ok']


def test_api_database_flow_and_provenance_cannot_be_claimed_by_upload(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        stats=c.get('/api/venues/stats').json();assert stats['counts']['venues']==677
        found=c.get('/api/venues',params={'query':'ICLR','kind':'conference'}).json()
        assert found['total']==1
        assert c.get('/api/venues/'+found['items'][0]['id']).status_code==200
        assert c.get('/api/venues',params={'limit':101}).status_code==422
        defaults={k:v for k,v in row().items() if k!='venue'}
        r=c.post('/api/venues/import-file',json={'filename':'fixture.csv','text':'venue,rank\nAPI Fixture,Q2\n','defaults':defaults})
        assert r.status_code==200 and r.json()['provenance']=='user_supplied_not_independently_verified'
        s=r.json()['id']
        match=c.post('/api/venues/compare',json={'venue':'API Fixture'}).json()
        assert match['signals'][0]['rank']=='Q2'
        assert c.get('/api/venues/checks/'+match['id']).json()==match
        assert c.post('/api/papers/catalogs/'+s+'/state',json={'active':False}).status_code==200
        assert c.post('/api/venues/compare',json={'venue':'API Fixture'}).json()['status']=='unmatched'
        assert c.post('/api/venues/compare',json={'venue':'','issns':[]}).status_code==400
        assert c.post('/api/papers/catalogs',json={'title':'spoof','entries':[row(provenance='official')]}).status_code==400
        assert c.post('/api/venues/import-file',json={'filename':'bad.json','text':'not json'}).status_code==400
        assert c.post('/api/papers/catalogs',json={'title':'bad','entries':[row(official_url=['bad'])]}).status_code==400


def test_query_uses_identifier_and_alias_indexes(tmp_path):
    d=VenueQuality(Store(tmp_path)).database
    with d.store.connect() as db:
        alias=' '.join(str(tuple(r)) for r in db.execute("EXPLAIN QUERY PLAN SELECT venue_id FROM venue_names WHERE name_key='iclr'"))
        identifier=' '.join(str(tuple(r)) for r in db.execute("EXPLAIN QUERY PLAN SELECT venue_id FROM venue_identifiers WHERE scheme='ISSN' AND value='0162-8828'"))
    assert 'ix_venue_alias' in alias and 'ix_venue_identifier' in identifier


def test_added_homepage_is_sourced_and_retired_metadata_does_not_linger(tmp_path):
    q=VenueQuality(Store(tmp_path));d=q.database
    source=q.import_catalog('enrichment',[row(venue='Pattern Recognition',official_url='https://example.org/fixture-journal')])
    result=d.browse(query='Pattern Recognition')['items']
    v=next(v for v in result if v['name']=='Pattern Recognition')
    assert v['official_url']=='https://example.org/fixture-journal'
    assert any(r['official_url']=='https://example.org/fixture-journal' and r['provenance']=='user_supplied_not_independently_verified' for r in v['ratings'])
    d.set_active(source['id'],False)
    assert not d.detail(v['id'])['official_url']


def test_integrity_also_detects_tampered_sql_rating_index(tmp_path):
    d=VenueQuality(Store(tmp_path)).database
    with d.store.connect() as db:db.execute("UPDATE venue_ratings SET rank='C' WHERE rank='A'")
    with pytest.raises(ValueError,match='索引与原始记录'):d.integrity()

"""Synthetic adapter fixtures only, never actual SCIE or JCR assertions."""
import base64
import io
import zipfile
from xml.sax.saxutils import escape

import httpx
import pytest
from fastapi.testclient import TestClient

from scitrace_langchain.api import create_app
from scitrace_langchain.journal_sources import inspect,prepare,preview,commit
from scitrace_langchain.store import Store
from scitrace_langchain.papers import PaperCatalog
from scitrace_langchain.venue_quality import VenueQuality,accepts


DEFAULTS={'year':2025,'release_year':2026,'edition':'SOFTWARE TEST FIXTURE ONLY',
    'source_url':'https://example.org/test-fixture','checked_at':'2026-01-01'}
SCIE=b'Journal title,ISSN,eISSN,Web of Science Index,Publisher\nSoftware Fixture Alpha,1234-567X,,SCIE,Fixture Press\nSoftware Fixture Beta,9876-543X,,ESCI,Fixture Press\n'
JCR=b'Journal name,ISSN,Category,JIF Quartile,Year\nSoftware Fixture Alpha,1234-567X,Fixture Category One,Q1,2025\nSoftware Fixture Alpha,1234-567X,Fixture Category Two,Q3,2025\n'


def options(data,profile='jcr'):
    return {'profile':profile,'mapping':inspect('fixture.csv',data)['mapping'],'defaults':DEFAULTS,'title':'SOFTWARE FIXTURE '+profile}


def xlsx_fixture(rows,formula=False):
    # Minimal, in-memory OOXML parser fixture; not a user spreadsheet deliverable.
    out=io.BytesIO()
    xml=[]
    for r,row in enumerate(rows,1):
        cells=''.join(f'<c r="{chr(65+c)}{r}" t="inlineStr"><is><t>{escape(str(v))}</t></is>'+('<f>1+1</f>' if formula and r==2 and c==0 else '')+'</c>' for c,v in enumerate(row))
        xml.append(f'<row r="{r}">{cells}</row>')
    with zipfile.ZipFile(out,'w') as z:
        z.writestr('xl/workbook.xml','<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Journals" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr('xl/_rels/workbook.xml.rels','<Relationships><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr('xl/worksheets/sheet1.xml','<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'+''.join(xml)+'</sheetData></worksheet>')
    return out.getvalue()


def test_mjl_explicit_index_filters_esci_and_no_index_requires_confirmation(tmp_path):
    opts=options(SCIE,'mjl_scie');result=prepare('fixture.csv',SCIE,**opts)
    assert result['can_import'] and result['valid_rows']==result['excluded_count']==1
    assert result['entries'][0]['scheme']=='SCIE' and result['entries'][0]['rank']=='indexed'
    unmarked=b'Journal title,ISSN\nUnmarked Software Fixture,1234-567X\n'
    opts=options(unmarked,'mjl_scie')
    with pytest.raises(ValueError,match='确认'):prepare('fixture.csv',unmarked,**opts)
    assert prepare('fixture.csv',unmarked,**opts,scie_only=True)['can_import']


def test_mjl_multi_category_rows_preserve_each_category_and_source_row():
    categories=['Software Category '+str(i)+' '+('x'*30) for i in range(6)]
    data=('Journal title,ISSN,Web of Science Categories\nMulti Category Software Fixture,1234-567X,'+' | '.join(categories)+'\n').encode()
    result=prepare('fixture.csv',data,**options(data,'mjl_scie'),scie_only=True)
    assert result['can_import'] and result['valid_rows']==1 and result['rating_count']==6
    assert {e['category'] for e in result['entries']}==set(categories)
    assert len({e['source_locator'] for e in result['entries']})==1
    assert all(e['source_locator'].endswith('row 2') for e in result['entries'])


def native_jcr_fixture(*,year=2025,quartile='Q2',eissn='N/A',extra_row=''):
    return (f'"Journal Data Filtered By:  Selected Editions: SCIE Selected JCR Year: {year} Selected Category Schema: WOS Selected Open Access: N Selected JIF Range: 0;1 Indicator: Default"\n\n'
        f'Journal name,JCR Abbreviation,Publisher,ISSN,eISSN,Category,Edition,Total Citations,{year} JIF,JIF Quartile,{year} JCI,% of Citable OA\n'
        f'"Native Software Fixture","NSF","Fixture Press","1021-3589","{eissn}","Software Category","SCIE","1,234","<0.1","{quartile}","0.3","10"%,\n'
        +extra_row+'\nCopyright (c) 2026 Clarivate \nBy exporting the selected data; you agree to the data usage policy set forth in the Terms of Use \n').encode()


def test_native_jcr_auto_header_year_metrics_and_known_trailers():
    data=native_jcr_fixture();info=inspect('native.csv',data)
    assert info['header_row']==3 and info['row_count']==1
    assert info['source_year']==2025 and info['format']=='clarivate_jcr_csv'
    result=prepare('native.csv',data,profile='jcr',mapping=info['mapping'],defaults={k:v for k,v in DEFAULTS.items() if k!='year'})
    assert result['can_import'] and result['valid_rows']==1
    entry=result['entries'][0]
    assert entry['year']==2025 and entry['source_locator'].endswith('row 4')
    assert entry['source_record']['2025 JIF']=='<0.1'
    assert entry['source_record']['Total Citations']=='1,234'
    assert result['receipt']['normalization']['footer_records']==2
    with pytest.raises(ValueError,match='年份'):
        prepare('native.csv',data,profile='jcr',mapping=info['mapping'],defaults={**DEFAULTS,'year':2026})


def test_native_jcr_quarantines_checksum_invalid_identifier_without_guessing():
    data=native_jcr_fixture(eissn='2254-8854');info=inspect('native.csv',data)
    result=prepare('native.csv',data,profile='jcr',mapping=info['mapping'],defaults=DEFAULTS)
    assert result['can_import'] and result['warning_count']==1
    entry=result['entries'][0]
    assert entry['issns']==['1021-3589']
    assert entry['source_record']['eISSN']=='2254-8854'
    assert entry['identifier_warnings'][0]['value']=='2254-8854'


def test_native_jcr_unknown_trailer_and_nonempty_extra_cells_are_not_dropped():
    data=native_jcr_fixture(extra_row='Unexpected footer,not a journal\n')
    with pytest.raises(ValueError,match='列数'):inspect('native.csv',data)
    data=native_jcr_fixture().replace(b'"10"%,\n',b'"10"%,NOT_EMPTY\n')
    with pytest.raises(ValueError,match='超出表头'):inspect('native.csv',data)


def test_native_jcr_batch_is_atomic_idempotent_and_keeps_sources(tmp_path):
    from scitrace_langchain.journal_sources import prepare_batch,commit_batch
    files=[('a.csv',native_jcr_fixture()),('b.csv',native_jcr_fixture().replace(b'Software Category',b'Other Software Category'))]
    p=prepare_batch(files,defaults=DEFAULTS,title='Batch software fixture')
    assert p['can_import'] and p['rating_count']==2 and len(p['receipt']['files'])==2
    store=Store(tmp_path)
    saved=commit_batch(store,files,defaults=DEFAULTS,title=p['title'],preview_sha256=p['preview_sha256'])
    assert saved['entry_count']==2 and store.audit()['ok']
    assert commit_batch(store,list(reversed(files)),defaults=DEFAULTS,title=p['title'],preview_sha256=p['preview_sha256'])['duplicate']
    bad=[files[0],('bad.csv',native_jcr_fixture(quartile='N/A'))]
    p=prepare_batch(bad,defaults=DEFAULTS,title='Bad batch')
    before=store.overview()
    assert not p['can_import']
    with pytest.raises(ValueError):commit_batch(store,bad,defaults=DEFAULTS,title=p['title'],preview_sha256=p['preview_sha256'])
    assert store.overview()==before


def test_native_jcr_batch_rejects_cross_file_quartile_conflicts_and_mixed_years():
    from scitrace_langchain.journal_sources import prepare_batch
    p=prepare_batch([('a.csv',native_jcr_fixture()),('b.csv',native_jcr_fixture(quartile='Q1'))],defaults=DEFAULTS)
    assert not p['can_import'] and p['conflict_count']==1
    with pytest.raises(ValueError,match='年份'):
        prepare_batch([('a.csv',native_jcr_fixture()),('b.csv',native_jcr_fixture(year=2024))],defaults=DEFAULTS)


def test_native_jcr_batch_api_preserves_metrics_and_is_included_in_backup(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        files=[{'filename':'native.csv','content_base64':base64.b64encode(native_jcr_fixture(eissn='2254-8854')).decode()}]
        request={'files':files,'title':'Native batch fixture','defaults':DEFAULTS}
        baseline=c.get('/api/venues/stats').json()['counts']['venue_ratings']
        p=c.post('/api/journal-sources/batch-preview',json=request)
        assert p.status_code==200,p.text
        assert p.json()['warning_count']==1 and p.json()['can_import']
        assert c.get('/api/venues/stats').json()['counts']['venue_ratings']==baseline
        assert c.post('/api/journal-sources/batch-import',json=request).status_code==400
        result=c.post('/api/journal-sources/batch-import',json={**request,'preview_sha256':p.json()['preview_sha256']})
        assert result.status_code==200,result.text
        found=c.get('/api/venues',params={'query':'Native Software Fixture','scheme':'JCR'}).json()['items'][0]
        rating=found['ratings'][0]
        assert rating['source_record']['2025 JIF']=='<0.1'
        assert rating['identifier_warnings'][0]['value']=='2254-8854'
        assert '2254-8854' not in {v['value'] for v in found['identifiers']}
        store=c.app.state.service.store
        target=tmp_path/'restore'/'scitrace.sqlite3';store.backup(target)
        restored=VenueQuality(Store(target.parent)).database
        assert restored.detail(found['id'])['ratings'][0]['source_record']==rating['source_record']


def test_native_import_retains_disjoint_same_name_identity_and_issn_disambiguates(tmp_path):
    from scitrace_langchain.journal_sources import prepare_batch,commit_batch
    q=VenueQuality(Store(tmp_path))
    old={'scheme':'SCIE','rank':'indexed','publication_type':'journal','venue':'Native Software Fixture',
        'issns':['3061-8649'],'category':'Test',**DEFAULTS}
    q.import_catalog('Existing software fixture',[old])
    # The generic importer still refuses an unreviewed same-name merge.
    with pytest.raises(ValueError,match='不相交'):q.import_catalog('Unreviewed mismatch',[{**old,'issns':['1021-3589']}])
    files=[('native.csv',native_jcr_fixture())]
    p=prepare_batch(files,defaults=DEFAULTS)
    imported=commit_batch(q.store,files,defaults=DEFAULTS,preview_sha256=p['preview_sha256'])
    assert len(imported['metadata']['identity_warnings'])==1
    assert q.database.browse(query='Native Software Fixture')['total']==2
    assert q.database.compare({'venue':'Native Software Fixture','publication_type':'journal-article'})['status']=='ambiguous'
    selected=q.database.compare({'venue':'Native Software Fixture','publication_type':'journal-article','issns':['1021-3589']})
    assert selected['status']=='matched' and {r['scheme'] for r in selected['signals']}=={'JCR'}
    wrong=q.database.compare({'venue':'Pattern Recognition','publication_type':'journal-article','issns':['1021-3589']})
    assert wrong['status']=='identifier_name_conflict'
    assert q.database.integrity()['ok'] and q.store.audit()['ok']


def test_source_record_payload_cannot_spoof_unbounded_or_nontext_metrics(tmp_path):
    from scitrace_langchain.venue_quality import validate_entries
    entry={'scheme':'JCR','venue':'Software Fixture','rank':'Q1','publication_type':'journal','category':'Test',**DEFAULTS}
    with pytest.raises(ValueError,match='原始来源'):validate_entries([{**entry,'source_record':{'JIF':{'not':'text'}}}])
    with pytest.raises(ValueError,match='ISSN'):validate_entries([{**entry,'identifier_warnings':[{'field':'eISSN'}]}])


def test_jcr_category_quartiles_are_preserved_and_do_not_imply_scie(tmp_path):
    store=Store(tmp_path);opts=options(JCR);p=preview('fixture.csv',JCR,**opts)
    assert p['can_import'] and p['valid_rows']==2 and 'entries' not in p
    catalog=commit(store,'fixture.csv',JCR,preview_sha256=p['preview_sha256'],**opts)
    q=VenueQuality(store);check=q.database.compare({'venue':'Software Fixture Alpha','publication_type':'journal-article'})
    assert {s['rank'] for s in check['signals']}=={'Q1','Q3'}
    assert {s['scheme'] for s in check['signals']}=={'JCR'}
    assert not accepts(check['signals'],'jcr_q1') and not accepts(check['signals'],'scie')
    one=q.database.compare({'venue':'Software Fixture Alpha','publication_type':'journal-article'},category='Fixture Category One')
    assert accepts(one['signals'],'jcr_q1')
    receipt=q.database.catalog(catalog['id'])['metadata']['source_import']
    assert receipt['file_sha256'] and receipt['mapping']['rank']=='JIF Quartile'
    assert commit(store,'fixture.csv',JCR,preview_sha256=p['preview_sha256'],**opts)['duplicate']
    assert store.audit()['ok'] and q.database.integrity()['ok']


def test_preview_changes_bad_rows_and_best_quartile_fail_closed(tmp_path):
    store=Store(tmp_path);opts=options(JCR);p=preview('fixture.csv',JCR,**opts)
    with pytest.raises(ValueError,match='变化'):
        commit(store,'fixture.csv',JCR,preview_sha256=p['preview_sha256'],**{**opts,'title':'Changed'})
    bad=JCR.replace(b'Q3',b'N/A');p=preview('fixture.csv',bad,**opts)
    assert p['error_count']==1 and not p['can_import']
    before=store.overview()
    with pytest.raises(ValueError,match='无效行'):commit(store,'fixture.csv',bad,preview_sha256=p['preview_sha256'],**opts)
    assert store.overview()==before
    with pytest.raises(ValueError,match='JCR 需要'):prepare('fixture.csv',JCR,**{**opts,'mapping':{'venue':'Journal name','issn':'ISSN'}})
    multi=JCR.replace(b'Fixture Category One',b'Fixture One;Fixture Two')
    assert preview('fixture.csv',multi,**opts)['error_count']==1


def test_xlsx_header_sheet_issn_leading_zero_and_formula_rejection():
    rows=[['Export title'],['Journal title','ISSN','JIF Quartile','Category'],['XLSX Software Fixture','0001-2345','Q2','Software Test Category']]
    data=xlsx_fixture(rows);info=inspect('fixture.xlsx',data,header_row=2)
    assert info['sheets']==['Journals'] and info['row_count']==1 and info['sample'][0]['values']['ISSN']=='0001-2345'
    opts={'profile':'jcr','mapping':info['mapping'],'defaults':DEFAULTS,'header_row':2,'sheet':'Journals'}
    assert prepare('fixture.xlsx',data,**opts)['entries'][0]['issns']==['0001-2345']
    formula=xlsx_fixture(rows[1:],formula=True)
    assert not prepare('formula.xlsx',formula,**{**opts,'header_row':1})['can_import']
    with pytest.raises(ValueError,match='工作表'):inspect('fixture.xlsx',data,sheet='absent',header_row=2)


@pytest.mark.parametrize('data',[b'Journal title,Journal title\nA,B\n',b'Journal title,,Index\nA,B,SCIE\n',b'Journal title,ISSN\nA,1234-567X,extra\n'])
def test_malformed_tables_are_not_silently_truncated(data):
    with pytest.raises(ValueError):inspect('fixture.csv',data)


def test_journal_import_api_to_matching_and_paper_filter(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        assert c.get('/api/journal-sources').json()['live_api_connected'] is False
        payload={'filename':'fixture.csv','content_base64':base64.b64encode(SCIE).decode()}
        info=c.post('/api/journal-sources/inspect',json=payload).json()
        request={**payload,'profile':'mjl_scie','mapping':info['mapping'],'defaults':DEFAULTS,'title':'Software API fixture'}
        before=c.get('/api/venues/stats').json()['counts']['venue_ratings']
        p=c.post('/api/journal-sources/preview',json=request)
        assert p.status_code==200 and p.json()['can_import']
        assert c.get('/api/venues/stats').json()['counts']['venue_ratings']==before
        assert c.post('/api/journal-sources/import',json=request).status_code==400
        saved=c.post('/api/journal-sources/import',json={**request,'preview_sha256':p.json()['preview_sha256']})
        assert saved.status_code==200,saved.text
        check=c.post('/api/venues/compare',json={'venue':'Software Fixture Alpha','issns':['1234-567X']}).json()
        assert accepts(check['signals'],'scie')
        coverage=c.get('/api/venues/stats').json()
        assert 'SCIE' not in coverage['pending_schemes'] and 'JCR' in coverage['pending_schemes']
        assert c.post('/api/journal-sources/inspect',json={**payload,'content_base64':'invalid!!'}).status_code==400


def test_imported_scie_and_jcr_drive_crossref_candidate_filtering(tmp_path):
    store=Store(tmp_path)
    for data,profile in ((SCIE,'mjl_scie'),(JCR,'jcr')):
        opts=options(data,profile);p=preview('fixture.csv',data,**opts)
        commit(store,'fixture.csv',data,preview_sha256=p['preview_sha256'],**opts)
    def response(request):
        return httpx.Response(200,json={'message':{'items':[
            {'DOI':'10.1234/software-fixture','title':['Deep learning fall detection software fixture'],
             'container-title':['Software Fixture Alpha'],'ISSN':['1234-567X'],'type':'journal-article'}]}})
    catalog=PaperCatalog(store,transport=httpx.MockTransport(response))
    assert len(catalog.search('fall detection',quality_filter='scie')['papers'])==1
    assert len(catalog.search('fall detection',quality_filter='jcr_q1',quality_category='Fixture Category One')['papers'])==1
    assert catalog.search('fall detection',quality_filter='jcr_q1')['papers']==[]


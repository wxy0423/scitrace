"""Research isolation, source locators, matrix provenance and revision lifecycle."""
import base64
import copy
import io
import json
import time

from docx import Document
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import NameObject,DictionaryObject,DecodedStreamObject
import pytest

from scitrace_langchain.api import create_app
from scitrace_langchain.documents import build_snapshot
from scitrace_langchain.fulltext import extract,import_fulltext,original_bytes
from scitrace_langchain.matrix import fields_checked,validate_matrix,revise_matrix,matrix_csv
from scitrace_langchain.projects import Projects
from scitrace_langchain.service import Service
from scitrace_langchain.store import Store


def pdf_bytes():
    # In-memory parser fixture, deliberately not a publication or user artifact.
    w=PdfWriter()
    for text in ['Fall detection fixture. Method threshold.','Held-out participants. No clinical results.']:
        p=w.add_blank_page(width=500,height=700)
        font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica')})
        p[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):font})})
        stream=DecodedStreamObject();stream.set_data(('BT /F1 12 Tf 50 650 Td ('+text+') Tj ET').encode())
        p[NameObject('/Contents')]=w._add_object(stream)
    w.add_blank_page(width=500,height=700)
    out=io.BytesIO();w.write(out);return out.getvalue()


def docx_bytes():
    d=Document();d.add_paragraph('Fall detection software fixture.');d.add_paragraph('Data: simulated falls.')
    t=d.add_table(rows=2,cols=2);t.cell(0,0).text='Metric';t.cell(0,1).text='Value'
    t.cell(1,0).text='Recall';t.cell(1,1).text='80%'
    d.add_paragraph('No clinical validation is reported in this software fixture.')
    out=io.BytesIO();d.save(out);return out.getvalue()


def seeded(store):
    snap=store.ingest([{'source':'fall.md','text':'Method uses thresholds. Data contains simulated falls.'}])['snapshot_id']
    evidence=store.snapshot(snap)[1]
    fields=[{'id':'method','label':'方法','question':'What method?'},{'id':'missing','label':'缺失信息','question':'What clinical validation?'}]
    matrix={'summary':'Only supplied text is used.','rows':[{'source':'fall.md','cells':[
        {'field_id':'method','status':'extracted','value':'Method uses thresholds.','citations':[{'chunk_id':evidence[0]['id'],'quote':'Method uses thresholds.'}]},
        {'field_id':'missing','status':'not_found','value':'','citations':[]}]}]}
    return snap,evidence,fields,matrix


def test_project_merge_explicit_membership_and_colliding_versions(tmp_path):
    store=Store(tmp_path);p=Projects(store);a=p.create('跌倒检测','fall detection');b=p.create('其他主题','MCP')
    first=store.ingest([{'source':'paper.md','text':'Original method for fall detection.'}])['snapshot_id']
    second=store.ingest([{'source':'paper.md','text':'Revised method for fall detection.'}])['snapshot_id']
    p.attach(a['id'],first,'snapshot');p.attach(a['id'],second,'snapshot')
    assert p.attach(a['id'],first,'snapshot')['target_id']==first
    merged=p.merge(a['id'],[first,second]);docs=store.snapshot(merged['snapshot_id'])[0]['documents']
    assert len(docs)==2 and len({d['source'] for d in docs})==2
    assert not p.references(b['id'])
    with pytest.raises(ValueError,match='不属于'):p.merge(b['id'],[first])
    with pytest.raises(ValueError,match='不属于'):Service(store).ask(first,'Method?',project_id=b['id'])


def test_pdf_locations_include_physical_pages_and_empty_status():
    result=extract('fall.pdf',pdf_bytes())
    assert [u['number'] for u in result['units']]==[1,2,3]
    assert result['units'][2]['status']=='no_extractable_text'
    lines=result['text'].splitlines()
    for l in result['locations']:
        assert lines[l['start_line']-1]=='# PDF page '+str(l['number'])
    assert any('OCR' in w for w in result['warnings'])


def test_docx_paragraph_and_table_order_and_locations():
    result=extract('fall.docx',docx_bytes())
    assert [u['kind'] for u in result['units']]==['paragraph','paragraph','table_row','table_row','paragraph']
    assert result['units'][3]['text']=='Recall | 80%'
    lines=result['text'].splitlines()
    for l in result['locations']:assert lines[l['start_line']-1].startswith('# DOCX')
    assert '页码' in result['warnings'][0]


@pytest.mark.parametrize('name,data',[('../bad.pdf',b'x'),('file.exe',b'bad'),('fake.pdf',b'not a PDF'),('fake.docx',b'not a ZIP')])
def test_invalid_fulltext_inputs_are_clear_failures(name,data):
    with pytest.raises(ValueError):extract(name,data)


def test_encrypted_and_image_only_pdf_are_not_treated_as_full_read():
    w=PdfWriter();w.add_blank_page(width=100,height=100);b=io.BytesIO();w.write(b)
    with pytest.raises(ValueError,match='没有可提取'):extract('blank.pdf',b.getvalue())
    w.encrypt('secret');b=io.BytesIO();w.write(b)
    with pytest.raises(ValueError,match='加密'):extract('locked.pdf',b.getvalue())


def test_fulltext_original_hash_backup_and_snapshot_locators(tmp_path):
    store=Store(tmp_path/'source');p=Projects(store).create('跌倒检测','fall detection');data=docx_bytes()
    r=import_fulltext(store,'study.docx',data,project_id=p['id'])
    manifest,chunks=store.snapshot(r['snapshot_id'])
    assert manifest['documents'][0]['origin']['fulltext_id']==r['fulltext_id']
    assert all(c['locations'] and c['origin']['filename']=='study.docx' for c in chunks)
    assert original_bytes(store,r['fulltext_id'])[1]==data
    Service(store).update_snapshot(r['snapshot_id'],[{'source':'new.md','text':'Added independent reference.'}],[])
    restored=Store(tmp_path/'restored');restored.db.unlink();store.backup(restored.db)
    assert original_bytes(restored,r['fulltext_id'])[1]==data and restored.audit()['ok']
    with store.connect() as db:db.execute('UPDATE assets SET content=?',(b'changed',))
    with pytest.raises(ValueError,match='哈希'):original_bytes(store,r['fulltext_id'])


def test_matrix_wrong_source_invented_number_and_unknown_cells_blocked(tmp_path):
    store=Store(tmp_path);snap,evidence,fields,value=seeded(store)
    assert validate_matrix(value,fields,['fall.md'],evidence)['ok']
    v=copy.deepcopy(value);v['rows'][0]['cells'][0]['value']='Accuracy is 99%.'
    assert not validate_matrix(v,fields,['fall.md'],evidence)['ok']
    v=copy.deepcopy(value);v['rows'][0]['cells'][1]['value']='No clinical study exists.'
    assert not validate_matrix(v,fields,['fall.md'],evidence)['ok']
    v=copy.deepcopy(value);v['rows'][0]['cells'][0]['citations'][0]['chunk_id']='invented'
    assert not validate_matrix(v,fields,['fall.md'],evidence)['ok']
    v=copy.deepcopy(value);v['rows'].append(copy.deepcopy(v['rows'][0]));v['rows'][1]['source']='other.md'
    assert 'cross_document_cell' in {e['code'] for e in validate_matrix(v,fields,['fall.md','other.md'],evidence)['errors']}


def test_human_revision_creates_new_version_with_evidence_and_reason(tmp_path):
    store=Store(tmp_path);snap,evidence,fields,value=seeded(store)
    record=store.save('answer',{'status':'success','task_type':'evidence_matrix','matrix':value,
        'matrix_fields':fields,'matrix_sources':['fall.md'],'evidence':evidence,'snapshot_id':snap})
    edit={'source':'fall.md',**value['rows'][0]['cells'][0]};edit['value']='thresholds'
    changed=revise_matrix(store,record['id'],[edit],'Use a shorter source-supported label')
    assert changed['parent_record_id']==record['id'] and changed['review_origin'].startswith('human_')
    assert store.get(record['id'])['matrix']==value and changed['matrix']!=value
    assert 'thresholds' in matrix_csv(changed)
    edit['value']='Accurate on 100% of falls'
    with pytest.raises(ValueError):revise_matrix(store,record['id'],[edit],'Unsupported result')


@pytest.mark.parametrize('fields',[[],[{'id':'x','label':'','question':'q'}],[{'id':'a','label':'A','question':'Q'}]*2])
def test_matrix_field_config_rejects_invalid(fields):
    with pytest.raises(ValueError):fields_checked(fields)


def test_project_fulltext_matrix_api_jobs_replay_and_revision(tmp_path):
    store=Store(tmp_path);snap,evidence,fields,matrix=seeded(store)
    class CompletedWorker:
        def run(self,*args,**kwargs):
            assert kwargs['task_type']=='evidence_matrix' and kwargs['matrix_fields']==fields
            return {'matrix':matrix,'matrix_fields':fields,'matrix_sources':['fall.md'],'approved':True,
                'proposed_answer':{'abstain':True,'claims':[]},'evidence':evidence,
                'team':{'is_simulated':True,'usage':{'model_calls':0,'total_tokens':0},'roles':[
                    {'role':r,'called':True} for r in ['research_leader','literature_ideation_agent','experiment_agent','writer_agent','auditor_agent']]}}
    with TestClient(create_app(tmp_path,team=CompletedWorker())) as c:
        p=c.post('/api/projects',json={'title':'跌倒检测','topic':'fall detection'}).json()
        c.post('/api/projects/'+p['id']+'/attach',json={'target_id':snap,'target_kind':'snapshot'}).raise_for_status()
        body={'question':'Extract the evidence matrix','mode':'team','task_type':'evidence_matrix','project_id':p['id'],'snapshot_id':snap,'matrix_fields':fields}
        job=c.post('/api/ask',json=body).json()
        for _ in range(300):
            state=c.get('/api/jobs/'+job['job_id']).json()
            if state['status'] in ('completed','failed'):break
            time.sleep(.01)
        assert state['status']=='completed',state
        record=c.get('/api/records/'+state['result_id']).json()
        assert record['report_gate']['ok'] and record['project_id']==p['id']
        assert c.post('/api/replay/'+record['id'],json={}).json()['matches_saved_gate']
        assert c.get('/api/matrix/'+record['id']+'/csv').status_code==200
        rev=c.post('/api/matrix/'+record['id']+'/revise',json={'edits':[{'source':'fall.md',**matrix['rows'][0]['cells'][0]}],'comment':'Checked against source'}).json()
        assert rev['parent_record_id']==record['id']
        other=c.post('/api/projects',json={'title':'其他','topic':'other'}).json()
        assert c.post('/api/ask',json={**body,'project_id':other['id']}).status_code==400
        original=docx_bytes()
        full=c.post('/api/fulltext',json={'filename':'fall.docx','content_base64':base64.b64encode(original).decode(),'project_id':p['id'],'as_reference':False}).json()
        assert full.get('snapshot_id'),full
        download=c.get('/api/fulltext/'+full['fulltext_id']+'/original')
        assert download.content==original
        article=c.post('/api/fulltext/'+full['fulltext_id']+'/manuscript',json={}).json()
        assert article['project_id']==p['id'] and article['fulltext_id']==full['fulltext_id']
        project=c.get('/api/projects/'+p['id']).json()
        assert any(m['target_id']==article['id'] for m in project['members'])
        assert full['snapshot_id'] not in {r['snapshot_id'] for r in project['references']}
        source=c.get('/api/snapshots/'+full['snapshot_id']+'/document',params={'source':full['source']}).json()
        assert source['origin']['fulltext_id']==full['fulltext_id'] and source['locations']

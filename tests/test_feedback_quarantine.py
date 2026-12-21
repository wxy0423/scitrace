import copy
import pytest

from scitrace_langchain.document_flow import DocumentFlow,EVIDENCE,WRITER
from scitrace_langchain.feedback import FeedbackFlow,validate_feedback
from scitrace_langchain.gate import check_answer,numbers
from scitrace_langchain.retrieval import RetrievalConfig
from scitrace_langchain.store import Store


def make(tmp_path):
    store=Store(tmp_path)
    snap=store.ingest([{'source':'paper.md','text':'# Study\nYear: 2026\nReading scope: metadata_only\nNo abstract or full text was retrieved.'}])['snapshot_id']
    flow=FeedbackFlow(DocumentFlow({'store_root':str(tmp_path),'snapshot_id':snap,'question':'总结文章内容',
        'config':RetrievalConfig().to_dict()},{}))
    ident=next(iter(flow.candidates))
    initial={'selected_ids':list(flow.candidates),'gaps':[]}
    flow.validate('docs_evidence',initial,{})
    results={'docs_evidence':initial}
    request={'question':'Confirm the year in this provided paper.','query':'Year', 'sources':[],'kind':'support'}
    review={'approved':False,'findings':['Need a year citation.'],'evidence_requests':[request]}
    flow.register_request('docs_review',review)
    r=flow.requests['feedback_docs_review']
    value={'request_id':r['id'],'status':'supported','answer':'The year is 9999.',
        'selected_ids':[ident],'citations':[{'chunk_id':ident,'quote':'Year: 2026'}],'unresolved':[]}
    return store,snap,flow,results,review,value


def test_numbers_adjacent_to_chinese_are_checked_and_legacy_gate_remains_replayable():
    assert numbers('10篇中6篇；12周；2026年；0.001显著')=={'10','6','12','2026','0.001'}
    assert not numbers('YOLOv8 q1 paper_123')
    assert numbers('The year is 9999.')=={'9999'}
    raw={'abstain':False,'claims':[{'text':'干预99周。','citations':[{'chunk_id':'a','quote':'本研究实施12周干预。'}]}]}
    evidence=[{'id':'a','text':'本研究实施12周干预。'}]
    assert not check_answer(raw,evidence)['ok']
    assert check_answer(raw,evidence,protocol='citation-v1')['ok']


def test_unsupported_supplement_is_quarantined_and_raw_native_handoff_stays_immutable(tmp_path):
    store,snap,f,results,review,bad=make(tmp_path)
    raw=copy.deepcopy(bad)
    check=f.validate('docs_audit_evidence',bad,results)
    assert check['feedback_verified'] is False and check['feedback_quarantined'] is True
    assert bad==raw and not f.extra_ids
    report=f.report();assessment=report['response_checks'][bad['request_id']]
    assert assessment['status']=='unverified' and assessment['errors'][0]['code']=='unsupported_number'
    results['docs_audit_evidence']=bad
    view=f.context_for(WRITER,'docs_revise',results)
    assert '9999' not in str(view)
    assert view['directed_feedback']['responses'][0]['verification']=='unverified'
    assert view['directed_feedback']['responses'][0]['unresolved']
    team={'handoffs':[{'stage':'docs_review','result':review},{'stage':'docs_audit_evidence','result':raw}]}
    gate=validate_feedback(report,f.evidence(results),store.snapshot(snap)[1],team)
    assert gate['ok'] and not gate['content_verified']
    forged=copy.deepcopy(report);forged['response_checks'][bad['request_id']]['status']='verified'
    assert not validate_feedback(forged,f.evidence(results),store.snapshot(snap)[1],team)['ok']


def test_bad_supplement_does_not_allow_bad_final_answer_or_more_feedback(tmp_path):
    _,_,f,results,review,bad=make(tmp_path)
    f.validate('docs_audit_evidence',bad,results)
    results.update(docs_review=review,docs_audit_evidence=bad)
    ident=bad['selected_ids'][0]
    wrong={'abstain':False,'claims':[{'text':'论文发表于9999年。','citations':[{'chunk_id':ident,'quote':'Year: 2026'}]}]}
    f.validate('docs_revise',wrong,results);results['docs_revise']=wrong
    with pytest.raises(ValueError):f.validate('docs_rereview',{'approved':True,'findings':[]},results)
    with pytest.raises(ValueError):f.validate('docs_revise',{**wrong,'evidence_requests':[{'question':'again'}]},results)


def test_foreign_ids_and_bad_response_shape_still_stop(tmp_path):
    _,_,f,results,_,bad=make(tmp_path)
    bad['selected_ids']=['foreign']
    with pytest.raises(ValueError):f.validate('docs_audit_evidence',bad,results)
    assert not f.report()['responses']
    with pytest.raises(ValueError):f.validate('docs_audit_evidence',{'answer':'Not a response envelope'},results)


@pytest.mark.parametrize('invalid_citations',[None,{},'',False,0])
def test_not_found_still_requires_a_real_empty_citation_list(tmp_path,invalid_citations):
    _,_,f,results,_,bad=make(tmp_path)
    bad.update(status='not_found',selected_ids=[],citations=invalid_citations,
        unresolved=['The supplied candidates do not answer the request.'])
    with pytest.raises(ValueError):f.validate('docs_audit_evidence',bad,results)
    assert not f.report()['responses']


def test_overview_catalog_has_exact_year_and_scope_quote_templates(tmp_path):
    _,_,f,_,_,_=make(tmp_path)
    catalog=f.payloads[EVIDENCE]['source_catalog']
    refs=catalog[0]['metadata_citations']
    assert refs['year']['quote']=='Year: 2026'
    assert refs['reading_scope']['quote']=='Reading scope: metadata_only'
    assert 'machine_inventory' in f.payloads[WRITER]
    assert f.payloads[WRITER]['machine_inventory']['reading_scope_counts']['metadata_only']==1

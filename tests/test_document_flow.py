from types import SimpleNamespace

import pytest

from scitrace_langchain.document_flow import DocumentFlow
from scitrace_langchain.gate import extract_answer
from scitrace_langchain.retrieval import RetrievalConfig
from scitrace_langchain.store import Store


def flow(tmp_path):
    store=Store(tmp_path)
    snapshot=store.ingest([{'source':'manual.md','text':'# Logs\nChanging logging configuration requires restarting the service.'}])['snapshot_id']
    state={}
    return DocumentFlow({'store_root':str(tmp_path),'snapshot_id':snapshot,'question':'changing logging configuration',
                         'config':RetrievalConfig().to_dict()},state)


def test_parallel_retrieval_packet_has_independent_inputs_and_foreign_ids_fail(tmp_path):
    f=flow(tmp_path)
    assert 'measured_retrieval' in f.payloads['experiment_agent']
    assert 'selected_ids' not in f.payloads['experiment_agent']
    assert len(f.diagnostics)==3
    with pytest.raises(ValueError,match='foreign'):
        f.validate('docs_evidence',{'selected_ids':['foreign_id'],'gaps':[]},{})


def test_real_analyst_seven_observations_are_accepted_but_nine_are_rejected(tmp_path):
    f=flow(tmp_path)
    value={'observations':['Measured observation']*7,'limitations':['No gold labels']}
    f.validate('docs_benchmark',value,{})
    value['observations']*=2
    with pytest.raises(ValueError,match='observations'):
        f.validate('docs_benchmark',value,{})


def test_analyst_tool_schema_matches_list_contract(tmp_path):
    f=flow(tmp_path)
    schema=f.context_for('experiment_agent','docs_benchmark',{})['result_schema']
    assert set(schema['required'])=={'observations','limitations'}
    assert schema['properties']['limitations']['minItems']==1
    for field in ('observations','limitations'):
        assert schema['properties'][field]['type']=='array'
        assert schema['properties'][field]['maxItems']==8
        assert schema['properties'][field]['items']=={'type':'string','minLength':1,'maxLength':2000}
    valid={'observations':['Measured rank overlap']*8,'limitations':['No relevance labels']}
    f.validate('docs_benchmark',valid,{})
    for invalid in (
        {'observations':[{'claim':'not a string'}],'limitations':['No relevance labels']},
        {'observations':['x']*9,'limitations':['No relevance labels']},
        {'observations':[],'limitations':[]},
        {'observations':['x'*2001],'limitations':['No relevance labels']},
    ):
        with pytest.raises(ValueError):f.validate('docs_benchmark',invalid,{})


def test_auditor_cannot_approve_failed_writer_gate(tmp_path):
    f=flow(tmp_path)
    ids=list(f.candidates)
    results={'docs_evidence':{'selected_ids':ids,'gaps':[]}}
    wrong={'abstain':False,'claims':[{'text':'The service supports 999999 nodes.',
                                    'citations':[{'chunk_id':ids[0],'quote':'An invented passage.'}]}]}
    validation=f.validate('docs_answer',wrong,results)
    assert not validation['application_gate']['ok']
    results['docs_answer']=wrong
    with pytest.raises(ValueError,match='override'):
        f.validate('docs_review',{'approved':True,'findings':[]},results)
    f.validate('docs_review',{'approved':False,'findings':['Invented quote']},results)


def test_final_decision_uses_current_revision_and_never_overrides_auditor(tmp_path):
    f=flow(tmp_path)
    ids=list(f.candidates)
    evidence=list(f.candidates.values())
    answer=extract_answer('logging',evidence)
    results={'docs_evidence':{'selected_ids':ids,'gaps':[]},'docs_answer':answer,
             'docs_review':{'approved':False,'findings':['Missing condition']},
             'docs_revise':answer,'docs_rereview':{'approved':False,'findings':['Still missing condition']}}
    team=SimpleNamespace(ledger=SimpleNamespace(results=results))
    result=f.finish(team,{'approved':True,'reason':'Leader cannot override'})
    assert result['revision_count']==1 and not result['approved']
    assert result['review']==results['docs_rereview']


def test_qa_accepts_the_public_top_k_upper_bound(tmp_path):
    store=Store(tmp_path)
    snapshot=store.ingest([{'source':'a.md','text':'# Logging\nLogging changes require restarting the service.'}])['snapshot_id']
    f=DocumentFlow({'store_root':str(tmp_path),'snapshot_id':snapshot,'question':'logging',
                    'config':RetrievalConfig(top_k=20).to_dict()}, {})
    assert f.candidates and len(f.candidates)<=20


def test_evidence_current_contract_exposes_exact_ids_and_validated_bounds(tmp_path):
    f=flow(tmp_path)
    context=f.context_for('literature_ideation_agent','docs_evidence',{})
    schema=context['result_schema']
    assert set(schema['required'])=={'selected_ids','gaps'}
    assert schema['properties']['selected_ids']['maxItems']==f.config.top_k
    assert schema['properties']['selected_ids']['items']['enum']==list(f.candidates)
    assert schema['properties']['gaps']['maxItems']==5
    assert '5' in context['contract']
    good={'selected_ids':list(f.candidates),'gaps':[]}
    f.validate('docs_evidence',good,{})
    assert f.state['evidence']==list(f.candidates.values())


@pytest.mark.parametrize('value,code,field',[
    ({'selected_ids':[]},'document_list_contract','gaps'),
    ({'selected_ids':[],'gaps':['gap']*6},'document_list_contract','gaps'),
    ({'selected_ids':['foreign'],'gaps':[]},'document_foreign_or_duplicate_ids','selected_ids'),
])
def test_evidence_rejection_has_safe_field_diagnostics(tmp_path,value,code,field):
    f=flow(tmp_path)
    with pytest.raises(ValueError) as caught:f.validate('docs_evidence',value,{})
    assert caught.value.code==code and caught.value.field==field
    assert not f.state.get('evidence') and 'proposed_answer' not in f.state


def test_summary_candidates_cover_documents_and_metadata_instead_of_only_query_hits(tmp_path):
    store=Store(tmp_path)
    docs=[{'source':f'paper_{i}.md','text':f'# Paper {i}\nDOI: 10.1234/item{i}\nAuthors: Alice\nReading scope: metadata_only\n\n## Evidence limitation\nOnly bibliographic information is available.'} for i in range(10)]
    docs[3]['text']+="\n\n## Publisher-deposited abstract\n这些文章内容包含一段可引用摘要，研究对象和条件均见此段。"
    snap=store.ingest(docs)['snapshot_id']
    f=DocumentFlow({'store_root':str(tmp_path),'snapshot_id':snap,'question':'总结这些文章内容',
        'config':RetrievalConfig(top_k=5).to_dict()}, {})
    assert {c['source'] for c in f.candidates.values()}=={d['source'] for d in docs}
    assert f.max_selected<=16 and f.max_claims==8
    assert f.encoder['document_scope']['covered_documents']==10
    catalog=f.payloads['literature_ideation_agent']['source_catalog']
    assert len(catalog)==10 and any(c['title']=='Paper 3' for c in catalog)
    assert any('DOI:' in c['text'] for c in f.candidates.values())
    assert any(c['heading']=='Publisher-deposited abstract' for c in f.candidates.values())
    with pytest.raises(ValueError) as caught:
        f.validate('docs_evidence',{'selected_ids':list(f.candidates)[:1],'gaps':[]},{})
    assert caught.value.code=='document_overview_coverage'
    f.validate('docs_evidence',{'selected_ids':list(f.candidates),'gaps':[]},{})


def test_summary_pool_is_bounded_and_reports_uncovered_sources(tmp_path):
    store=Store(tmp_path)
    snap=store.ingest([{'source':f'{i:02}.md','text':f'# Item {i}\nA bounded document.'} for i in range(25)])['snapshot_id']
    f=DocumentFlow({'store_root':str(tmp_path),'snapshot_id':snap,'question':'总结一下这些文档的内容',
        'config':RetrievalConfig().to_dict()}, {})
    scope=f.encoder['document_scope']
    assert len(f.candidates)<=16 and sum(len(c['text']) for c in f.candidates.values())<=32000
    assert scope['total_documents']==25 and scope['covered_documents']==16 and len(scope['uncovered_sources'])==9


def test_writer_quote_binding_is_visible_to_auditor_and_keeps_original_handoff(tmp_path):
    import copy
    store=Store(tmp_path)
    snap=store.ingest([{'source':'paper.md','text':'# Study\n干预组实施12周干预，对照组接受常规宣教。'}])['snapshot_id']
    f=DocumentFlow({'store_root':str(tmp_path),'snapshot_id':snap,'question':'干预组 对照组',
        'config':RetrievalConfig().to_dict()}, {})
    ident=next(iter(f.candidates))
    raw={'abstain':False,'claims':[{'text':'干预组实施12周干预。','citations':[{'chunk_id':ident,'quote':'干预组实施12周干预,对照组接受常规宣教'}]}]}
    original=copy.deepcopy(raw)
    results={'docs_evidence':{'selected_ids':[ident],'gaps':[]},'docs_answer':raw}
    checked=f.validate('docs_answer',raw,results)
    assert checked['application_gate']['ok'] and checked['quote_bindings']
    assert raw==original and results['docs_answer']==original
    view=f.context_for('auditor_agent','docs_review',results)
    assert '，' in view['upstream_results']['docs_answer']['claims'][0]['citations'][0]['quote']
    assert view['quote_bindings']['docs_answer']==checked['quote_bindings']
    f.validate('docs_review',{'approved':True,'findings':[]},results)
    results['docs_review']={'approved':False,'findings':['The claim is too broad.']}
    assert not f.finish(SimpleNamespace(ledger=SimpleNamespace(results=results)),{'approved':True})['approved']


def test_contradictory_audit_approval_becomes_recorded_rejection(tmp_path):
    f=flow(tmp_path)
    ids=list(f.candidates)
    answer=extract_answer('logging',list(f.candidates.values()))
    results={'docs_evidence':{'selected_ids':ids,'gaps':[]},'docs_answer':answer}
    value={'approved':True,'findings':['Scope note, not a blocking defect.']}
    f.validate('docs_review',value,results)
    assert value['approved'] is False and value['downgraded'] is True
    assert value['findings']==['Scope note, not a blocking defect.']


def test_audit_decision_keeps_strict_shape_for_bad_replies():
    from scitrace_langchain.document_flow import audit_decision
    with pytest.raises(ValueError):
        audit_decision({'approved':'yes','findings':[]})
    with pytest.raises(ValueError):
        audit_decision({'approved':False,'findings':'a single string'})
    with pytest.raises(ValueError):
        audit_decision({'approved':True,'findings':['x']*9})
    value={'approved':False,'findings':['real defect']}
    assert audit_decision(value)==(False,['real defect']) and 'downgraded' not in value

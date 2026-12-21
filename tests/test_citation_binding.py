import copy

import pytest

from scitrace_langchain.citations import bind_answer_quotes
from scitrace_langchain.gate import check_answer


SOURCE='干预组实施12周生活化干预，对照组接受常规宣教。各项指标改善幅度显著优于对照组，组间差异（P＜0.001）。'
EVIDENCE=[{'id':'c1','text':SOURCE}]


def answer(quote,text='原文报告各项指标改善幅度存在差异（P＜0.001）。'):
    return {'abstain':False,'claims':[{'text':text,'citations':[{'chunk_id':'c1','quote':quote}]}]}


def test_unique_punctuation_variant_binds_to_exact_source_without_changing_claim():
    raw=answer('各项指标改善幅度显著优于对照组,组间差异（P＜0.001）')
    before=copy.deepcopy(raw)
    bound,receipts=bind_answer_quotes(raw,EVIDENCE)
    assert raw==before and bound['claims'][0]['text']==raw['claims'][0]['text']
    assert not check_answer(raw,EVIDENCE)['ok'] and check_answer(bound,EVIDENCE)['ok']
    assert len(receipts)==1
    r=receipts[0]
    assert SOURCE[r['start']:r['end']]==r['source_quote']==bound['claims'][0]['citations'][0]['quote']
    assert r['requested_quote']==raw['claims'][0]['citations'][0]['quote']


@pytest.mark.parametrize('quote',[
    '各项指标改善幅度显著优于对照组,组间差异（P＜0.01）',
    '各项指标改善幅度显著优于对照组,组间差异（P＞0.001）',
    '各项指标改善幅度不显著优于对照组,组间差异（P＜0.001）',
    '各项指标改善幅度显著优于对照组,组间差异（P<0.001）',
    '干预组实施12周生活化干预...组间差异（P＜0.001）',
])
def test_binding_never_repairs_numbers_operators_words_or_noncontiguous_quotes(quote):
    raw=answer(quote)
    bound,receipts=bind_answer_quotes(raw,EVIDENCE)
    assert bound==raw and not receipts and not check_answer(bound,EVIDENCE)['ok']


def test_ambiguous_or_foreign_source_is_never_rebound():
    raw=answer('各项指标改善幅度显著优于对照组,组间差异（P＜0.001）')
    assert bind_answer_quotes(raw,[{'id':'c1','text':SOURCE+SOURCE}])==(raw,[])
    assert bind_answer_quotes(raw,[{'id':'another','text':SOURCE}])==(raw,[])


def test_numeric_commas_are_not_folded_and_exact_quotes_need_no_receipt():
    raw=answer('Cost was 1,000 dollars.','Cost was 1,000 dollars.')
    assert bind_answer_quotes(raw,[{'id':'c1','text':'Cost was 1，000 dollars.'}])==(raw,[])
    exact=answer(SOURCE)
    assert bind_answer_quotes(exact,EVIDENCE)==(exact,[])


def test_binding_does_not_supply_a_number_from_elsewhere_in_the_chunk():
    raw=answer('干预组实施12周生活化干预,对照组接受常规宣教')
    bound,receipts=bind_answer_quotes(raw,EVIDENCE)
    assert receipts
    gate=check_answer(bound,EVIDENCE)
    assert not gate['ok'] and any(e['code']=='unsupported_number' for e in gate['errors'])

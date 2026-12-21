"""Public fall-detection metadata acceptance. No API key or model calls.

Requires --network to send the chosen topic and DOI to Crossref. The article
is only stored locally; LangGraph Team acceptance is a separate explicit command.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import scitrace_langchain
from scitrace_langchain.manuscripts import create_manuscript, local_checks
from scitrace_langchain.papers import PaperCatalog, bibliography
from scitrace_langchain.store import Store, now


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--network',action='store_true',required=True)
    parser.add_argument('--topic',default='fall detection real-world evaluation')
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    store=Store(args.output/'workspace')
    catalog=PaperCatalog(store)
    result=catalog.search(args.topic,year_from=2010,year_to=2026,limit=8)
    if not result['papers']:raise SystemExit('Crossref returned no matching papers; no fixture fallback')
    checked=catalog.lookup('10.3390/s17010198')
    if not checked['found'] or 'SisFall' not in checked['paper']['title']:
        raise SystemExit('Known public fall-detection DOI did not match its expected title')
    collection=catalog.collection(result['id'],[p['id'] for p in result['papers'][:3]])
    folder=Path(scitrace_langchain.__file__).parent/'demo/academic'
    text=(folder/'fall_detection_example.md').read_text(encoding='utf-8')
    article=create_manuscript(store,'跌倒检测软件测试稿（非真实实验）',text,is_test_fixture=True)
    hints=local_checks(article)
    assert {i['category'] for i in hints}=={'language','consistency'}
    assert hashlib.sha256(text.encode()).hexdigest()==article['sha256']
    artifacts={'paper_search':result,'doi_check':checked,'paper_collection':collection,
               'manuscript':article,'local_checks':{'issues':hints,'model_calls':0}}
    for name,value in artifacts.items():
        (args.output/(name+'.json')).write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
    bib=bibliography(collection['papers'])
    (args.output/'references.bib').write_text(bib,encoding='utf-8')
    summary={'product_version':scitrace_langchain.__version__,'recorded_at':now(),
        'topic':args.topic,'metadata_provider':'Crossref','actual_public_http_requests':2,
        'paper_count':len(result['papers']),'collection_count':len(collection['papers']),
        'reading_scope_counts':{s:sum(p['reading_scope']==s for p in result['papers']) for s in ('abstract','metadata_only')},
        'known_doi':checked['doi'],'known_doi_title':checked['paper']['title'],
        'search_response_sha256':result['request']['response_sha256'],
        'model_calls':0,'mock_metadata_fallback':False,'manuscript_preserved':True,
        'local_hint_categories':sorted({i['category'] for i in hints}),
        'audit_ok':store.audit()['ok'],
        'limitations':['Metadata existence is not authority, peer-review or correctness verification.',
                      'No full text was downloaded; scope is publisher metadata and available abstracts.',
                      'Local hints are deterministic rules; semantic review needs a separately configured real model.']}
    (args.output/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False,indent=2))


if __name__=='__main__':main()

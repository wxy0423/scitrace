"""One DOI, real public metadata/PDF, isolated workspace; no model requests."""
import argparse
import json
from pathlib import Path

from scitrace_langchain.fulltext import original_bytes
from scitrace_langchain.open_access import OpenAccess
from scitrace_langchain.papers import PaperCatalog, normalize_doi
from scitrace_langchain.projects import Projects
from scitrace_langchain.store import Store


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--doi',required=True)
    p.add_argument('--output',type=Path,required=True)
    args=p.parse_args()
    if args.output.exists():p.error('Use a new output directory to preserve prior receipts.')
    doi=normalize_doi(args.doi)
    store=Store(args.output/'workspace')
    projects=Projects(store)
    project=projects.create('开放全文获取验收','Public DOI fulltext acceptance')
    lookup=PaperCatalog(store).lookup(doi)
    if not lookup['found']:raise ValueError('Crossref 未返回该 DOI，停止全文验收')
    paper=lookup['paper']
    search=store.save('paper_search',{'papers':[paper],'topic':doi,'provider':'Crossref',
        'lookup_record_id':lookup['id'],'scope':'Explicit single-DOI software acceptance, not a broad literature search.'})
    projects.attach(project['id'],search['id'],'paper_search')
    result=OpenAccess(store).acquire(search['id'],paper['id'],project['id'])
    if result['status']=='imported':
        full,data=original_bytes(store,result['fulltext_id'])
        result.update(physical_pages=len(full['units']),extracted_characters=len(full['text']),
            original_bytes=len(data),audit_ok=store.audit()['ok'])
    (args.output/'summary.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:result.get(k) for k in ('status','message','provider','doi','request_count','physical_pages',
        'extracted_characters','original_bytes','audit_ok','model_calls','attempts','error_code')},ensure_ascii=False))
    return 0 if result['status']=='imported' else 1


if __name__=='__main__':raise SystemExit(main())

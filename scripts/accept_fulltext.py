"""Import a real PDF into a fall-detection project without a model call."""
from pathlib import Path
import argparse
import json

from scitrace_langchain.fulltext import import_fulltext, original_bytes
from scitrace_langchain.projects import Projects
from scitrace_langchain.store import Store

PUBLIC_URL='https://mdpi-res.com/d_attachment/sensors/sensors-18-02060/article_deploy/sensors-18-02060.pdf'


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    source=parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--file',type=Path,help='A local PDF/DOCX you are allowed to process')
    source.add_argument('--public-fall-example',action='store_true',help='Download the fixed public publisher example (DOI 10.3390/s18072060)')
    parser.add_argument('--output',type=Path,required=True,help='New acceptance directory; existing summary is not overwritten')
    args=parser.parse_args()
    if (args.output/'summary.json').exists():parser.error('Use a new output directory to preserve prior results')
    if args.file:
        data=args.file.read_bytes();filename=args.file.name;source_url=None
    else:
        import httpx
        chunks=[];size=0
        with httpx.stream('GET',PUBLIC_URL,timeout=30,follow_redirects=False) as response:
            response.raise_for_status()
            for chunk in response.iter_bytes():
                size+=len(chunk)
                if size>8_000_000:raise ValueError('Publisher file exceeds 8 MB')
                chunks.append(chunk)
        data=b''.join(chunks);filename='sensors-18-02060.pdf';source_url=PUBLIC_URL
    store=Store(args.output/'workspace')
    project=Projects(store).create('跌倒检测全文验收','fall detection')
    result=import_fulltext(store,filename,data,project_id=project['id'])
    record,saved=original_bytes(store,result['fulltext_id'])
    manifest,chunks=store.snapshot(result['snapshot_id'])
    assert saved==data and all(c.get('locations') for c in chunks)
    assert manifest['documents'][0]['origin']['original_sha256']==record['original_sha256']
    summary={'source_url':source_url,'project_id':project['id'],'fulltext_id':record['id'],
        'snapshot_id':result['snapshot_id'],'original_sha256':record['original_sha256'],
        'physical_pages':sum(u['kind']=='page' for u in record['units']),
        'pages_with_text':sum(u['kind']=='page' and u['status']=='text_extracted' for u in record['units']),
        'extracted_characters':len(record['text']),'warnings':record['warnings'],
        'reading_scope':record['reading_scope'],'model_calls':0,'audit_ok':store.audit()['ok']}
    (args.output/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False,indent=2))


if __name__=='__main__':main()

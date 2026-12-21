"""Bounded coverage for explicit whole-document summaries, not topical search."""
from __future__ import annotations

import re


def is_overview(question):
    chinese=r'(?:请|帮我|请帮我)?(?:总结|概述|概括)(?:一下|下)?(?:这些|全部|所有)?(?:文章|论文|文档|资料)(?:的)?(?:主要)?(?:内容|要点)?[。？?！!\s]*'
    english=r'(?:please\s+)?(?:summarize|summarise|summarize the contents of)\s+(?:(?:these|all|the)\s+)?(?:articles|papers|documents|docs)\s*[.!?]*'
    def direct(value):return bool(re.fullmatch(chinese,value) or re.fullmatch(english,value,re.I))
    question=question.strip()
    if direct(question):return True
    # Extra output instructions after an explicit global request do not turn
    # it into topical retrieval. Specific-document queries still do not match.
    parts=re.split(r'[，,；;。.!]',question,maxsplit=1)
    return len(parts)==2 and direct(parts[0].strip()) and bool(re.match(
        r'(?:按|请|并|保留|覆盖|涵盖|分组|引用|不要|没|注意|用|以|group\b|include\b|cite\b|keep\b|do not\b|please\b)',
        parts[1].strip(),re.I))


def overview_context(store,snapshot_id,question):
    if not is_overview(question):return None
    manifest,chunks=store.snapshot(snapshot_id)
    grouped={d['source']:[] for d in manifest['documents']}
    for chunk in chunks:grouped[chunk['source']].append(chunk)
    pool=[];seen=set();used=0
    def body_size(chunk):
        return len('\n'.join(line for line in chunk['text'].splitlines() if line.strip() and
            not re.match(r'^\s*(?:#{1,6}\s|!\[|[-*_]{3,}\s*$)',line)).strip())
    def add(chunk):
        nonlocal used
        if chunk['id'] in seen or len(pool)>=16 or used+len(chunk['text'])>32000:return
        pool.append(chunk);seen.add(chunk['id']);used+=len(chunk['text'])
    # Keep imported paper metadata. For ordinary manuals, do not spend a
    # document's coverage slot on a title or an empty "Concepts" heading.
    for source,candidates in grouped.items():
        if not candidates:continue
        d=next(d for d in manifest['documents'] if d['source']==source)
        if source.startswith('papers/') or re.search(r'^Reading scope:',d['text'],re.M):primary=candidates[0]
        else:primary=next((c for c in candidates if body_size(c)>=80),max(candidates,key=body_size))
        add(primary)
    # Include the actual abstract/body before boilerplate reading limitations.
    represented={c['source'] for c in pool}
    for candidates in grouped.values():
        if candidates and candidates[0]['source'] in represented:
            for chunk in candidates[1:]:
                if 'abstract' in chunk['heading'].lower():add(chunk)
    for index in range(1,max((len(v) for v in grouped.values()),default=1)):
        for candidates in grouped.values():
            if len(candidates)>index and candidates[0]['source'] in represented and body_size(candidates[index])>=80:
                add(candidates[index])
    catalog=[]
    for d in manifest['documents']:
        if d['source'] not in represented:continue
        title=next((line.lstrip('#').strip() for line in d['text'].splitlines() if line.strip()),d['source'])
        reading=re.search(r'^Reading scope:\s*(\S+)',d['text'],re.M)
        templates={}
        for field,label in (('year','Year'),('reading_scope','Reading scope')):
            match=re.search(r'^'+label+r':[^\n]+',d['text'],re.M)
            if match:
                chunk=next((c for c in pool if c['source']==d['source'] and match[0] in c['text']),None)
                if chunk:templates[field]={'chunk_id':chunk['id'],'quote':match[0]}
        catalog.append({'source':d['source'],'title':title,'reading_scope':reading.group(1) if reading else 'local_document',
            'metadata_citations':templates,'candidate_ids':[c['id'] for c in pool if c['source']==d['source']],
            'total_chunks':len(grouped[d['source']]),'candidate_chunks':sum(c['source']==d['source'] for c in pool),
            'has_more_text':len(grouped[d['source']])>sum(c['source']==d['source'] for c in pool)})
    scope={'mode':'document_overview','policy':'document-coverage-v1','total_documents':len(grouped),
        'covered_documents':len(represented),'candidate_chunks':len(pool),'max_selected':len(pool),
        'reading_scope_counts':{kind:sum(c['reading_scope']==kind for c in catalog) for kind in ('metadata_only','abstract','local_document','extracted_text_only')},
        'uncovered_sources':[s for s in grouped if s not in represented],
        'scope':'Candidate coverage only; does not mean all document text was read or claims verified. Metadata-only papers have no method/results to summarize.'}
    return pool,catalog,scope

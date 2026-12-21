"""Immutable manuscripts, anchored review findings and explicit revision application."""
from __future__ import annotations

import hashlib
import re

from .gate import check_answer, numbers

CATEGORIES = {"language", "consistency", "citation", "factual", "generalization"}
STATUSES = {"internal", "supported", "contradicted", "insufficient"}


def create_manuscript(store, title, text, **provenance):
    if not isinstance(title,str) or not 1 <= len(title.strip()) <= 200:
        raise ValueError("文章标题需要 1–200 字符")
    if not isinstance(text,str) or not 1 <= len(text.strip()) <= 30000 or '\x00' in text:
        raise ValueError("首版文章需要 1–30000 字符；请将长文分节审校")
    text=text.replace('\r\n','\n').replace('\r','\n')
    paragraphs=[]
    for match in re.finditer(r'\S[\s\S]*?(?=\n\s*\n|\Z)',text):
        for start in range(match.start(),match.end(),2000):
            end=min(start+2000,match.end())
            paragraphs.append({'id':f'p{len(paragraphs)+1:04d}','start':start,'end':end,
                'start_line':text[:start].count('\n')+1,'end_line':text[:end].count('\n')+1,'text':text[start:end]})
    return store.save('manuscript',{'title':title.strip(),'text':text,'sha256':hashlib.sha256(text.encode()).hexdigest(),
        'paragraphs':paragraphs,**provenance})


def get_manuscript(store, ident):
    if not isinstance(ident,str) or not ident.startswith('manuscript_'):
        raise ValueError('需要有效的文章 ID')
    value=store.get(ident)
    if hashlib.sha256(value['text'].encode()).hexdigest()!=value['sha256']:
        raise ValueError('文章原稿哈希不匹配')
    return value


def local_checks(article):
    """High-precision rule hints, not a substitute for semantic review."""
    hints=[]
    for p in article['paragraphs']:
        for m in re.finditer(r'\b([A-Za-z]{3,})\s+\1\b',p['text'],re.I):
            hints.append({'paragraph_id':p['id'],'quote':m.group(),'category':'language',
                'reason':'相邻英文词重复；请确认是否有意强调。','replacement':m.group(1)})
    text=article['text']
    tp=re.findall(r'\bTP\s*=\s*(\d+)\b',text,re.I)
    fn=re.findall(r'\bFN\s*=\s*(\d+)\b',text,re.I)
    recall=list(re.finditer(r'\bRecall\s*=\s*(\d+(?:\.\d+)?)\s*%',text,re.I))
    if len(tp)==len(fn)==len(recall)==1 and int(tp[0])+int(fn[0])>0:
        expected=100*int(tp[0])/(int(tp[0])+int(fn[0]))
        if abs(float(recall[0].group(1))-expected)>.1:
            p=next(p for p in article['paragraphs'] if p['start']<=recall[0].start()<p['end'])
            hints.append({'paragraph_id':p['id'],'quote':recall[0].group(),'category':'consistency',
                'reason':f'若 TP 与 FN 属于同一评估集，TP/(TP+FN) 为 {expected:.2f}%，与文中 Recall 不一致；先确认统计口径。',
                'replacement':''})
    return hints[:8]


def issue_span(issue, article):
    if not isinstance(issue,dict):raise ValueError('审校项必须是对象')
    paragraph=next((p for p in article['paragraphs'] if p['id']==issue.get('paragraph_id')),None)
    quote=issue.get('quote')
    if paragraph is None or not isinstance(quote,str) or not 1<=len(quote)<=500 or paragraph['text'].count(quote)!=1:
        raise ValueError('审校原文必须在指定段落内唯一精确匹配')
    start=paragraph['start']+paragraph['text'].index(quote)
    return start,start+len(quote)


def validate_review(value, article, evidence):
    errors=[]
    if not isinstance(value,dict) or not isinstance(value.get('summary'),str) or not 1<=len(value['summary'])<=2000:
        return {'ok':False,'errors':[{'code':'invalid_review_summary'}]}
    issues=value.get('issues')
    if not isinstance(issues,list) or len(issues)>8:
        return {'ok':False,'errors':[{'code':'invalid_review_issues'}]}
    used=set()
    # A copy of the manuscript cannot independently corroborate its claims.
    external=[c for c in evidence if c['version']!=article['sha256']]
    for i,issue in enumerate(issues):
        try:issue_span(issue,article)
        except ValueError:
            errors.append({'code':'invalid_article_anchor','issue':i});continue
        ident=issue.get('id');category=issue.get('category');status=issue.get('evidence_status')
        if (not isinstance(ident,str) or not re.fullmatch(r'i[1-8]',ident) or ident in used or
            not isinstance(category,str) or category not in CATEGORIES or
            not isinstance(status,str) or status not in STATUSES or
            issue.get('severity') not in ('suggestion','warning','major') or
            not isinstance(issue.get('reason'),str) or not 1<=len(issue['reason'])<=1600 or
            not isinstance(issue.get('replacement'),str) or len(issue['replacement'])>2000):
            errors.append({'code':'invalid_review_issue','issue':i});continue
        used.add(ident)
        citations=issue.get('citations')
        if not isinstance(citations,list) or len(citations)>3:
            errors.append({'code':'invalid_review_citations','issue':i});continue
        if status in {'supported','contradicted'} and not citations:
            errors.append({'code':'missing_external_support','issue':i})
        if category in {'citation','factual','generalization'} and status=='internal':
            errors.append({'code':'self_corroboration','issue':i})
        if citations and not check_answer({'abstain':False,'claims':[{'text':'Reference passage','citations':citations}]},external)['ok']:
            errors.append({'code':'invalid_review_citation','issue':i})
        # An unresolved empirical conflict must not silently choose new results.
        if category=='consistency' and status in {'internal','insufficient'} and issue['replacement']:
            errors.append({'code':'unverified_result_rewrite','issue':i})
        quotes=[c['quote'] for c in citations if isinstance(c,dict) and isinstance(c.get('quote'),str)]
        if numbers(issue['replacement'])-numbers(issue['quote']+' '+' '.join(quotes)):
            errors.append({'code':'invented_revision_number','issue':i})
    return {'ok':not errors,'errors':errors,
        'scope':'Exact manuscript anchors, external quotation boundaries and revision-number checks; semantic judgments require review.'}


def apply_revision(store, record_id, issue_ids):
    record=store.get(record_id)
    if record.get('task_type')!='article_review' or record.get('status')!='success':
        raise ValueError('仅可采纳已发布文章审校报告中的建议')
    article=get_manuscript(store,record['manuscript_id'])
    review=record['article_review']
    if not validate_review(review,article,record['evidence'])['ok']:
        raise ValueError('审校报告未通过重放检查')
    if not isinstance(issue_ids,list) or not 1<=len(issue_ids)<=8 or any(not isinstance(i,str) for i in issue_ids) or len(set(issue_ids))!=len(issue_ids):
        raise ValueError('请选择 1–8 项不重复的修改建议')
    lookup={i['id']:i for i in review['issues']}
    edits=[]
    for ident in issue_ids:
        if ident not in lookup or not lookup[ident]['replacement']:
            raise ValueError('待核实问题或没有替换文本的建议不能自动应用')
        start,end=issue_span(lookup[ident],article)
        edits.append((start,end,lookup[ident]['replacement']))
    edits.sort()
    if any(b[0]<a[1] for a,b in zip(edits,edits[1:])):
        raise ValueError('选中的修改位置重叠，请分别核对后选择')
    text=article['text']
    for start,end,replacement in reversed(edits):text=text[:start]+replacement+text[end:]
    revised=create_manuscript(store,article['title'],text,parent_manuscript_id=article['id'],
                             review_id=record_id,accepted_issue_ids=issue_ids,project_id=record.get('project_id') or article.get('project_id'))
    if revised.get('project_id'):
        from .projects import Projects
        Projects(store).attach(revised['project_id'],revised['id'],'manuscript')
    return revised

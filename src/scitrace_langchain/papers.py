"""Public scholarly metadata discovery; no LLM calls or arbitrary URL fetching."""
from __future__ import annotations

import hashlib
from collections import Counter
from html import unescape
from html.parser import HTMLParser
import re
from uuid import uuid4
from urllib.parse import quote

import httpx

from .store import now
from .paper_query import prepare_query, matches, scholar_url, phrase_pattern
from .venue_quality import VenueQuality, accepts, FILTERS, name_key

ENDPOINT='https://api.crossref.org/works'


class PlainText(HTMLParser):
    def __init__(self):super().__init__();self.parts=[]
    def handle_data(self,data):self.parts.append(data)


def plain(value,limit=4000):
    p=PlainText();p.feed(str(value or ''))
    return ' '.join(unescape(' '.join(p.parts)).split())[:limit]


def normalize_doi(value):
    value=str(value or '').strip()
    value=re.sub(r'^https?://(?:dx\.)?doi\.org/','',value,flags=re.I)
    if not re.fullmatch(r'10\.\d{4,9}/[^\s<>"{}]+',value,re.I) or len(value)>250:
        raise ValueError('DOI 格式无效')
    return value.lower()


def paper(raw):
    if not isinstance(raw,dict):return None
    try:doi=normalize_doi(raw.get('DOI'))
    except ValueError:return None
    def first(value):return value[0] if isinstance(value,list) and value else ''
    title=plain(first(raw.get('title')),1000)
    if not title:return None
    date=raw.get('published') or raw.get('published-print') or raw.get('issued') or {}
    dates=date.get('date-parts') if isinstance(date,dict) else None
    year=dates[0][0] if isinstance(dates,list) and dates and isinstance(dates[0],list) and dates[0] and type(dates[0][0]) is int else None
    count=raw.get('is-referenced-by-count')
    authors=raw.get('author') if isinstance(raw.get('author'),list) else []
    return {'id':'paper_'+hashlib.sha256(doi.encode()).hexdigest()[:20], 'title':title,'doi':doi,
        'authors':[plain(' '.join(str(a.get(k) or '') for k in ('given','family')),200) for a in authors[:30] if isinstance(a,dict)],
        'year':year,'venue':plain(first(raw.get('container-title')),500),
        'publication_type':plain(raw.get('type'),100),'citation_count':count if type(count) is int and count>=0 else None,
        'issns':[i.upper() for i in raw.get('ISSN',[]) if isinstance(i,str) and re.fullmatch(r'\d{4}-\d{3}[\dXx]',i)] if isinstance(raw.get('ISSN'),list) else [],
        'url':'https://doi.org/'+quote(doi,safe='/'), 'abstract':plain(raw.get('abstract'),6000),
        'metadata_source':'Crossref','metadata_status':'provider_record_received',
        'peer_review_status':'not_independently_verified','retraction_status':'not_comprehensively_checked',
        'reading_scope':'abstract' if raw.get('abstract') else 'metadata_only'}


class PaperCatalog:
    def __init__(self,store,*,transport=None):self.store,self.transport=store,transport

    def get(self,path='',params=None):
        try:
            with httpx.Client(timeout=18,follow_redirects=False,transport=self.transport) as client:
                with client.stream('GET',ENDPOINT+path,params=params,headers={'User-Agent':'SciTrace/0.12 scholarly-metadata-reader'}) as response:
                    if response.status_code==404:return None,None
                    if response.status_code!=200:raise ValueError(f'论文元数据接口返回 HTTP {response.status_code}；没有使用模拟数据替代')
                    parts=[];size=0
                    for chunk in response.iter_bytes():
                        size+=len(chunk)
                        if size>5_000_000:raise ValueError('论文元数据响应过大')
                        parts.append(chunk)
                    raw=b''.join(parts)
                    import json
                    return json.loads(raw),hashlib.sha256(raw).hexdigest()
        except (httpx.HTTPError,ValueError) as exc:
            if isinstance(exc,ValueError) and str(exc).startswith('论文'):raise
            raise ValueError('论文检索网络或数据解析失败，请稍后重试；没有自动改用模拟结果') from None

    def search(self,topic,*,year_from=None,year_to=None,venues=None,limit=10,sort='relevance',
               match_mode='all',publication_scope='all',venue_match='contains',min_citations=0,require_abstract=False,
               quality_filter='all',quality_year=None,quality_category='',_plan=None,_retrieval_phase=None):
        if not isinstance(topic,str) or not 2<=len(topic.strip())<=300:raise ValueError('检索主题需要 2–300 字符')
        if type(limit) is not int or not 1<=limit<=20 or sort not in ('relevance','citations','recent'):raise ValueError('检索数量或排序无效')
        for year in (year_from,year_to):
            if year is not None and (type(year) is not int or not 1800<=year<=2100):raise ValueError('年份应在 1800–2100 之间')
        if year_from and year_to and year_from>year_to:raise ValueError('起始年份不能晚于结束年份')
        venues=venues or []
        if not isinstance(venues,list) or len(venues)>8 or any(not isinstance(v,str) or not 1<=len(v.strip())<=150 for v in venues):raise ValueError('期刊/会议最多填写 8 项')
        if publication_scope not in {'all','published'} or venue_match not in {'contains','exact'}:raise ValueError('无效的发表类型或渠道匹配方式')
        if type(min_citations) is not int or not 0<=min_citations<=1_000_000 or type(require_abstract) is not bool:raise ValueError('引用次数或摘要筛选无效')
        if quality_filter not in FILTERS:raise ValueError('不支持的等级筛选')
        if quality_year is not None and (type(quality_year) is not int or not 1900<=quality_year<=2100):raise ValueError('目录/指标年份无效')
        if not isinstance(quality_category,str) or len(quality_category)>200:raise ValueError('等级学科类别无效')
        quality=VenueQuality(self.store);catalogs=[c for c in quality.summaries() if c['active']]
        catalog_ids=[c['id'] for c in catalogs]
        if quality_filter!='all':
            scheme={'ccf':'CCF','scie':'SCIE','jcr':'JCR','cas':'CAS'}[quality_filter.split('_')[0]]
            if not quality.database.has_scheme(scheme,year=quality_year,category=quality_category,catalog_ids=catalog_ids):
                raise ValueError('本地尚无满足体系/年份/学科条件的等级目录，请先导入可核验目录；没有发起外部检索')
        plan=_plan if _plan is not None else prepare_query(topic,match_mode)
        filters=['type:journal-article','type:proceedings-article']
        if publication_scope=='all':filters.append('type:posted-content')
        if year_from:filters.append(f'from-pub-date:{year_from}-01-01')
        if year_to:filters.append(f'until-pub-date:{year_to}-12-31')
        params={'rows':min(80,limit*4),'sort':'relevance','order':'desc'}
        if filters:params['filter']=','.join(filters)
        candidates={};ranks={};receipts=[]
        for query in plan['queries']:
            request={**params,'query.bibliographic':query}
            payload,sha=self.get(params=request)
            message=payload.get('message') if isinstance(payload,dict) else None
            if not isinstance(message,dict) or not isinstance(message.get('items'),list):raise ValueError('论文接口没有有效结果列表')
            receipts.append({'endpoint':ENDPOINT,'params':request,'response_sha256':sha,'returned_items':len(message['items'])})
            batch_seen=set()
            for rank,raw in enumerate(message['items'][:80],1):
                p=paper(raw) if isinstance(raw,dict) else None
                if not p or p['doi'] in batch_seen:continue
                batch_seen.add(p['doi'])
                if p['doi'] not in candidates or (p['abstract'] and not candidates[p['doi']]['abstract']):candidates[p['doi']]=p
                ranks[p['doi']]=ranks.get(p['doi'],0)+1/(60+rank)
        papers=[];related=[];excluded=[];comparisons=[];near=[]
        for doi in sorted(candidates,key=lambda d:-ranks[d]):
            p=candidates[doi]
            reason=None
            relevant,concept_matches=matches(p,plan)
            directions=[d for d in plan.get('related_directions',[]) if any(
                re.search(phrase_pattern(term),p.get(field,''),re.I) for term in d['terms'] for field in ('title','abstract'))]
            comparison=quality.database.compare(p,year=quality_year,category=quality_category.strip(),catalog_ids=catalog_ids)
            comparisons.append((dict(p),comparison))
            signals=comparison['signals']
            if p['publication_type'] not in {'journal-article','proceedings-article','posted-content'}:reason='非首版支持的论文类型'
            elif publication_scope=='published' and p['publication_type']=='posted-content':reason='预印本或其他 posted-content，不符合已发表类型筛选'
            elif not relevant and not directions:reason='可得标题/摘要未匹配主题条件：'+ '、'.join(x['concept'] for x in concept_matches if not x['matched'])
            elif venues and not any(v.strip().casefold()==p['venue'].casefold() if venue_match=='exact' else v.strip().casefold() in p['venue'].casefold() for v in venues):reason='不匹配用户指定的期刊/会议'
            elif (year_from and (p['year'] is None or p['year']<year_from)) or (year_to and (p['year'] is None or p['year']>year_to)):reason='年份不匹配或缺失'
            elif min_citations and (p['citation_count'] is None or p['citation_count']<min_citations):reason='引用次数未达到门槛或来源未提供次数'
            elif require_abstract and not p['abstract']:reason='来源未提供摘要'
            elif not accepts(signals,quality_filter):reason='未满足本地等级目录条件：未覆盖/名称未匹配、级别不符或目录冲突（不等于渠道未被推荐/收录）'
            if reason:
                excluded.append({'doi':p['doi'],'reason':reason})
                if (relevant or directions) and p['publication_type'] in {'journal-article','proceedings-article'} and len(near)<8:
                    near.append({k:p.get(k) for k in ('id','doi','title','venue','year','citation_count')}|
                        {'reason':reason,'selectable':False,'quality_match_status':comparison['status']})
                continue
            p['concept_matches']=concept_matches
            p['quality_signals']=signals
            p['quality_match_status']=comparison['status']
            p['selection_reasons']=['可得标题/摘要匹配：'+ '、'.join(x['concept'] for x in concept_matches if x['matched'])]+(['匹配用户指定的发表渠道'] if venues else [])
            p['screening']={'publication_type':p['publication_type'],'user_venue_match':bool(venues),
                'venue_match_mode':venue_match,'citation_count_source':'Crossref','citation_count_checked_at':now(),
                'ccf_rank':next((s['rank'] for s in signals if s['scheme']=='CCF' and s['status']=='matched_catalog'),'not_verified'),
                'authority_status':'signals_only_not_certified'}
            p['selection_reasons']+=['匹配本地目录：'+s['scheme']+' '+s['rank']+' / '+str(s['year'])+' / '+s['category'] for s in signals if s['status']=='matched_catalog']
            p['relation']='direct' if relevant else 'related'
            p['related_direction_ids']=[d['id'] for d in directions]
            if relevant:papers.append(p)
            else:
                p['selection_reasons']=['仅匹配 Agent 联想方向：'+'、'.join(d['label'] for d in directions),
                    '不满足全部原主题条件；仅供扩展阅读，不作为直接相关论文']+p['selection_reasons'][1:]
                related.append(p)
        for listing in (papers,related):
            if sort=='citations':listing.sort(key=lambda p:p['citation_count'] if p['citation_count'] is not None else -1,reverse=True)
            if sort=='recent':listing.sort(key=lambda p:p['year'] or 0,reverse=True)
        from .task_skills import load_skill
        skill=load_skill('literature-discovery')
        payload={'topic':topic.strip(),'papers':papers[:limit],'related_papers':related[:min(limit,6)],'excluded':excluded,
            'task_skill':{k:skill[k] for k in ('name','sha256')},
            'filters':{'year_from':year_from,'year_to':year_to,'venues':venues,'limit':limit,'sort':sort,
                'match_mode':match_mode,'publication_scope':publication_scope,'venue_match':venue_match,
                'min_citations':min_citations,'require_abstract':require_abstract,
                'quality_filter':quality_filter,'quality_year':quality_year,'quality_category':quality_category},
            'quality_catalogs':[{'id':c['id'],'title':c['title'],'sha256':c['sha256'],'provenance':c['provenance'],'entry_count':c['entry_count']} for c in catalogs],
            'query_plan':plan,'scholar_url':scholar_url(plan,year_from,year_to),
            'candidate_count':len(candidates),'matched_count':len(papers),'request_count':len(receipts),
            'related_matched_count':len(related),'diagnostic_candidates':near,
            'screening_summary':{'first_rejection_counts':dict(Counter(e['reason'].split('：')[0] for e in excluded)),
                'filters_preserved':True,'note':'有限候选的首个排除原因；零通过不等于领域没有论文'},
            **({'retrieval_phase':_retrieval_phase} if _retrieval_phase else {}),
            'retrieved_at':now(),'provider':'Crossref','request':receipts[0],'requests':receipts,
            'model_calls':0,'scope':'Bounded metadata search; not exhaustive or a guarantee of paper quality, peer review or non-retraction.'}
        search_id='paper_search_'+uuid4().hex
        quality.database.save_checks(comparisons,search_id=search_id,search_record=payload)
        return {**payload,'id':search_id}

    def lookup(self,doi):
        doi=normalize_doi(doi);payload,sha=self.get('/'+quote(doi,safe=''))
        value=paper(payload.get('message',{})) if isinstance(payload,dict) else None
        if value and value['doi']!=doi:raise ValueError('DOI 回执不匹配')
        return self.store.save('doi_check',{'doi':doi,'found':value is not None,'paper':value,'provider':'Crossref',
            'response_sha256':sha,'checked_at':now(),'scope':'Metadata existence and fields only; does not validate a manuscript claim.'})

    def collection(self,search_id,selected_ids,*,base_snapshot_id=None):
        if not search_id.startswith('paper_search_'):raise ValueError('需要论文检索记录 ID')
        result=self.store.get(search_id);lookup={p['id']:p for p in [*result['papers'],*result.get('related_papers',[])]}
        if not isinstance(selected_ids,list) or not selected_ids or len(selected_ids)>20 or any(not isinstance(i,str) for i in selected_ids) or len(set(selected_ids))!=len(selected_ids) or any(i not in lookup for i in selected_ids):raise ValueError('请选择本次检索结果中的论文')
        papers=[lookup[i] for i in selected_ids]
        documents=[]
        for p in papers:
            body=(f"# {p['title']}\n\nDOI: {p['doi']}\nAuthors: {'; '.join(p['authors'])}\nYear: {p['year']}\nVenue: {p['venue']}\n"
                  f"Source: {p['url']}\nMetadata provider: Crossref\nReading scope: {p['reading_scope']}\n"
                  "Peer review not independently verified. Metadata is not evidence of clinical validity.\n\n")
            body+=('## Publisher-deposited abstract\n'+p['abstract']) if p['abstract'] else '## Evidence limitation\nNo abstract or full text was retrieved. Only bibliographic claims can be checked.'
            body+='\n\n## Retrieval screening signals\nCrossref cited-by count: '+str(p.get('citation_count'))+' (not Google Scholar count; not paper-quality certification).\n'
            if p.get('relation')=='related':body+='Related-direction candidate only; not a direct match to all original topic conditions.\n'
            if p.get('agent_screening'):
                a=p['agent_screening'];body+='\n## Agent screening rationale (metadata-level, not verified findings)\n'+a['reason']+'\n'
                for q in a['citations']:body+='- '+q['field']+': '+q['quote']+'\n'
            for s in p.get('quality_signals',[]):
                body+=f"- {s['scheme']} {s['rank']}; year={s['year']}; category={s['category']}; status={s['status']}; provenance={s['provenance']}; edition={s['edition']}; source={s['source_url']}; checked={s['checked_at']}\n"
            documents.append({'source':'papers/'+p['id']+'.md','text':body})
        if base_snapshot_id:self.store.require_active_snapshot(base_snapshot_id)
        existing=self.store.snapshot(base_snapshot_id)[0]['documents'] if base_snapshot_id else []
        merged={d['source']:d for d in existing}
        for d in documents:
            source=d['source']
            if source in merged and merged[source]['text']!=d['text']:
                # Preserve an earlier provider record instead of overwriting it.
                source='paper_updates/'+search_id+'/'+source
            merged[source]={**d,'source':source}
        snapshot=self.store.ingest(list(merged.values()))
        return self.store.save('paper_collection',{'search_id':search_id,'selected_ids':selected_ids,'papers':papers,
            'base_snapshot_id':base_snapshot_id,**snapshot})


def bibliography(papers):
    def tex(text):return ''.join({'\\':'\\textbackslash{}','{':'\\{','}':'\\}','%':'\\%','&':'\\&','_':'\\_','#':'\\#'}.get(c,c) for c in str(text)).replace('\n',' ')
    entries=[]
    for p in papers:
        kind='inproceedings' if p['publication_type']=='proceedings-article' else 'article'
        venue='booktitle' if kind=='inproceedings' else 'journal'
        fields={'title':p['title'],'author':' and '.join(p['authors']),'year':p['year'] or '',venue:p['venue'],'doi':p['doi'],'url':p['url']}
        entries.append('@'+kind+'{'+p['id']+',\n'+',\n'.join('  '+k+' = {'+tex(v)+'}' for k,v in fields.items())+'\n}')
    return '\n\n'.join(entries)+'\n'

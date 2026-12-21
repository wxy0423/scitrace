"""LangGraph five-role scholarly discovery with auditable, bounded external queries."""
from __future__ import annotations

import copy
import re

from .document_flow import LEADER,EVIDENCE,ANALYST,WRITER,AUDITOR
from .gate import check_answer
from .paper_query import prepare_query
from .papers import PaperCatalog
from .store import Store

PROTOCOL='langgraph-paper-discovery-v1'


class DiscoveryContractError(ValueError):
    def __init__(self,code,message):
        self.code,self.field=code,'result'
        super().__init__(message)


DISCOVERY_DAG={
    'docs_scope':(ANALYST,()),
    'docs_challenge':(AUDITOR,('docs_scope',)),
    'docs_evidence':(EVIDENCE,('docs_scope','docs_challenge')),
    'docs_answer':(WRITER,('docs_evidence','docs_challenge')),
    'docs_review':(AUDITOR,('docs_answer',)),
}


def bounded_text(value,maximum=400):
    if not isinstance(value,str) or not 1<=len(value.strip())<=maximum or re.search(r'https?://|[\x00-\x1f]',value):
        raise ValueError('文献规划字段应为有界文字，不能包含 URL 或控制字符')
    return value.strip()


def validate_query_plan(value,options):
    base=prepare_query(options['topic'],options.get('match_mode','all'))
    if not isinstance(value,dict) or set(value)!={'concepts','queries','related_directions','ambiguities'}:
        raise ValueError('文献检索计划格式错误')
    concepts=value['concepts']
    if not isinstance(concepts,list) or len(concepts)!=len(base['groups']):raise ValueError('不能删除原主题条件')
    groups=[]
    for i,(concept,original) in enumerate(zip(concepts,base['groups']),1):
        if not isinstance(concept,dict) or set(concept)!={'id','aliases'} or concept['id']!='c'+str(i):raise ValueError('主题编号不匹配')
        aliases=concept['aliases']
        if not isinstance(aliases,list) or not 1<=len(aliases)<=8:raise ValueError('每个主题至多八个扩展术语')
        aliases=[bounded_text(a,100) for a in aliases]
        groups.append({**original,'aliases':list(dict.fromkeys([*original['aliases'],*aliases])),
            'agent_expansion':True,'dictionary_expansion':True})
    queries=value['queries']
    if not isinstance(queries,list) or not 1<=len(queries)<=3:raise ValueError('至多三条原主题查询')
    queries=list(dict.fromkeys(bounded_text(q,300) for q in queries))
    directions=value['related_directions']
    if not isinstance(directions,list) or len(directions)>2:raise ValueError('至多两个联想方向')
    related=[]
    for i,d in enumerate(directions,1):
        if not isinstance(d,dict) or set(d)!={'id','label','query','terms','reason'} or d['id']!='d'+str(i):raise ValueError('联想方向格式错误')
        if not isinstance(d['terms'],list) or not 1<=len(d['terms'])<=5:raise ValueError('联想方向需要一至五个可核对术语')
        related.append({'id':d['id'],'label':bounded_text(d['label'],100),'query':bounded_text(d['query'],300),
            'terms':[bounded_text(t,100) for t in d['terms']],'reason':bounded_text(d['reason'])})
    ambiguities=value['ambiguities']
    if not isinstance(ambiguities,list) or len(ambiguities)>3:raise ValueError('歧义说明超出上限')
    return {**base,'groups':groups,'queries':list(dict.fromkeys([*queries,*(d['query'] for d in related)])),
        'related_directions':related,'ambiguities':[bounded_text(s) for s in ambiguities],
        'scope':'LangGraph Team 联想术语；须核对其语义。原始主题、AND/OR 和硬筛选保持，相关方向单列。'}


def screening_gate(value,papers):
    errors=[];byid={p['id']:p for p in papers}
    def reject(code,field,paper_id=None,**details):
        errors.append({'code':code,'field':field,**({'paper_id':paper_id} if paper_id else {}),**details})
        raise ValueError
    try:
        if not isinstance(value,dict) or set(value)!={'assessments','limitations'}:raise ValueError
        items=value['assessments']
        if not isinstance(items,list) or len(items)!=len(byid):raise ValueError
        seen=set()
        for a in items:
            if not isinstance(a,dict) or set(a)!={'paper_id','decision','relation','reason','citations'}:raise ValueError
            ident=a['paper_id'];p=byid.get(ident)
            if not p or ident in seen:reject('unknown_or_duplicate_paper','paper_id',ident)
            if a['decision'] not in {'keep','exclude','uncertain'}:reject('invalid_decision','decision',ident)
            if a['relation']!=p['relation']:reject('relation_must_copy_exact_class','relation',ident)
            seen.add(ident);bounded_text(a['reason'],500)
            if not isinstance(a['citations'],list) or not 1<=len(a['citations'])<=2:raise ValueError
            quotes=[]
            for q in a['citations']:
                if not isinstance(q,dict) or set(q)!={'field','quote'} or q['field'] not in {'title','abstract'}:raise ValueError
                if not isinstance(q['quote'],str) or not 8<=len(q['quote'])<=500 or q['quote'] not in p.get(q['field'],''):
                    other=next((field for field in ('title','abstract') if isinstance(q['quote'],str) and q['quote'] in p.get(field,'')),None)
                    reject('quote_mismatch','citations',ident,**({'found_in_field':other,'labelled_field':q['field']} if other else {}))
                quotes.append({'chunk_id':ident,'quote':q['quote']})
            if not check_answer({'abstain':False,'claims':[{'text':a['reason'],'citations':quotes}]},
                [{'id':ident,'text':p['title']+'\n'+p.get('abstract','')}])['ok']:reject('unsupported_number','reason',ident)
        if not isinstance(value['limitations'],list) or not 1<=len(value['limitations'])<=5:raise ValueError
        for s in value['limitations']:bounded_text(s,600)
    except (ValueError,KeyError,TypeError):
        if not errors:errors.append({'code':'invalid_paper_screening'})
    return {'ok':not errors,'errors':errors,'scope':'Exact returned paper IDs, fields, quotes and numeric support; not semantic truth.'}


class DiscoveryFlow:
    dag={k:v for k,v in DISCOVERY_DAG.items() if k in {'docs_scope','docs_challenge'}}
    task_type='literature_discovery'
    def __init__(self,packet,state,*,catalog=None):
        self.state=state;self.store=Store(packet['store_root']);self.options=packet['paper_options']
        self.events=[]
        self.allowed_tasks={k:v[0] for k,v in DISCOVERY_DAG.items()}|{
            'docs_scope_revise':ANALYST,'docs_scope_recheck':AUDITOR,'docs_revise':WRITER,'docs_rereview':AUDITOR}
        self.catalog=catalog or PaperCatalog(self.store)
        self.base=prepare_query(self.options['topic'],self.options.get('match_mode','all'))
        self.search=None;self.query_plan=None;self.candidates={}
        self.payloads={r:{'task_type':self.task_type,'topic':self.options['topic'],'completion_transport':'object-result-v1',
            'concepts':[{'id':'c'+str(i),'label':g['label'],'aliases':g['aliases']} for i,g in enumerate(self.base['groups'],1)],
            'hard_filters':{k:v for k,v in self.options.items() if k!='topic'},'protocol':PROTOCOL,
            'scope':'Only the explicit user topic/filters and public returned metadata. No project documents or manuscript. '
                'Search terms may use domain knowledge as hypotheses. Never invent papers or claims of quality. '
                'This task selects bibliographically relevant candidates, not verified full-text findings. '
                'Direct and related are application-assigned classes. A related paper may be kept in a SEPARATE related list '
                'even when it does not match all original concepts. A metadata-only title can support title-level relevance, '
                'never empirical quality or results. The application enforces all years, types, citation and venue filters.'}
            for r in (EVIDENCE,ANALYST,WRITER,AUDITOR)}
        self.contracts={r:'Follow the current task_context contract; other roles have different schemas.' for r in self.payloads}
        self.task_contracts={
            'docs_scope':'Return {"concepts":[{"id":"c1","aliases":["English synonyms"]}],'
                '"queries":["1–3 concise English searches"],"related_directions":[{"id":"d1","label":"方向中文名",'
                '"query":"one English query","terms":["1–5 English terms"],"reason":"为何与原主题相关"}],"ambiguities":["0–3 ambiguities"]}. '
                'Preserve every input concept ID in order. At most 8 aliases per concept. Aliases must be synonyms, not merely adjacent topics. '
                'Use a small number of precise aliases; reusing the supplied aliases is sufficient. '
                'For modality fusion do NOT add early/late/feature-level/decision-level fusion as synonyms; those strategies '
                'can occur within a single modality. Put non-synonymous methods into related directions instead. '
                'Generate English queries for Chinese input. At most TWO related directions, explicitly separate from direct matches. '
                'Examples: fall detection may connect to human activity recognition or multimodal sensing. '
                'fusion alone is ambiguous; record that and explore information/sensor fusion without declaring a domain confirmed. '
                'No DOI, invented paper titles, URLs or filter changes. Plan queries only, never claim they already ran.',
            'docs_evidence':'Return {"execute":true}. Read the checked query plan. This completes your request to execute its bounded searches; '
                'the application performs real Crossref calls, deduplication and unchanged filters once. Do not invent results.',
            'docs_challenge':'Return {"approved":bool,"findings":["at most 5 specific concerns"]}. Audit synonyms and related-direction boundaries '
                'against the input concepts. Reject a plan that misrepresents a related field as a synonym or removes conditions. '
                'Do not require the queries to return papers yet. Approved has empty findings. '
                'Important: query_plan.queries intentionally combines direct and related searches for bounded candidate acquisition; '
                'the application rechecks every result against the original concept groups and labels related-only results separately. '
                'That combination is NOT a defect. Years and other hard filters are enforced by code, not natural-language query strings. '
                'Do not demand these filters be repeated in the queries. Only flag a genuine synonym/meaning error.',
            'docs_answer':'Return {"assessments":[{"paper_id":"exact supplied ID","decision":"keep|exclude|uncertain",'
                '"relation":"direct","reason":"简短中文相关性理由",'
                '"citations":[{"field":"title|abstract","quote":"exact contiguous quote >=8 characters"}]}],'
                '"limitations":["1–5 limitations"]}. Assess EVERY supplied candidate exactly once. Use only actual title/abstract, '
                'not outside knowledge. Keep related papers separately; never upgrade related to direct or invent missing metadata. '
                'Allowed relation values are exactly "direct" or "related"; copy the exact candidate value, without extra words. '
                'Allowed decision values are exactly "keep", "exclude", "uncertain". Allowed citation fields: "title", "abstract". '
                'A relevant related-direction candidate CAN have decision="keep"; this does not enter the direct list. '
                'Uncertain/excluded papers do not enter the final selected list. Each reason needs exact quotes with all mentioned numbers. '
                'Prefer short reasons without restating years or metrics. No claims of paper correctness or having read full text. '
                'Prefer one short original quote per paper (8–500 characters) and a reason under 80 Chinese characters. '
                'Title and abstract are separate fields: a copied title MUST use field="title", even for a paper that also has an abstract. '
                'Use the provided title_citation template when supporting title-level relevance. Do not label it abstract. '
                'If no candidates return assessments=[] and explain filters, not invented papers.',
            'docs_review':'Return {"approved":bool,"findings":["at most 5 specific defects"]}. Independently audit the Writer reasons '
                'against original metadata, classification and application_gate. Cannot approve a failed gate or rejected query plan. '
                'Honest zero results are acceptable. Approved requires findings=[]. '
                'Keeping related candidates is legitimate because they are displayed separately, not promoted to direct matches. '
                'Title-level relevance is acceptable for metadata_only records if no method, result or quality is claimed. '
                'screening_summary.first_rejection_counts only counts EXCLUDED raw records, not passed candidate counts. '
                'Do not infer zero passed candidates from rejection counts. Audit the actual candidate_papers and screening_counts.',
        }
        self.task_contracts['docs_scope_revise']=self.task_contracts['docs_scope']+' Fix only the query_audit concerns once; preserve all original concepts and filters.'
        self.task_contracts['docs_scope_recheck']=self.task_contracts['docs_challenge']+' Review the revised plan once.'
        self.task_contracts['docs_revise']=self.task_contracts['docs_answer']+' Fix effective_audit and application_gate defects once; no extra searches. effective_audit is authoritative even if previous_audit.approved was true. Correct the cited field or copy a genuine passage; never invent or relabel source text.'
        self.task_contracts['docs_rereview']=self.task_contracts['docs_review']+' Review the revised result.'

    def next_batch(self,created,completed,results):
        if not created:return self.dag
        if not set(self.dag)<=completed:return {}
        if not results['docs_challenge']['approved']:
            if 'docs_scope_revise' not in created:
                return {'docs_scope_revise':(ANALYST,('docs_challenge',)),
                    'docs_scope_recheck':(AUDITOR,('docs_scope_revise',))}
            if 'docs_scope_recheck' not in completed or not results['docs_scope_recheck']['approved']:return {}
        if 'docs_evidence' not in created:
            audit='docs_scope_recheck' if 'docs_scope_recheck' in created else 'docs_challenge'
            return {'docs_evidence':(EVIDENCE,(audit,)),
                'docs_answer':(WRITER,('docs_evidence',audit)),'docs_review':(AUDITOR,('docs_answer',))}
        if 'docs_review' in completed and not self.audit_outcome('docs_review',results)['approved'] and 'docs_revise' not in created:
            return {'docs_revise':(WRITER,('docs_review',)),'docs_rereview':(AUDITOR,('docs_revise',))}
        return {}

    def ready_to_finish(self,created,completed,results):
        if self.next_batch(created,completed,results):return False
        if 'docs_scope_recheck' in completed and not results['docs_scope_recheck']['approved']:
            return bool(created) and created<=completed
        terminal='docs_rereview' if 'docs_revise' in created else 'docs_review'
        return bool(created) and created<=completed and terminal in completed

    def pool(self):
        return [*self.search['papers'],*self.search.get('related_papers',[])] if self.search else []

    def audit_outcome(self,stage,results):
        """Retain the model audit while the application decides whether repair is needed."""
        raw=results.get(stage,{})
        writer=results.get('docs_revise' if stage=='docs_rereview' else 'docs_answer')
        gate=screening_gate(writer,self.pool())
        query_audit=results.get('docs_scope_recheck',results.get('docs_challenge',{}))
        return {'approved':raw.get('approved') is True and query_audit.get('approved') is True and gate['ok'],
            'provider_approved':raw.get('approved') is True,'findings':raw.get('findings',[]),
            'application_gate':gate,'scope':'Effective release/repair decision; original Auditor handoff is unchanged.'}

    def context_for(self,role,task,results):
        value={'contract':self.task_contracts.get(task,''),'query_plan':self.query_plan}
        if role==LEADER:
            latest=results.get('docs_revise',results.get('docs_answer'))
            value.update(contract='Coordinate only. At final release use release_checks below: the revised Writer result and '
                'docs_rereview supersede the original docs_answer/docs_review, if present. Historical failed validations '
                'remain in the audit trail but are not unresolved defects of the revised result. Do not reject solely '
                'because an earlier superseded draft failed. Never approve a current failed gate or audit.',
                release_checks={'query_audit':results.get('docs_scope_recheck',results.get('docs_challenge')),
                    'current_writer_stage':'docs_revise' if 'docs_revise' in results else 'docs_answer',
                    'current_application_gate':screening_gate(latest,self.pool()),
                    'current_audit':self.audit_outcome('docs_rereview' if 'docs_rereview' in results else 'docs_review',results),
                    'superseded_stages':(['docs_answer','docs_review'] if 'docs_rereview' in results else [])+
                        (['docs_scope','docs_challenge'] if 'docs_scope_recheck' in results else [])})
        def obj(properties,**extra):
            return {'type':'object','properties':properties,'required':list(properties),'additionalProperties':False,**extra}
        text={'type':'string'}
        if task in {'docs_scope','docs_scope_revise'}:
            value['result_schema']=obj({
                'concepts':{'type':'array','minItems':len(self.base['groups']),'maxItems':len(self.base['groups']),
                    'items':obj({'id':{'type':'string','enum':['c'+str(i) for i in range(1,len(self.base['groups'])+1)]},
                        'aliases':{'type':'array','minItems':1,'maxItems':8,'items':{'type':'string','maxLength':100}}})},
                'queries':{'type':'array','minItems':1,'maxItems':3,'items':{'type':'string','maxLength':300}},
                'related_directions':{'type':'array','maxItems':2,'items':obj({'id':{'type':'string','enum':['d1','d2']},
                    'label':text,'query':text,'terms':{'type':'array','minItems':1,'maxItems':5,'items':text},'reason':text})},
                'ambiguities':{'type':'array','maxItems':3,'items':text}})
        elif task=='docs_evidence':value['result_schema']=obj({'execute':{'type':'boolean','const':True}})
        elif task in {'docs_challenge','docs_scope_recheck','docs_review','docs_rereview'}:
            value['result_schema']=obj({'approved':{'type':'boolean'},'findings':{'type':'array','maxItems':5,
                'items':{'type':'string','minLength':1,'maxLength':600}}},
                allOf=[{'if':{'properties':{'approved':{'const':True}}},'then':{'properties':{'findings':{'maxItems':0}}}}])
        elif task in {'docs_answer','docs_revise'}:
            value['result_schema']=obj({'assessments':{'type':'array','minItems':len(self.pool()),'maxItems':len(self.pool()),
                'items':obj({'paper_id':{'type':'string','enum':[p['id'] for p in self.pool()]},
                    'decision':{'type':'string','enum':['keep','exclude','uncertain']},
                    'relation':{'type':'string','enum':['direct','related']},'reason':{'type':'string','maxLength':500},
                    'citations':{'type':'array','minItems':1,'maxItems':2,'items':obj({
                        'field':{'type':'string','enum':['title','abstract']},'quote':{'type':'string','minLength':8,'maxLength':500}})}})},
                'limitations':{'type':'array','minItems':1,'maxItems':5,'items':text}})
        value['query_audit']=results.get('docs_scope_recheck',results.get('docs_challenge'))
        if task in {'docs_answer','docs_review','docs_revise','docs_rereview'}:
            value.update(candidate_papers=[{**{k:p.get(k) for k in ('id','title','abstract','year','venue','reading_scope','relation')},
                'title_citation':{'field':'title','quote':p['title'][:500]} if len(p['title'])>=8 else None}
                for p in self.pool()],
                screening_counts={'direct_passed':len(self.search['papers']) if self.search else 0,
                    'related_passed':len(self.search.get('related_papers',[])) if self.search else 0},
                screening_summary=self.search.get('screening_summary') if self.search else None)
        if task in {'docs_review','docs_revise','docs_rereview'}:
            value['writer_result']=results.get('docs_revise',results.get('docs_answer'))
            value['previous_audit']=results.get('docs_review')
            value['application_gate']=screening_gate(value['writer_result'],self.pool())
            if task=='docs_revise':value['effective_audit']=self.audit_outcome('docs_review',results)
        return value

    def validate(self,task,value,results):
        if task in {'docs_scope','docs_scope_revise'}:
            try:self.query_plan=validate_query_plan(value,self.options)
            except (ValueError,KeyError,TypeError) as exc:
                self.state['discovery_contract_error']=str(exc) if isinstance(exc,ValueError) else '查询计划缺少必要字段'
                raise DiscoveryContractError('discovery_plan_contract','Invalid query plan') from None
            self.state['discovery_query_plan']=self.query_plan
        elif task=='docs_evidence':
            if value!={'execute':True}:
                self.state['discovery_contract_error']='检索执行结果必须仅包含 execute=true，不能添加或替换字段'
                raise DiscoveryContractError('discovery_execute_contract','Expected only execute=true')
            if not results.get('docs_scope_recheck',results.get('docs_challenge',{})).get('approved'):
                raise DiscoveryContractError('discovery_plan_unapproved','查询计划尚未通过审核，不能发起外部检索')
            try:
                self.search=self.catalog.search(**self.options,_plan=self.query_plan,_retrieval_phase='agent_unreviewed')
            except ValueError as exc:
                self.state['discovery_search_error']=str(exc)[:500]
                raise DiscoveryContractError('discovery_metadata_unavailable','External metadata request failed') from None
            self.state['discovery_search_id']=self.search['id']
            return {'actual_requests':self.search['request_count'],'candidate_count':self.search['candidate_count'],
                'passed_filters':len(self.pool()),'filters_preserved':True}
        elif task in {'docs_answer','docs_revise'}:
            return {'application_gate':screening_gate(value,self.pool())}
        elif task in {'docs_challenge','docs_scope_recheck','docs_review','docs_rereview'}:
            if not isinstance(value,dict) or set(value)!={'approved','findings'} or type(value['approved']) is not bool:
                raise DiscoveryContractError('discovery_audit_schema','文献审计合同错误')
            if not isinstance(value['findings'],list) or len(value['findings'])>5:
                raise DiscoveryContractError('discovery_audit_findings','审计意见超出上限')
            try:
                for s in value['findings']:bounded_text(s,600)
            except ValueError:raise DiscoveryContractError('discovery_audit_findings','审计意见需要有界文字') from None
            if value['approved'] and value['findings']:
                raise DiscoveryContractError('discovery_audit_findings','通过的审计不能保留拒绝意见')
            if task in {'docs_review','docs_rereview'}:
                outcome=self.audit_outcome(task,{**results,task:value})
                return {'effective_approved':outcome['approved'],'provider_approved':value['approved'],
                    'application_gate':outcome['application_gate']}
        else:raise ValueError('未知文献任务')

    def finish(self,team,final):
        results=team.ledger.results
        answer=results.get('docs_revise',results.get('docs_answer'));review=results.get('docs_rereview',results.get('docs_review',{}))
        query_audit=results.get('docs_scope_recheck',results.get('docs_challenge',{}))
        return {'discovery_search_id':self.search['id'] if self.search else None,'discovery_query_plan':self.query_plan,'screening':answer,
            'query_audit':query_audit,'review':review,
            'approved':final['approved'] and review.get('approved',False) and query_audit.get('approved',False) and screening_gate(answer,self.pool())['ok'],
            'evidence':[],'proposed_answer':{'abstain':True,'claims':[]}}


class PaperDiscovery:
    def __init__(self,store,bridge):self.store,self.bridge=store,bridge

    def run(self,options,*,project_id=None,progress=None,cancel_event=None):
        import inspect
        from .team_bridge import TeamFailure
        from .projects import Projects
        from .retrieval import RetrievalConfig
        defaults={k:p.default for k,p in inspect.signature(PaperCatalog.search).parameters.items()
            if p.default is not inspect.Parameter.empty and not k.startswith('_')}
        options={**defaults,**options};options['venues']=options.get('venues') or []
        if project_id:Projects(self.store).get(project_id)
        prepare_query(options['topic'],options.get('match_mode','all'))
        if options.get('year_from') and options.get('year_to') and options['year_from']>options['year_to']:
            raise ValueError('起始年份不能晚于结束年份')
        if options['quality_filter']!='all':
            from .venue_quality import VenueQuality
            quality=VenueQuality(self.store)
            scheme={'ccf':'CCF','scie':'SCIE','jcr':'JCR','cas':'CAS'}[options['quality_filter'].split('_')[0]]
            if not quality.database.has_scheme(scheme,year=options['quality_year'],category=options['quality_category']):
                raise ValueError('本地缺少所选等级体系/年份/学科目录；未调用模型')
        try:
            result=self.bridge.run(self.store,'',options['topic'],RetrievalConfig(),task_type='literature_discovery',
                paper_options=options,progress=progress,cancel_event=cancel_event)
        except TeamFailure as exc:result=exc.result
        team=result.get('team',{});raw=None
        if result.get('discovery_search_id'):raw=self.store.get(result['discovery_search_id'])
        pool=[*raw['papers'],*raw.get('related_papers',[])] if raw else []
        screening=result.get('screening');gate=screening_gate(screening,pool)
        handoffs=team.get('handoffs',[])
        writer=next((h['result'] for h in reversed(handoffs) if h.get('stage') in {'docs_answer','docs_revise'}),None)
        stages={h.get('stage'):h.get('result') for h in handoffs}
        try:
            provenance_ok=(raw is not None and raw['topic']==options['topic'] and
                raw.get('retrieval_phase')=='agent_unreviewed' and
                raw['query_plan']==validate_query_plan(stages.get('docs_scope_revise',stages.get('docs_scope')),options) and
                stages.get('docs_scope_recheck',stages.get('docs_challenge'))==result.get('query_audit') and result.get('query_audit',{}).get('approved') is True and
                stages.get('docs_rereview',stages.get('docs_review'))==result.get('review') and result.get('review',{}).get('approved') is True and
                stages.get('docs_finalize',{}).get('approved') is True)
        except (ValueError,TypeError,KeyError):provenance_ok=False
        if (result.get('error') or not result.get('approved') or not gate['ok'] or writer!=screening or not raw
                or not provenance_ok or raw['filters']!={k:v for k,v in options.items() if k!='topic'}):
            record=self.store.save('paper_discovery',{'topic':options['topic'],'project_id':project_id,
                'status':'cancelled' if result.get('cancelled') else 'failed','error':result.get('error') or '文献 Agent 结果未通过发布核对',
                'team':team,'usage':team.get('usage',{}),'query_plan':result.get('discovery_query_plan'),
                'unreviewed_search_id':raw['id'] if raw else None,'screening_gate':gate,
                'candidate_screening_gate':screening_gate(writer,pool) if writer is not None else None,
                'candidate_counts':{'direct':len(raw['papers']),'related':len(raw.get('related_papers',[]))} if raw else None,
                'filters':{k:v for k,v in options.items() if k!='topic'},
                'failed_stage':team.get('failure',{}).get('task_id') if team.get('failure') else
                    ('docs_rereview' if 'docs_rereview' in stages else 'docs_review' if 'docs_review' in stages else None),
                'publication_checks':{'query_plan_audit':result.get('query_audit'),
                    'screening_audit':result.get('review'),'leader_approved':stages.get('docs_finalize',{}).get('approved'),
                    'provenance_ok':provenance_ok}})
            return record
        keep={a['paper_id']:a for a in screening['assessments'] if a['decision']=='keep'}
        payload=copy.deepcopy(raw);payload.pop('id',None)
        for key in ('papers','related_papers'):
            payload[key]=[{**p,'agent_screening':keep[p['id']]} for p in raw.get(key,[]) if p['id'] in keep]
        payload.update(retrieval_phase='agent_reviewed',parent_search_id=raw['id'],discovery_protocol=PROTOCOL,
            team=team,usage=team.get('usage',{}),model_calls=team.get('usage',{}).get('model_calls'),
            agent_screening=screening,
            agent_limitations=screening['limitations'],agent_exclusions=[a for a in screening['assessments'] if a['decision']!='keep'],
            agent_screening_gate=gate,query_audit=result['query_audit'])
        record=self.store.save('paper_search',payload)
        if project_id:Projects(self.store).attach(project_id,record['id'],'paper_search')
        return record

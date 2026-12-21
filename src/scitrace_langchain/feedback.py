"""Bounded directed questions on the LangGraph scheduler; never a free-form chat bus."""
from __future__ import annotations

import copy
import re
from types import SimpleNamespace

from .document_flow import LEADER, EVIDENCE, ANALYST, WRITER, AUDITOR
from .gate import check_answer
from .citations import bind_answer_quotes
from .retrieval import Index, RetrievalConfig

LEGACY_PROTOCOL='bounded-feedback-v1'
PROTOCOL='bounded-feedback-v2'
REQUEST_ROLES={'docs_benchmark':ANALYST,'docs_challenge':AUDITOR,'docs_answer':WRITER,'docs_review':AUDITOR}
LIMITS={'evidence_requests':4,'requests_per_stage':1,'queries_per_request':1,
        'writer_supplements':1,'audit_supplements':1,'discussion_rounds':1,'selected_chunks':16}
REQUEST_CONTRACT=(' Optional evidence_requests is an ARRAY containing at most ONE {"question":"specific missing fact",'
    '"query":"one local search query","sources":["0–2 exact catalog names; empty means current snapshot"],'
    '"kind":"data|protocol|support|comparison|other"}. The recipient is always Evidence; '
    'do not request external search, user secrets, tools, extra members or another round. '
    'Use evidence_requests=[{...}], never a single object. Empty/omitted means no request. Report a bounded draft with honest gaps while awaiting evidence. '
    'One response can cite at most THREE current passages; narrow requests accordingly, not an all-document inventory. '
    'Use already supplied year quote templates and machine inventory instead of asking Evidence to recount them.')
DISCUSSION_CONTRACT=(' Optional discussion_request: {"question":"one substantive comparison dispute",'
    '"positions":[{"claim":"first position","citations":[{"chunk_id":"candidate ID","quote":"exact quote"}]},'
    '{"claim":"opposing position","citations":[{"chunk_id":"different candidate ID","quote":"exact quote"}]}]}. '
    'Both positions need original evidence; no invented disagreement. At most one discussion is scheduled globally.')
RESPONSE_CONTRACT=(' Return {"request_id":"exact supplied ID","status":"supported|partial|not_found",'
    '"answer":"bounded reply in user language","selected_ids":["up to 3 IDs from supplied candidate_ids"],'
    '"citations":[{"chunk_id":"selected ID","quote":"exact quote >=8 chars"}],'
    '"unresolved":["up to 3 remaining questions"]}. supported/partial require quotations. '
    'not_found uses selected_ids=[] and citations=[], and only means not found in the supplied local passages. '
    'Do not change the request, run tools, add requests, or silently turn uncertainty into a fact. '
    'For a request broader than three passages or the supplied candidates, answer only the supported subset with status=partial and list the rest in unresolved. '
    'Do not assert global counts or years without exact quotations containing those numbers. '
    'Content failing the source gate is quarantined, not trusted; it never becomes evidence automatically.')
DISCUSS_CONTRACT=(' Return {"discussion_id":"discussion_1","assessment":"supports_a|supports_b|inconclusive",'
    '"position":"your evidence-based assessment","citations":[{"chunk_id":"supplied candidate ID","quote":"exact quote"}],'
    '"unresolved":["up to 3 unresolved conditions"]}. Read both positions and original passages; '
    'one response per role only. Agreement is tentative, never proof or majority voting. No new requests.')


class FeedbackValidationError(ValueError):
    """Fixed diagnostic codes only; never put a rejected quote in the receipt."""
    def __init__(self,code,field):
        self.code,self.field=code,field
        super().__init__('Directed feedback validation failed: '+code)


def response_schema(request):
    ids=request['search']['candidate_ids']
    return {'type':'object','properties':{
        'request_id':{'type':'string','enum':[request['id']]},
        'status':{'type':'string','enum':['supported','partial','not_found'] if ids else ['not_found']},
        'answer':{'type':'string','minLength':1,'maxLength':1200},
        'selected_ids':{'type':'array','maxItems':3 if ids else 0,'uniqueItems':True,
                        'items':{'type':'string','enum':ids} if ids else {'type':'string'}},
        'citations':{'type':'array','maxItems':3 if ids else 0,'items':{'type':'object','properties':{
            'chunk_id':{'type':'string','enum':ids} if ids else {'type':'string'},
            'quote':{'type':'string','minLength':8}},'required':['chunk_id','quote'],'additionalProperties':False}},
        'unresolved':{'type':'array','minItems':0 if ids else 1,'maxItems':3,
                      'items':{'type':'string','minLength':1,'maxLength':600}}},
        'required':['request_id','status','answer','selected_ids','citations','unresolved'],'additionalProperties':False}


def text(value,limit=600):
    if not isinstance(value,str) or not 1<=len(value.strip())<=limit:raise ValueError('Feedback text is empty or exceeds its bound')
    return value.strip()


def strings(value,maximum=3):
    if not isinstance(value,list) or len(value)>maximum:raise ValueError('Feedback list exceeds its bound')
    return [text(x) for x in value]


def quoted(claim,citations,evidence,*,protocol='numeric-cjk-v2'):
    if not isinstance(citations,list) or not 1<=len(citations)<=3 or not check_answer(
            {'abstain':False,'claims':[{'text':claim,'citations':citations}]},evidence,protocol=protocol)['ok']:
        raise ValueError('Feedback quotes, source IDs or numbers do not match the supplied passages')


def assess_response(value,request,candidates):
    """Strict envelope; independently classify content without committing it."""
    if not isinstance(value,dict) or set(value)!={'request_id','status','answer','selected_ids','citations','unresolved'}:
        raise FeedbackValidationError('feedback_response_schema','result')
    if value['request_id']!=request['id']:raise FeedbackValidationError('feedback_request_id','request_id')
    try:text(value['answer'],1200);strings(value['unresolved'])
    except ValueError:raise FeedbackValidationError('feedback_text_bound','answer') from None
    ids,status,citations=value['selected_ids'],value['status'],value['citations']
    if not isinstance(ids,list) or len(ids)>3 or any(not isinstance(i,str) or i not in request['search']['candidate_ids'] for i in ids) or len(set(ids))!=len(ids):
        raise FeedbackValidationError('feedback_foreign_passage','selected_ids')
    if status=='not_found':
        if ids or not isinstance(citations,list) or citations or not value['unresolved']:raise FeedbackValidationError('feedback_not_found_contract','status')
        return {'status':'not_found','errors':[],'quote_bindings':[]}
    if status not in {'supported','partial'}:raise FeedbackValidationError('feedback_status','status')
    if (not isinstance(citations,list) or not 1<=len(citations)<=3 or any(not isinstance(c,dict) or
            set(c)!={'chunk_id','quote'} or not isinstance(c['chunk_id'],str) or c['chunk_id'] not in ids or
            not isinstance(c['quote'],str) or len(c['quote'].strip())<8 for c in citations)):
        raise FeedbackValidationError('feedback_response_schema','citations')
    if {c['chunk_id'] for c in citations}!=set(ids):raise FeedbackValidationError('feedback_quote_coverage','citations')
    if status=='partial' and not value['unresolved']:raise FeedbackValidationError('feedback_partial_unresolved','unresolved')
    bound,bindings=bind_answer_quotes({'abstain':False,'claims':[{'text':value['answer'],'citations':citations}]},
        [candidates[i] for i in ids])
    gate=check_answer(bound,[candidates[i] for i in ids])
    errors=[{k:e[k] for k in ('code','values') if k in e} for e in gate['errors']]
    return {'status':'verified' if gate['ok'] else 'unverified','errors':errors,'quote_bindings':bindings}


class FeedbackFlow:
    """Wrap existing task contracts, adding conditional immutable task IDs only."""
    def __init__(self,base):
        self.base=base
        self.original_evidence=base.evidence
        self.extra_ids=[];self.requests={};self.responses={};self.discussions=[];self.exchanges={}
        self.response_checks={}
        self.events=[]
        original=getattr(base,'dag',{
            'docs_evidence':(EVIDENCE,()),'docs_benchmark':(ANALYST,()),
            'docs_answer':(WRITER,('docs_evidence','docs_benchmark')),'docs_review':(AUDITOR,('docs_answer',))})
        self.initial_dag={k:v for k,v in original.items() if k not in {'docs_answer','docs_review'}}
        self.dag=self.initial_dag
        self.allowed_tasks={**{k:v[0] for k,v in original.items()},
            'docs_initial_evidence':EVIDENCE,
            'docs_discuss_analyst':ANALYST,'docs_discuss_auditor':AUDITOR,
            'docs_writer_evidence':EVIDENCE,'docs_writer_update':WRITER,
            'docs_audit_evidence':EVIDENCE,'docs_revise':WRITER,'docs_rereview':AUDITOR}
        self.task_policy=self
        self.payloads=base.payloads;self.contracts=base.contracts
        for payload in self.payloads.values():
            payload['feedback_policy']={'protocol':PROTOCOL,'limits':LIMITS,
                'scope':'Current immutable snapshot only; no external requests or direct messages.'}
        if hasattr(base,'task_contracts'):
            for stage in REQUEST_ROLES:
                base.task_contracts[stage]+=REQUEST_CONTRACT
            for stage in ('docs_benchmark','docs_challenge'):
                base.task_contracts[stage]+=DISCUSSION_CONTRACT
            base.task_contracts['docs_synthesis']+=' If initial_feedback_requests is nonempty, include feedback_responses with exactly one bounded reply per request. '+RESPONSE_CONTRACT
        else:
            self.contracts[ANALYST]+=REQUEST_CONTRACT+DISCUSSION_CONTRACT
            self.contracts[WRITER]+=REQUEST_CONTRACT
            self.contracts[AUDITOR]+=REQUEST_CONTRACT
        base.evidence=self.evidence

    def __getattr__(self,name):return getattr(self.base,name)

    def aliases(self,results):
        value=dict(results)
        if 'docs_writer_update' in results:value['docs_answer']=results['docs_writer_update']
        for stage in ('docs_initial_evidence','docs_writer_evidence','docs_audit_evidence'):
            raw=value.get(stage,{})
            if self.response_checks.get(raw.get('request_id'),{}).get('status')=='unverified':
                value[stage]={'verification':'unverified','answer_omitted':True,
                    'unresolved':[self.requests[raw['request_id']]['question']]}
        # Complex tasks answer initial questions inside docs_synthesis. Its
        # immutable raw result must not bypass quarantine via upstream_results.
        synthesis=value.get('docs_synthesis')
        if isinstance(synthesis,dict) and synthesis.get('feedback_responses'):
            visible={a['request_id']:a for a in self.context_report()['responses']}
            value['docs_synthesis']={**synthesis,'feedback_responses':[
                copy.deepcopy(visible[a['request_id']]) for a in synthesis['feedback_responses']]}
        return value

    def evidence(self,results):
        try:original=self.original_evidence(self.aliases(results))
        except KeyError:original=[]
        ids=list(dict.fromkeys([c['id'] for c in original]+self.extra_ids))
        return [self.base.candidates[i] for i in ids]

    def retain(self,ids,results):
        combined={c['id'] for c in self.evidence(results)}|set(ids)
        if len(combined)>LIMITS['selected_chunks']:raise ValueError('Feedback selected-passage budget exhausted')
        for i in ids:
            if i not in self.extra_ids:self.extra_ids.append(i)

    def next_batch(self,created,completed,results):
        if not created:return self.initial_dag
        if not set(self.initial_dag)<=completed:return {}
        early=any(r['origin_task'] in {'docs_benchmark','docs_challenge'} for r in self.requests.values())
        if early and not hasattr(self.base,'task_contracts'):
            if 'docs_initial_evidence' not in created:return {'docs_initial_evidence':(EVIDENCE,tuple(self.initial_dag))}
            if 'docs_initial_evidence' not in completed:return {}
        initial_deps=tuple(self.initial_dag)+(('docs_initial_evidence',) if 'docs_initial_evidence' in created else ())
        # One evidence-backed discussion round, two native members in parallel.
        if self.discussions and not self.discussions[0].get('deferred'):
            discussion={'docs_discuss_analyst':(ANALYST,initial_deps),
                        'docs_discuss_auditor':(AUDITOR,initial_deps)}
            if not set(discussion)&created:return discussion
            if not set(discussion)<=completed:return {}
        if 'docs_answer' not in created:
            deps=('docs_discuss_analyst','docs_discuss_auditor') if 'docs_discuss_analyst' in created else initial_deps
            return {'docs_answer':(WRITER,deps)}
        if 'docs_answer' not in completed:return {}
        if 'feedback_docs_answer' in self.requests:
            if 'docs_writer_evidence' not in created:
                return {'docs_writer_evidence':(EVIDENCE,('docs_answer',)),
                        'docs_writer_update':(WRITER,('docs_writer_evidence','docs_answer'))}
            if 'docs_writer_update' not in completed:return {}
        if 'docs_review' not in created:
            return {'docs_review':(AUDITOR,('docs_writer_update',) if 'docs_writer_update' in created else ('docs_answer',))}
        if 'docs_review' not in completed or results['docs_review']['approved']:return {}
        if 'docs_revise' not in created:
            if 'feedback_docs_review' in self.requests:
                return {'docs_audit_evidence':(EVIDENCE,('docs_review',)),
                        'docs_revise':(WRITER,('docs_review','docs_audit_evidence')),
                        'docs_rereview':(AUDITOR,('docs_revise',))}
            return {'docs_revise':(WRITER,('docs_review',)),'docs_rereview':(AUDITOR,('docs_revise',))}
        return {}

    def ready_to_finish(self,created,completed,results):
        terminal='docs_rereview' if 'docs_revise' in created else 'docs_review'
        return bool(created) and created<=completed and terminal in completed and not self.next_batch(created,completed,results)

    def register_request(self,task,value):
        items=value.get('evidence_requests',[])
        if not isinstance(items,list) or len(items)>1:raise ValueError('At most one evidence request per supported stage')
        if items and task not in REQUEST_ROLES:raise ValueError('Feedback route or round is not permitted')
        if not items:return
        if task=='docs_review' and value.get('approved') is not False:raise ValueError('An approved audit cannot contain an unresolved evidence request')
        ident='feedback_'+task
        if ident in self.requests:raise ValueError('Feedback request is immutable and cannot repeat')
        item=items[0]
        if not isinstance(item,dict) or set(item)!={'question','query','sources','kind'}:raise ValueError('Evidence request must use the fixed schema; recipient and ID are application-owned')
        question,query=text(item['question']),text(item['query'],400)
        sources=item['sources']
        catalog={d['source'] for d in self.base.store.snapshot(self.base.snapshot)[0]['documents']} if self.base.snapshot else set()
        if not isinstance(sources,list) or len(sources)>2 or any(not isinstance(s,str) or s not in catalog for s in sources) or len(set(sources))!=len(sources):raise ValueError('Evidence request contains unknown or duplicate sources')
        if item['kind'] not in {'data','protocol','support','comparison','other'}:raise ValueError('Unknown evidence request kind')
        request={'id':ident,'origin_task':task,'from_role':REQUEST_ROLES[task],'to_role':EVIDENCE,
            'question':question,'query':query,'sources':sources,'kind':item['kind']}
        request['search']=self.search(request)
        self.requests[ident]=request
        self.events.append({'type':'feedback_requested','request_id':ident,'origin_task':task})

    def search(self,request):
        chunks=self.base.store.snapshot(self.base.snapshot)[1] if self.base.snapshot else []
        if hasattr(self.base,'article'):chunks=[c for c in chunks if c['version']!=self.base.article['sha256']]
        if request['sources']:chunks=[c for c in chunks if c['source'] in request['sources']]
        config=RetrievalConfig(**{**self.base.config.to_dict(),'top_k':8})
        # Chunk IDs are addresses, not words in the document body. Resolve only
        # inside the already filtered snapshot/source scope, never global Store.
        referenced=list(dict.fromkeys(re.findall(r'\bchunk_[a-f0-9]{24}\b',request['query'])))
        direct=[]
        if referenced:
            byid={c['id']:c for c in chunks}
            direct=[i for i in referenced if i in byid][:8]
            hits=[byid[i] for i in direct]
            decision={'requested_method':config.method,'method':'bm25' if config.method=='auto' else config.method,
                      'policy':'snapshot-chunk-id-v1'}
        else:
            hits,decision=Index(chunks,config.lsa_dimensions,config.seed).search_with_decision(request['query'],config) if chunks else ([],{'method':'bm25' if config.method=='auto' else config.method})
        size=sum(len(c['text']) for c in self.base.candidates.values());admitted=[];omitted=[]
        for c in hits:
            if c['id'] not in self.base.candidates:
                if len(self.base.candidates)>=48 or size+len(c['text'])>32000:omitted.append(c['id']);continue
                self.base.candidates[c['id']]=c;size+=len(c['text'])
            admitted.append(c['id'])
        return {'scope':'snapshot_only','method':decision['method'],'retrieval_decision':decision,'query':request['query'],
            'candidate_ids':admitted,'omitted_ids':omitted,'external_requests':0,
            'lookup':'snapshot_chunk_id' if referenced else 'keyword','direct_ids':direct}

    def register_discussion(self,task,value,results):
        item=value.get('discussion_request')
        if item is None:return
        if task not in {'docs_benchmark','docs_challenge'} or not isinstance(item,dict) or set(item)!={'question','positions'}:raise ValueError('Discussion route or schema is not permitted')
        positions=item['positions'];question=text(item['question'])
        if not isinstance(positions,list) or len(positions)!=2:raise ValueError('Discussion needs two quoted positions')
        ids=[]
        for position in positions:
            if not isinstance(position,dict) or set(position)!={'claim','citations'}:raise ValueError('Invalid discussion position')
            quoted(text(position['claim']),position['citations'],list(self.base.candidates.values()))
            ids.extend(c['chunk_id'] for c in position['citations'])
        if len(set(ids))<2:raise ValueError('Discussion must preserve two distinct evidence passages')
        record={'id':'discussion_1' if not self.discussions else 'discussion_deferred','origin_task':task,
            'question':question,'positions':copy.deepcopy(positions),'deferred':bool(self.discussions)}
        self.retain(ids,results);self.discussions.append(record)
        self.events.append({'type':'discussion_deferred' if record['deferred'] else 'discussion_requested','origin_task':task})

    def response(self,value,request,results):
        assessment=assess_response(value,request,self.base.candidates)
        if request['id'] in self.responses:raise ValueError('Evidence response cannot be repeated')
        if assessment['status']=='verified':self.retain(value['selected_ids'],results)
        self.responses[request['id']]=copy.deepcopy(value)
        self.response_checks[request['id']]=assessment
        self.events.append({'type':'feedback_quarantined' if assessment['status']=='unverified' else 'feedback_answered',
            'request_id':request['id'],'status':assessment['status']})
        return assessment

    def context_for(self,role,task,results):
        aliases=self.aliases(results)
        mapped='docs_answer' if task=='docs_writer_update' else task
        context=self.base.context_for(role,mapped,aliases) if hasattr(self.base,'context_for') else {'upstream_results':aliases}
        context['feedback_limits']=LIMITS
        if task in {'docs_answer','docs_writer_update','docs_review','docs_revise','docs_rereview'}:
            context['selected_original_chunks']=copy.deepcopy(self.evidence(results))
            context['directed_feedback']=self.context_report()
        if task=='docs_synthesis':
            pending=[r for r in self.requests.values() if r['origin_task'] in {'docs_benchmark','docs_challenge'}]
            context['initial_feedback_requests']=pending
            context['feedback_original_chunks']=[copy.deepcopy(self.base.candidates[i]) for r in pending for i in r['search']['candidate_ids']]
            if pending:context['contract']=context.get('contract',self.contracts[role])+' Include feedback_responses, one per initial_feedback_requests. '+RESPONSE_CONTRACT
            if pending and 'result_schema' in context:
                schema = copy.deepcopy(context['result_schema'])
                schema['properties']['feedback_responses'] = {'type': 'array',
                    'minItems': len(pending), 'maxItems': len(pending),
                    'items': {'anyOf': [response_schema(request) for request in pending]}}
                schema['required'].append('feedback_responses')
                context['result_schema'] = schema
                context['contract'] += (' Submit the selection fields selected_ids, gaps and coverage at the top level. '
                    'Put each directed answer only inside feedback_responses; do not replace the selection with a reply.')
        if task in {'docs_initial_evidence','docs_writer_evidence','docs_audit_evidence'}:
            request=self.requests['feedback_docs_benchmark' if task=='docs_initial_evidence' else 'feedback_docs_answer' if task=='docs_writer_evidence' else 'feedback_docs_review']
            return {'contract':'CURRENT TASK CONTRACT (supersedes the initial Evidence selection contract). '+RESPONSE_CONTRACT+
                        ' Use this exact request_id; do not return selected_ids/gaps alone. '+
                        ('No candidates are available: return not_found, empty selected_ids/citations and at least one unresolved question. '
                         'Do not reuse passages from a previous task.' if not request['search']['candidate_ids'] else
                         'Use only current candidate_ids and exact original quotes; earlier task passages outside this list are not permitted.'),
                'result_schema':response_schema(request),'request':request,
                'original_chunks':[copy.deepcopy(self.base.candidates[i]) for i in request['search']['candidate_ids']],
                'feedback_limits':LIMITS,'source_catalog':self.payloads[EVIDENCE].get('source_catalog',[]),
                'machine_inventory':self.payloads[EVIDENCE].get('machine_inventory',{})}
        if task in {'docs_discuss_analyst','docs_discuss_auditor'}:
            discussion=self.discussions[0]
            ids=list(dict.fromkeys(c['chunk_id'] for p in discussion['positions'] for c in p['citations']))
            return {'contract':DISCUSS_CONTRACT,'discussion':discussion,'original_chunks':[copy.deepcopy(self.base.candidates[i]) for i in ids],
                'feedback_limits':LIMITS}
        if task in REQUEST_ROLES and 'result_schema' in context:
            # Type optional feedback fields as well as the primary result.
            # Otherwise a model can follow the main schema but invent a
            # source/recipient shape for the optional request and stop the DAG.
            schema=copy.deepcopy(context['result_schema'])
            sources=self.base.catalog if hasattr(self.base,'catalog') else self.payloads[EVIDENCE].get('source_catalog',[])
            names=[s if isinstance(s,str) else s.get('source') for s in sources]
            names=[s for s in names if isinstance(s,str)]
            schema.setdefault('properties',{})['evidence_requests']={'type':'array','maxItems':1,'items':{
                'type':'object','properties':{
                    'question':{'type':'string','minLength':1,'maxLength':600},
                    'query':{'type':'string','minLength':1,'maxLength':400},
                    'sources':{'type':'array','maxItems':2,'uniqueItems':True,
                        'items':{'type':'string','enum':names} if names else {'type':'string'},
                        **({'maxItems':0} if not names else {})},
                    'kind':{'type':'string','enum':['data','protocol','support','comparison','other']}},
                'required':['question','query','sources','kind'],'additionalProperties':False}}
            if task=='docs_review':
                schema.setdefault('allOf',[]).append({'if':{'properties':{'approved':{'const':True}}},
                    'then':{'properties':{'evidence_requests':{'maxItems':0}}}})
            context['result_schema']=schema
        if task=='docs_writer_update':context['contract']=self.base.task_contracts['docs_answer'] if hasattr(self.base,'task_contracts') else self.contracts[WRITER]
        if task in {'docs_writer_update','docs_revise','docs_rereview'}:context['contract']=context.get('contract',self.contracts[role])+' No further evidence_requests or discussion_request; bounded feedback rounds are exhausted.'
        return context

    def validate(self,task,value,results):
        if not isinstance(value,dict):raise ValueError('Task result must be an object')
        if task in {'docs_initial_evidence','docs_writer_evidence','docs_audit_evidence'}:
            request=self.requests['feedback_docs_benchmark' if task=='docs_initial_evidence' else 'feedback_docs_answer' if task=='docs_writer_evidence' else 'feedback_docs_review']
            assessment=self.response(value,request,results)
            return {'feedback_verified':assessment['status']=='verified',
                'feedback_quarantined':assessment['status']=='unverified','assessment':assessment}
        if task in {'docs_discuss_analyst','docs_discuss_auditor'}:
            if set(value)!={'discussion_id','assessment','position','citations','unresolved'} or value['discussion_id']!='discussion_1' or value['assessment'] not in {'supports_a','supports_b','inconclusive'}:raise ValueError('Invalid bounded discussion reply')
            strings(value['unresolved']);quoted(text(value['position'],1200),value['citations'],[self.base.candidates[c['chunk_id']] for p in self.discussions[0]['positions'] for c in p['citations']])
            self.exchanges[task]=copy.deepcopy(value);return {'discussion_verified':True}
        # Requests are accepted only from designated stages, never from feedback or revision tasks.
        if task not in REQUEST_ROLES and value.get('evidence_requests'):raise ValueError('Feedback round is exhausted')
        if task not in {'docs_benchmark','docs_challenge'} and value.get('discussion_request') is not None:raise ValueError('Discussion round is exhausted')
        responses=value.get('feedback_responses',[])
        expected=[r for r in self.requests.values() if r['origin_task'] in {'docs_benchmark','docs_challenge'}]
        response_stage=task=='docs_synthesis'
        if response_stage:
            if not isinstance(responses,list) or len(responses)!=len(expected):raise ValueError('Initial directed questions need exactly one response each')
            byid={v.get('request_id'):v for v in responses if isinstance(v,dict)}
            if set(byid)!={r['id'] for r in expected}:raise ValueError('Initial feedback response IDs mismatch')
            for r in expected:self.response(byid[r['id']],r,results)
        elif responses:raise ValueError('Unexpected feedback responses outside their assigned stage')
        mapped='docs_answer' if task=='docs_writer_update' else task
        checked=self.base.validate(mapped,value,self.aliases(results))
        self.register_request(task,value)
        self.register_discussion(task,value,results)
        return checked

    def report(self):
        discussions=copy.deepcopy(self.discussions)
        for d in discussions:
            d['replies']=copy.deepcopy(self.exchanges) if not d['deferred'] else {}
            replies=list(d['replies'].values())
            d['status']='deferred_budget' if d['deferred'] else 'tentative_agreement' if len(replies)==2 and len({r['assessment'] for r in replies})==1 and replies[0]['assessment']!='inconclusive' and not any(r['unresolved'] for r in replies) else 'unresolved'
            d['unresolved']=list(dict.fromkeys(q for r in replies for q in r['unresolved'])) or ([d['question']] if d['status']!='tentative_agreement' else [])
        return {'protocol':PROTOCOL,'limits':dict(LIMITS),'scope':'snapshot_only','external_requests':0,
            'requests':copy.deepcopy(list(self.requests.values())),'responses':copy.deepcopy(list(self.responses.values())),
            'response_checks':copy.deepcopy(self.response_checks),
            'discussions':discussions,'events':copy.deepcopy(self.events)}

    def context_report(self):
        report=self.report()
        for i,a in enumerate(report['responses']):
            assessment=self.response_checks[a['request_id']]
            if assessment['status']=='unverified':
                report['responses'][i]={'request_id':a['request_id'],'verification':'unverified',
                    'answer_omitted':True,'unresolved':[self.requests[a['request_id']]['question']],
                    'instruction':'Supplement failed support checks. Do not use its answer; revise from original selected evidence or preserve this gap.'}
                report['response_checks'][a['request_id']]={'status':'unverified',
                    'errors':[{'code':e['code']} for e in assessment['errors']],'quote_bindings':[]}
            elif assessment['quote_bindings']:
                for binding in assessment['quote_bindings']:
                    a['citations'][binding['citation']]['quote']=binding['source_quote']
        return report

    def finish(self,team,final):
        proxy=SimpleNamespace(ledger=SimpleNamespace(results=self.aliases(team.ledger.results)))
        value=self.base.finish(proxy,final);value['feedback']=self.report();return value


def validate_feedback(report,evidence,chunks,team):
    """Parent/replay boundary: check routes, quotes, bounds and original handoffs."""
    errors=[]
    try:
        if not isinstance(report,dict) or report.get('protocol') not in {PROTOCOL,LEGACY_PROTOCOL} or report.get('limits')!=LIMITS or report.get('scope')!='snapshot_only' or report.get('external_requests')!=0:raise ValueError('protocol')
        modern=report['protocol']==PROTOCOL
        protocol='numeric-cjk-v2' if modern else 'citation-v1'
        requests,answers,discussions=report['requests'],report['responses'],report['discussions']
        if not isinstance(requests,list) or len(requests)>4 or not isinstance(answers,list) or len(answers)!=len(requests) or not isinstance(discussions,list) or len(discussions)>2:raise ValueError('bounds')
        byid={c['id']:c for c in chunks};finalids={c['id'] for c in evidence}
        if len(finalids)>LIMITS['selected_chunks'] or len(finalids)!=len(evidence):raise ValueError('selected_budget')
        handoffs={h['stage']:h['result'] for h in team.get('handoffs',[]) if isinstance(h,dict) and isinstance(h.get('result'),dict)}
        seen=set();response_ids=set()
        for r in requests:
            stage=r['origin_task'];ident=r['id']
            if stage not in REQUEST_ROLES or ident!='feedback_'+stage or ident in seen or r['from_role']!=REQUEST_ROLES[stage] or r['to_role']!=EVIDENCE:raise ValueError('route')
            seen.add(ident);text(r['question']);text(r['query'],400)
            if not isinstance(r['sources'],list) or len(r['sources'])>2 or len(set(r['sources']))!=len(r['sources']) or any(s not in {c['source'] for c in chunks} for s in r['sources']) or r['kind'] not in {'data','protocol','support','comparison','other'}:raise ValueError('source')
            original={k:r[k] for k in ('question','query','sources','kind')}
            if handoffs.get(stage,{}).get('evidence_requests')!=[original]:raise ValueError('request_handoff')
            search=r['search']
            if search['scope']!='snapshot_only' or search['external_requests']!=0 or search['query']!=r['query'] or search['method'] not in {'bm25','dense','hybrid'}:raise ValueError('search')
            ids=search['candidate_ids']+search['omitted_ids']
            if len(ids)>8 or len(set(ids))!=len(ids) or any(i not in byid or (r['sources'] and byid[i]['source'] not in r['sources']) for i in ids):raise ValueError('search_scope')
            if 'lookup' in search or 'direct_ids' in search:
                direct=search['direct_ids']
                if not isinstance(direct,list) or search['lookup'] not in {'keyword','snapshot_chunk_id'}:raise ValueError('lookup')
                if search['lookup']=='keyword':
                    if direct:raise ValueError('keyword_lookup')
                elif set(direct)!=set(ids) or any(i not in re.findall(r'\bchunk_[a-f0-9]{24}\b',r['query']) for i in direct):raise ValueError('id_lookup')
        for a in answers:
            ident=a['request_id'];r=next(r for r in requests if r['id']==ident)
            if ident in response_ids:raise ValueError('duplicate_response')
            response_ids.add(ident);text(a['answer'],1200);strings(a['unresolved'])
            ids=a['selected_ids']
            if not isinstance(ids,list) or len(ids)>3 or len(ids)!=len(set(ids)) or not set(ids)<=set(r['search']['candidate_ids']):raise ValueError('response_source')
            if modern:
                assessment=assess_response(a,r,byid)
                if assessment!=report.get('response_checks',{}).get(ident):raise ValueError('response_assessment')
                if assessment['status']=='verified' and not set(ids)<=finalids:raise ValueError('response_source')
            elif not set(ids)<=finalids:raise ValueError('response_source')
            elif a['status']=='not_found':
                if ids or a['citations'] or not a['unresolved']:raise ValueError('missing_support')
            elif a['status'] in {'supported','partial'}:
                quoted(a['answer'],a['citations'],[byid[i] for i in ids],protocol=protocol)
                if {q['chunk_id'] for q in a['citations']}!=set(ids) or (a['status']=='partial' and not a['unresolved']):raise ValueError('partial_support')
            else:raise ValueError('response_status')
            stage=r['origin_task']
            if stage in {'docs_benchmark','docs_challenge'}:
                saved=handoffs.get('docs_synthesis',{}).get('feedback_responses',[])
                if a not in saved and handoffs.get('docs_initial_evidence')!=a:raise ValueError('response_handoff')
            elif handoffs.get('docs_writer_evidence' if stage=='docs_answer' else 'docs_audit_evidence')!=a:raise ValueError('response_handoff')
        if seen!=response_ids:raise ValueError('unanswered')
        if modern and set(report.get('response_checks',{}))!=response_ids:raise ValueError('response_checks')
        active=0
        for d in discussions:
            stage=d['origin_task'];text(d['question']);positions=d['positions']
            if stage not in {'docs_benchmark','docs_challenge'} or handoffs.get(stage,{}).get('discussion_request')!={'question':d['question'],'positions':positions} or not isinstance(positions,list) or len(positions)!=2:raise ValueError('discussion_handoff')
            refs=[]
            for p in positions:
                quoted(text(p['claim']),p['citations'],evidence,protocol=protocol);refs.extend(q['chunk_id'] for q in p['citations'])
            if len(set(refs))<2:raise ValueError('two_sides')
            if d['deferred']:
                if d['replies'] or d['status']!='deferred_budget' or d['unresolved']!=[d['question']]:raise ValueError('deferred')
                continue
            active+=1
            if d['id']!='discussion_1' or set(d['replies'])!={'docs_discuss_analyst','docs_discuss_auditor'}:raise ValueError('discussion_round')
            for task,reply in d['replies'].items():
                if handoffs.get(task)!=reply or reply['discussion_id']!=d['id'] or reply['assessment'] not in {'supports_a','supports_b','inconclusive'}:raise ValueError('discussion_reply')
                strings(reply['unresolved']);quoted(text(reply['position'],1200),reply['citations'],[byid[i] for i in refs],protocol=protocol)
            replies=list(d['replies'].values())
            status='tentative_agreement' if len({r['assessment'] for r in replies})==1 and replies[0]['assessment']!='inconclusive' and not any(r['unresolved'] for r in replies) else 'unresolved'
            unresolved=list(dict.fromkeys(q for r in replies for q in r['unresolved'])) or ([d['question']] if status!='tentative_agreement' else [])
            if d['status']!=status or d['unresolved']!=unresolved:raise ValueError('hidden_disagreement')
        if active>1 or (discussions and active!=1):raise ValueError('discussion_budget')
    except (ValueError,KeyError,TypeError,AttributeError,StopIteration):errors.append({'code':'invalid_directed_feedback'})
    checks=report.get('response_checks',{}) if isinstance(report,dict) else {}
    unverified=[ident for ident,c in checks.items() if isinstance(c,dict) and c.get('status')=='unverified'] if isinstance(checks,dict) else []
    return {'ok':not errors,'errors':errors,
        **({'content_verified':not unverified,'unverified_request_ids':unverified} if isinstance(report,dict) and report.get('protocol')==PROTOCOL else {}),
        'scope':'Bounded routes, response handoffs, exact source quotes and explicit unresolved items; not semantic correctness.'}


def feedback_gate(report,evidence,chunks,team):
    if report is not None:return validate_feedback(report,evidence,chunks,team)
    # Legacy runs without questions remain readable; questions cannot disappear
    # merely because a worker omits the new summary field.
    if any(isinstance(h,dict) and isinstance(h.get('result'),dict) and
           (h['result'].get('evidence_requests') or h['result'].get('discussion_request'))
           for h in team.get('handoffs',[])):
        return {'ok':False,'errors':[{'code':'missing_directed_feedback'}]}
    return None

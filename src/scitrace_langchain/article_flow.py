"""Article review adapts the existing eight-task LangGraph investigation DAG."""
from __future__ import annotations

from .document_flow import ANALYST,EVIDENCE,WRITER,AUDITOR,audit_decision,text_list
from .investigation import InvestigationFlow
from .manuscripts import get_manuscript,local_checks,validate_review
from .task_skills import load_skill

ISSUE_CONTRACT='{"id":"i1 to i8 unique","category":"language|consistency|citation|factual|generalization","severity":"suggestion|warning|major","paragraph_id":"p0001","quote":"unique exact manuscript substring, 1–500 chars","reason":"explain evidence and uncertainty","evidence_status":"internal|supported|contradicted|insufficient","citations":[{"chunk_id":"selected independent reference ID","quote":"exact supporting reference >=8 chars"}],"replacement":"minimal replacement, or empty when unresolved"}'


class ReviewContractError(ValueError):
    code='article_review_candidate'
    field='result'
    def __init__(self,errors):
        self.validation_errors=errors
        super().__init__('Anchored review candidate failed its validation')


class ReviewAuditError(ValueError):
    field='findings'
    def __init__(self,code):
        self.code=code
        super().__init__('Article audit must conform to its current decision and application gate')


class ArticleReviewFlow(InvestigationFlow):
    def __init__(self,packet,state):
        super().__init__(packet,state)
        self.article=get_manuscript(self.store,packet['manuscript_id'])
        self.skill=load_skill('article-review')
        self.hints=local_checks(self.article)
        self.candidates={i:c for i,c in self.candidates.items() if c['version']!=self.article['sha256']}
        for payload in self.payloads.values():
            payload['skill']=self.skill
            payload['scope']='Review the manuscript; reference snapshot contains separate potential evidence. No outside knowledge or external requests.'
        candidate='{"issues":['+ISSUE_CONTRACT+'],"limitations":["at least one caveat"]}. At most 8 issues. '
        self.task_contracts.update({
            'docs_scope':'{"title":"review title in user language","subquestions":[{"id":"q1","question":"focused verification question"}]}. Read the supplied manuscript, plan 1–4 evidence/consistency questions. Do not declare assertions true because the author wrote them.',
            'docs_benchmark':candidate+'Inspect article internal consistency, data claims, terminology and conditional local rule hints. Use current reference candidates only for external judgments. Do not choose which conflicting experimental number is correct.',
            'docs_challenge':candidate+'Independently inspect language, unsupported generalizations and citation support. Retain questions requiring independent evidence; do not label them proven false. Return checks=[] and conflicts=[] as additional fields.',
            'docs_answer':'{"summary":"bounded review summary, not a claim of scientific correctness","issues":['+ISSUE_CONTRACT+']}. Merge the independent findings, remove false positives, cite ONLY final selected reference passages. At most 8 issues. Empty issues is allowed. Keep consistency replacements empty if numeric truth is unresolved. Output only this review schema, not the ordinary claims schema.',
            'docs_revise':'{"summary":"revised review summary","issues":['+ISSUE_CONTRACT+']}. Review and minimally fix the prior review in response to docs_review findings. Preserve manuscript anchors, uncertainty and selected-reference restrictions.',
            'docs_review':'{"approved":bool,"findings":["remaining specific issue"]}. Independently review docs_answer issues, original manuscript and independent references. Check false positives, anchors, evidence status, unsupported numeric edits and meaning preservation. A failed application_gate cannot be approved. Empty issues does not prove all claims correct.',
            'docs_rereview':'{"approved":bool,"findings":["remaining specific issue"]}. Apply the same independent checks to docs_revise, not the previous answer. Cannot override a failed application_gate.'})
        rules=(' Status rules enforced by the application: evidence_status="internal" is allowed ONLY for '
            'category="language" or "consistency". A factual/citation/generalization issue is NEVER internal, even '
            'when the manuscript wording obviously overclaims. Use "insufficient" with citations=[] if independent '
            'support is absent; do not label the assertion proven false. "supported"/"contradicted" require exact '
            'quotes from supplied independent references. A consistency issue with internal/insufficient status '
            'MUST have replacement="" for EVERY consistency issue, including wording contradictions with the '
            'test-fixture disclaimer. Even removing a number or adding a verification caveat is a nonempty '
            'replacement and is disallowed here. Put the proposed action in reason instead. '
            'A clear repeated-word language error should offer a minimal nonempty replacement. '
            'Use actual enum values, never copy a pipe-separated schema description as a value.')
        for task in ('docs_benchmark','docs_challenge','docs_answer','docs_revise','docs_review','docs_rereview'):
            self.task_contracts[task]+=rules
        for task in ('docs_review','docs_rereview'):
            self.task_contracts[task]+=' When approved=true, findings MUST be [], not a ceremonial "no issues" sentence. A pending evidence request requires approved=false. Reject actual defects for the bounded revision; do not merely repeat resolved draft findings.'

    def search_batch(self,*args,**kwargs):
        result=super().search_batch(*args,**kwargs)
        if hasattr(self,'article'):
            self.candidates={i:c for i,c in self.candidates.items() if c['version']!=self.article['sha256']}
        return result

    def context_for(self,role,task_id,results):
        result=super().context_for(role,task_id,results)
        if role in {ANALYST,AUDITOR,WRITER,EVIDENCE}:
            result['manuscript']={'id':self.article['id'],'title':self.article['title'],
                                  'sha256':self.article['sha256'],'paragraphs':self.article['paragraphs']}
            result['local_rule_hints']=self.hints
            if role == EVIDENCE:
                result['manuscript_scope'] = ('The manuscript is supplied to understand the verification questions. '
                    'Select supporting evidence only from independent reference candidates. A missing independent '
                    'reference does not mean the manuscript text was not supplied.')
        if task_id in {'docs_benchmark','docs_challenge'}:
            result['candidate_chunks']=[self.compact(c) for c in self.candidates.values()]
        if task_id in {'docs_benchmark','docs_challenge','docs_answer','docs_revise'}:
            refs=list(self.candidates) if task_id in {'docs_benchmark','docs_challenge'} else [c['id'] for c in self.evidence(results)]
            citation={'type':'object','properties':{'chunk_id':{'type':'string','enum':refs},
                'quote':{'type':'string','minLength':8,'maxLength':1500}},'required':['chunk_id','quote'],'additionalProperties':False}
            issue={'type':'object','properties':{
                'id':{'type':'string','enum':['i'+str(i) for i in range(1,9)]},
                'category':{'type':'string','enum':['language','consistency','citation','factual','generalization']},
                'severity':{'type':'string','enum':['suggestion','warning','major']},
                'paragraph_id':{'type':'string','enum':[p['id'] for p in self.article['paragraphs']]},
                'quote':{'type':'string','minLength':1,'maxLength':500},
                'reason':{'type':'string','minLength':1,'maxLength':1600},
                'evidence_status':{'type':'string','enum':['internal','supported','contradicted','insufficient']},
                'citations':{'type':'array','maxItems':3,'items':citation},
                'replacement':{'type':'string','maxLength':2000,
                    'description':'For category=consistency with internal or insufficient evidence, this must be the literal empty string. This also applies to wording contradictions, not only arithmetic. Explain any proposed action in reason.'}},
                'required':['id','category','severity','paragraph_id','quote','reason','evidence_status','citations','replacement'],
                'additionalProperties':False,'allOf':[
                    {'if':{'properties':{'evidence_status':{'const':'internal'}}},
                     'then':{'properties':{'category':{'enum':['language','consistency']}}}},
                    {'if':{'properties':{'category':{'const':'consistency'},'evidence_status':{'enum':['internal','insufficient']}}},
                     'then':{'properties':{'replacement':{'const':''}}}},
                    {'if':{'properties':{'evidence_status':{'enum':['supported','contradicted']}}},
                     'then':{'properties':{'citations':{'minItems':1}}}}]}
            props={'issues':{'type':'array','maxItems':8,'items':issue}}
            if task_id in {'docs_benchmark','docs_challenge'}:
                props['limitations']={'type':'array','minItems':1,'maxItems':8,'items':{'type':'string','minLength':1,'maxLength':2000}}
            else:props['summary']={'type':'string','minLength':1,'maxLength':2000}
            if task_id=='docs_challenge':props.update(checks={'type':'array','maxItems':0},conflicts={'type':'array','maxItems':0})
            # FeedbackFlow adds bounded evidence_requests at the result level;
            # its own validator remains authoritative for those optional fields.
            result['result_schema']={'type':'object','properties':props,'required':list(props)}
        if task_id in {'docs_review','docs_rereview'}:
            result['result_schema']={'type':'object','properties':{'approved':{'type':'boolean'},
                'findings':{'type':'array','maxItems':8,'items':{'type':'string','minLength':1,'maxLength':2000}}},
                'required':['approved','findings'],'allOf':[{'if':{'properties':{'approved':{'const':True}}},
                    'then':{'properties':{'findings':{'maxItems':0}}}}]}
        return result

    def validate(self,task_id,value,results):
        if task_id in {'docs_benchmark','docs_challenge'}:
            text_list(value,'limitations',8,required=True)
            checked=validate_review({'summary':'Candidate checks','issues':value.get('issues')},self.article,list(self.candidates.values()))
            if not checked['ok']:raise ReviewContractError(checked['errors'])
            if task_id=='docs_challenge':
                if value.get('checks')!=[] or value.get('conflicts')!=[]:raise ValueError('Article challenge uses anchored issues rather than free-form conflicts')
            return {'article_gate':checked}
        if task_id in {'docs_answer','docs_revise'}:
            checked=validate_review(value,self.article,self.evidence(results))
            self.state['article_review']=value
            return {'application_gate':checked}
        if task_id in {'docs_review','docs_rereview'}:
            approved,_=audit_decision(value,8)
            review=results.get('docs_revise',results.get('docs_answer'))
            if approved and not validate_review(review,self.article,self.evidence(results))['ok']:
                raise ReviewAuditError('article_audit_application_gate')
            return
        return super().validate(task_id,value,results)

    def finish(self,team,final):
        results=team.ledger.results
        review=results.get('docs_revise',results['docs_answer'])
        audit=results.get('docs_rereview',results['docs_review'])
        gate=validate_review(review,self.article,self.evidence(results))
        return {'evidence':self.evidence(results),'proposed_answer':{'abstain':True,'claims':[]},
            'article_review':review,'manuscript_id':self.article['id'],
            'approved':gate['ok'] and audit['approved'] and final['approved'],
            'review':audit,'final_decision':final,'revision_count':int('docs_revise' in results),
            'retrieval_diagnostics':self.diagnostics,'encoder':self.encoder,
            'task_skill':{'name':self.skill['name'],'sha256':self.skill['sha256']}}

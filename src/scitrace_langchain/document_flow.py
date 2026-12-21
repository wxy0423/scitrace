"""Document contracts and immutable data for the LangGraph task graph."""
from __future__ import annotations

import time

from .gate import check_answer
from .citations import bind_answer_quotes
from .qa_context import overview_context
from .retrieval import RetrievalConfig, Retriever
from .store import Store

LEADER='research_leader'
EVIDENCE='literature_ideation_agent'
ANALYST='experiment_agent'
WRITER='writer_agent'
AUDITOR='auditor_agent'
EVIDENCE_GAPS_LIMIT=5


class DocumentContractError(ValueError):
    """Report fixed field diagnostics without retaining rejected document text."""
    def __init__(self,code,field,message):
        self.code,self.field=code,field
        super().__init__(message)


def text_list(value,key,maximum=8,required=False):
    items=value.get(key)
    if not isinstance(items,list) or len(items)>maximum or (required and not items) or any(not isinstance(s,str) or not s.strip() or len(s)>2000 for s in items):
        raise DocumentContractError('document_list_contract',key,'Invalid document task list: '+key)
    return items


def audit_decision(value,maximum=8):
    """Read a bounded audit decision without discarding completed work.

    A reply that claims approval while listing findings is contradictory. The
    safe direction is a recorded rejection: keep the findings, set approved to
    false and let the run finish as unpublished instead of failing the handoff
    and losing a finished answer or matrix. Missing or non-boolean decisions
    and malformed finding lists remain contract errors.
    """
    if type(value.get('approved')) is not bool:
        raise DocumentContractError('audit_decision_contract','approved','Auditor must explicitly approve or reject')
    findings=text_list(value,'findings',maximum)
    if value['approved'] and findings:
        value['approved']=False
        value['downgraded']=True
    return value['approved'],findings


class DocumentFlow:
    def __init__(self,packet,state):
        self.state=state
        self.config=RetrievalConfig(**packet['config'])
        self.question=packet['question']
        self.store=Store(packet['store_root']);self.snapshot=packet['snapshot_id']
        retriever=Retriever(self.store)
        pool,self.encoder=retriever.search(packet['snapshot_id'],self.question,
            RetrievalConfig(**{**self.config.to_dict(),'top_k':min(20,self.config.top_k*3)}))
        overview=overview_context(self.store,self.snapshot,self.question)
        self.overview_scope=None
        self.max_selected,self.max_claims=self.config.top_k,3
        if overview:
            pool,catalog,self.overview_scope=overview
            self.max_selected,self.max_claims=len(pool),8
            self.encoder={**self.encoder,'document_scope':self.overview_scope}
        self.candidates={c['id']:c for c in pool}
        self.diagnostics=[]
        for method in ('bm25','dense','hybrid'):
            started=time.perf_counter()
            found,_=retriever.search(packet['snapshot_id'],self.question,
                RetrievalConfig(**{**self.config.to_dict(),'method':method}))
            self.diagnostics.append({'method':method,'chunk_ids':[c['id'] for c in found],
                'count':len(found),'retrieval_ms':round((time.perf_counter()-started)*1000,3)})
        common={'question':self.question,'snapshot_id':packet['snapshot_id'],'completion_transport':'object-result-v1'}
        if overview:common.update(source_catalog=catalog,document_scope=self.overview_scope,
            machine_inventory={'total_documents':self.overview_scope['total_documents'],
                'reading_scope_counts':self.overview_scope['reading_scope_counts'],
                'scope':'Computed from this immutable imported catalog; displayed separately. Not clinical or topic classification evidence.'})
        compact=[{k:c[k] for k in ('id','source','heading','text','start_line','end_line')} for c in pool]
        self.payloads={
            EVIDENCE:{**common,'candidate_chunks':compact,'max_selected':self.max_selected},
            ANALYST:{**common,'measured_retrieval':self.diagnostics,'candidate_chunks':compact,
                     'scope':'No gold labels: overlap, latency and scores are not answer accuracy.'},
            WRITER:{**common,'evidence_source':'Selected original chunks arrive in trusted application handoffs after Evidence completes.'},
            AUDITOR:{**common,'evidence_source':'Selected original chunks arrive in trusted application handoffs after Evidence completes.'},
        }
        self.contracts={
            EVIDENCE:'{"selected_ids":["0 to '+str(self.max_selected)+' relevant IDs from candidate_chunks"],"gaps":["0 to '+str(EVIDENCE_GAPS_LIMIT)+' missing facts"]}. Both fields are required arrays of strings; selected_ids must be unique original candidate IDs. Do not replace IDs with source names, quotes or objects. Each gap is at most 2000 characters. No separate evidence digest is required.',
            ANALYST:'{"observations":["at most 8 concise observations interpreting actual measured lists/latencies and the supplied candidate_chunks"],"limitations":["at most 8 caveats; no gold labels, cannot claim accuracy"]}. The original texts underlying the ranks are already supplied: read them before requesting Evidence to resend them. A quantitative detail may only be described as reported by the text, never verified experimentally.',
            WRITER:'{"abstain":bool,"claims":[{"text":"concise answer in question language","citations":[{"chunk_id":"an Evidence-selected ID","quote":"verbatim passage, >=8 chars"}]}]}. Use only Evidence-selected IDs. Preserve conditions/numbers/units. Maximum '+str(self.max_claims)+' concise claims. If unsupported abstain with claims=[]. On docs_revise address the previous audit findings. Copy source punctuation exactly. The application may bind a unique punctuation-equivalent span to its exact original text; binding is not semantic verification and cannot repair changed numbers or operators.',
            AUDITOR:'{"approved":bool,"findings":["specific unsupported claim or incorrect condition/unit; empty if approved"]}. Independently check the latest Writer result (docs_revise if present, otherwise docs_answer) against Evidence-selected original passages and the question. Reject irrelevant/unsupported answers or invented quotes. The application_gate must also pass. Honest abstention for absent evidence is allowed. On docs_rereview review the revision, not the old draft.',
        }
        if overview:
            self.contracts[EVIDENCE]+=' This is a whole-document overview: select at least one candidate per source_catalog entry, including title/metadata and available abstract text. Do not claim imported metadata is absent merely because an abstract omits it. Report missing abstracts/full text separately. Prefer selecting all bounded candidates.'
            self.contracts[WRITER]+=' Cover the represented sources, grouping metadata-only papers when useful. For metadata_only describe only bibliographic/topic information, never invent methods or results. Title/author/year metadata is not the same as full text. Prefer 4–6 concise claims: group related metadata-only titles and spend detail on available abstracts. Copy exact passages sufficient to support ALL substantive details of each claim, not just its first sentence. Keep the claim narrower if supporting quotes would become too long. Do not weaken conditions or remove needed numeric evidence merely to shorten output. Output only the completion tool call, without a duplicate prose answer.'
            self.contracts[AUDITOR]+=' Check all represented documents against the source catalog and reading scope. Report only actionable errors or missing coverage, not a full restatement of the summary. Do not require methods/results when only metadata was provided.'
            excerpt_rule=(' source_catalog.has_more_text=true means additional original document text exists outside this bounded selection. '
                'NEVER claim such a document is empty, contains only headings, or lacks a section merely because it is absent '
                'from selected excerpts. Say the selected excerpts do not establish that detail. Prefer substantive content '
                'already supplied over global absence claims. Do not call candidate excerpts the complete document.')
            self.contracts[WRITER]+=excerpt_rule
            self.contracts[AUDITOR]+=excerpt_rule
            scope_rule=(' The application separately renders document_scope, uncovered_sources and reading-scope limitations from its trusted catalog. '
                'Do NOT add a claim about selected-chunk counts, missing coverage or the reading process: no source quotation can prove this run metadata. '
                'Keep claims about document CONTENT only. If a draft has a process/coverage claim with an unrelated citation, remove that claim on revision; '
                'do not attach a different unrelated quote or leave an uncited claim. Auditor must not request an uncited claim, which violates the answer contract.')
            self.contracts[WRITER]+=scope_rule
            self.contracts[AUDITOR]+=scope_rule
            numeric_rule=(' The interface separately displays machine_inventory document counts. Do not restate numeric inventory totals or invent topic-group counts in claim prose: they are derived counts, not numbers in a paper quote. '
                'For a publication year, cite source_catalog.metadata_citations.year in addition to the abstract supporting the content, or omit the unnecessary year. '
                'Every numeric fact, including digits next to Chinese words (e.g. 12周), needs its own supporting quoted passage. '
                'All supplied metadata citation templates remain subject to Evidence selection; never cite an unselected ID.')
            self.contracts[WRITER]+=numeric_rule
            self.contracts[AUDITOR]+=' Machine inventory counts are already computed by the application, so do not request the Evidence model to recount them. Year citation templates are in source_catalog. Request only genuinely missing, narrowly scoped facts, at most three cited passages; leave broader questions unresolved.'
        self.state['encoder']=self.encoder

    def evidence(self,results):
        return [self.candidates[i] for i in results['docs_evidence']['selected_ids']]

    def context_for(self,role,task,results):
        upstream=dict(results);bindings={}
        for stage in ('docs_answer','docs_writer_update','docs_revise'):
            if stage in upstream:
                upstream[stage],bindings[stage]=bind_answer_quotes(upstream[stage],self.evidence(results))
        context={'upstream_results':upstream,'contract':self.contracts.get(role,''),'quote_bindings':bindings}
        if task=='docs_evidence':
            # The live tool and request projection consume the same schema.
            # Keep model-visible bounds aligned with validate(), never repair
            # a rejected result by dropping IDs or fabricating missing fields.
            context['result_schema']={'type':'object','properties':{
                'selected_ids':{'type':'array','maxItems':self.max_selected,'uniqueItems':True,
                    'items':{'type':'string','enum':list(self.candidates)}},
                'gaps':{'type':'array','maxItems':EVIDENCE_GAPS_LIMIT,
                    'items':{'type':'string','minLength':1,'maxLength':2000}}},
                'required':['selected_ids','gaps']}
        if task=='docs_benchmark':
            context['result_schema']={'type':'object','properties':{
                field:{'type':'array','minItems':int(field=='limitations'),'maxItems':8,
                    'items':{'type':'string','minLength':1,'maxLength':2000}}
                for field in ('observations','limitations')},'required':['observations','limitations']}
            context['contract']+=' Both fields are required arrays of plain strings, never objects. Include at least one limitation; empty observations are allowed when no measured comparison is useful.'
        if task in {'docs_review','docs_rereview'}:
            context['contract']+=' If approved=true, findings MUST be []; no ceremonial "no issues" item. If you need further evidence, set approved=false. The latest revision supersedes the old answer.'
            context['result_schema']={'type':'object','properties':{'approved':{'type':'boolean'},
                'findings':{'type':'array','maxItems':8,'items':{'type':'string','minLength':1,'maxLength':2000}}},
                'required':['approved','findings'],'allOf':[{'if':{'properties':{'approved':{'const':True}}},
                    'then':{'properties':{'findings':{'maxItems':0}}}}]}
        if task in {'docs_answer','docs_revise'}:
            context['result_schema']={'type':'object','properties':{'abstain':{'type':'boolean'},
                'claims':{'type':'array','maxItems':self.max_claims,'items':{'type':'object','properties':{
                    'text':{'type':'string','minLength':1},'citations':{'type':'array','minItems':1,'items':{
                        'type':'object','properties':{'chunk_id':{'type':'string','enum':[c['id'] for c in self.evidence(results)]},
                            'quote':{'type':'string','minLength':8}},'required':['chunk_id','quote'],'additionalProperties':False}}},
                    'required':['text','citations'],'additionalProperties':False}}},'required':['abstain','claims'],
                'allOf':[{'if':{'properties':{'abstain':{'const':True}}},'then':{'properties':{'claims':{'maxItems':0}}}}]}
        return context

    def validate(self,task_id,value,results):
        if task_id=='docs_evidence':
            ids=text_list(value,'selected_ids',self.max_selected)
            text_list(value,'gaps',EVIDENCE_GAPS_LIMIT)
            if len(ids)!=len(set(ids)) or any(i not in self.candidates for i in ids):
                raise DocumentContractError('document_foreign_or_duplicate_ids','selected_ids',
                    'Evidence result contains foreign or duplicate IDs')
            if self.overview_scope and {c['source'] for c in self.candidates.values()}-{self.candidates[i]['source'] for i in ids}:
                raise DocumentContractError('document_overview_coverage','selected_ids','Overview selection must cover every bounded source catalog entry')
            self.state['evidence']=[self.candidates[i] for i in ids]
        elif task_id=='docs_benchmark':
            text_list(value,'observations',8)
            text_list(value,'limitations',8,required=True)
        elif task_id in {'docs_answer','docs_revise'}:
            # Invalid citations remain a reviewable proposal; no publication yet.
            if type(value.get('abstain')) is not bool or not isinstance(value.get('claims'),list) or len(value['claims'])>self.max_claims:
                raise ValueError('Writer result must contain a bounded answer contract')
            bound,bindings=bind_answer_quotes(value,self.evidence(results))
            self.state['proposed_answer']=bound
            self.state['quote_bindings']=bindings
            return {'application_gate':check_answer(bound,self.evidence(results)),'quote_bindings':bindings}
        elif task_id in {'docs_review','docs_rereview'}:
            approved,_=audit_decision(value,8)
            answer=results.get('docs_revise',results.get('docs_answer'))
            if approved and not check_answer(bind_answer_quotes(answer,self.evidence(results))[0],self.evidence(results))['ok']:
                raise ValueError('Auditor cannot override a failed deterministic gate')

    def finish(self,team,final):
        results=team.ledger.results
        answer,bindings=bind_answer_quotes(results.get('docs_revise',results['docs_answer']),self.evidence(results))
        review=results.get('docs_rereview',results['docs_review'])
        evidence=self.evidence(results)
        gate=check_answer(answer,evidence)
        return {'evidence':evidence,'proposed_answer':answer,'quote_bindings':bindings,
            'approved':gate['ok'] and review['approved'] and final['approved'],
            'review':review,'final_decision':final,'revision_count':int('docs_revise' in results),
            'retrieval_diagnostics':self.diagnostics,'encoder':self.encoder}

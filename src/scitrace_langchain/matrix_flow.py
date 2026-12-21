"""Evidence matrices run through the existing eight-task StateGraph policy."""
from __future__ import annotations

from .investigation import InvestigationFlow,CANDIDATE_CHAR_LIMIT
from .matrix import fields_checked,validate_matrix
from .document_flow import audit_decision, text_list


class MatrixFlow(InvestigationFlow):
    def __init__(self,packet,state):
        super().__init__(packet,state)
        from .task_skills import load_skill
        self.skill=load_skill('evidence-matrix')
        self.fields=fields_checked(packet.get('matrix_fields'))
        self.sources=self.catalog
        if not 1<=len(self.sources)<=6:raise ValueError('每次矩阵选择 1–6 份文献，请先建立较小的独立参考版本')
        # Include per-document passages so a broad question cannot silently omit a row.
        chunks=self.store.snapshot(self.snapshot)[1]
        for source in self.sources:
            for c in [c for c in chunks if c['source']==source][:2]:
                if c['id'] not in self.candidates and sum(len(x['text']) for x in self.candidates.values())+len(c['text'])<=CANDIDATE_CHAR_LIMIT:
                    self.candidates[c['id']]=c
        for payload in self.payloads.values():
            payload.update(matrix_fields=self.fields,matrix_sources=self.sources,skill=self.skill,
                scope='Extract only supplied passages. not_found means not found in supplied passages, not absent from the entire paper.')
        schema='{"summary":"scope and limitations","rows":[{"source":"exact requested source","cells":[{"field_id":"requested ID","status":"extracted|not_found|conflict","value":"source-supported text, empty for not_found","citations":[{"chunk_id":"ID from this same source","quote":"exact original quote >=8 chars"}]}]}]}'
        self.task_contracts.update({
            'docs_benchmark':'{"observations":["up to 8 extraction coverage or protocol issues"],"limitations":["at least 1 caveat"]}. Inspect requested fields and original passages per source. Do not invent missing experimental settings.',
            'docs_challenge':'{"checks":["up to 6 potential cross-document confusions or missing conditions"],"conflicts":[]}. Independently check risk of mixing studies, splits, metrics and reading scopes. Do not assert a conflict without evidence.',
            'docs_answer':schema+' Every source must appear exactly once; every field exactly once. Use ONLY selected original passages. All extracted values require quotes from the row source. Do not rank performance across incompatible protocols.',
            'docs_revise':schema+' Fix rejecting audit findings. Preserve source/field coverage and unknown cells.',
            'docs_review':'{"approved":bool,"findings":["remaining issue"]}. Audit the matrix against selected originals. Check values, units, scope, row attribution and missing information. A failed application_gate cannot be approved.',
            'docs_rereview':'{"approved":bool,"findings":["remaining issue"]}. Audit docs_revise against originals and application_gate, not the previous matrix.'})
        for task in ('docs_evidence','docs_synthesis'):
            self.task_contracts[task]+=' Prefer coverage across every requested source with candidate passages. Preserve document attribution and identify fields that need more original text.'

    def context_for(self,role,task_id,results):
        context=super().context_for(role,task_id,results)
        if task_id=='docs_benchmark':context['candidate_chunks']=[self.compact(c) for c in self.candidates.values()]
        return context

    def validate(self,task_id,value,results):
        if task_id in ('docs_answer','docs_revise'):
            gate=validate_matrix(value,self.fields,self.sources,self.evidence(results))
            self.state['matrix']=value
            return {'application_gate':gate}
        if task_id in ('docs_review','docs_rereview'):
            approved,_=audit_decision(value,8)
            matrix=results.get('docs_revise',results.get('docs_answer'))
            if approved and not validate_matrix(matrix,self.fields,self.sources,self.evidence(results))['ok']:
                raise ValueError('Auditor cannot override matrix gate or unresolved findings')
            return
        return super().validate(task_id,value,results)

    def finish(self,team,final):
        results=team.ledger.results;value=results.get('docs_revise',results['docs_answer']);audit=results.get('docs_rereview',results['docs_review'])
        gate=validate_matrix(value,self.fields,self.sources,self.evidence(results))
        return {'matrix':value,'matrix_fields':self.fields,'matrix_sources':self.sources,
            'evidence':self.evidence(results),'proposed_answer':{'abstain':True,'claims':[]},
            'approved':gate['ok'] and audit['approved'] and final['approved'],'review':audit,'final_decision':final,
            'revision_count':int('docs_revise' in results),'retrieval_diagnostics':self.diagnostics,'encoder':self.encoder,
            'task_skill':{'name':self.skill['name'],'sha256':self.skill['sha256']}}

"""Bounded, multi-hop document investigations on the LangGraph scheduler.

Models choose subquestions and one follow-up search batch. Trusted local code
executes those searches against the same immutable snapshot; no generated code,
network search, or model-supplied document text is executed or accepted.
"""
from __future__ import annotations

from collections import defaultdict
import copy
import time

from .document_flow import LEADER, EVIDENCE, ANALYST, WRITER, AUDITOR, audit_decision, text_list
from .gate import check_answer
from .retrieval import RetrievalConfig, Retriever
from .store import Store

TASK_TYPES = {"qa": "简短问答", "research": "跨文档调研", "implementation": "实施方案", "article_review":"文章审校","evidence_matrix":"文献证据矩阵","literature_discovery":"文献联想检索"}
CANDIDATE_CHAR_LIMIT = 32000
SECTIONS = {
    "research": ("核心结论", "依据与比较", "适用条件与风险", "待核实问题"),
    "implementation": ("目标与前提", "实施步骤", "验证与回退", "风险与待确认"),
    "article_review":("审校概况","表达与结构","证据与引用","修改建议"),
    "evidence_matrix":("提取概况","证据矩阵","限制"),
}
INVESTIGATION_DAG = {
    "docs_scope": (ANALYST, ()),
    "docs_evidence": (EVIDENCE, ("docs_scope",)),
    "docs_benchmark": (ANALYST, ("docs_scope",)),
    "docs_challenge": (AUDITOR, ("docs_scope",)),
    "docs_followup": (EVIDENCE, ("docs_evidence", "docs_benchmark", "docs_challenge")),
    "docs_synthesis": (EVIDENCE, ("docs_followup",)),
    "docs_answer": (WRITER, ("docs_synthesis", "docs_benchmark", "docs_challenge")),
    "docs_review": (AUDITOR, ("docs_answer",)),
}


def validate_report(answer, report, evidence):
    """Parent/replay checks in addition to the shared citation gate.

    These are structural/quotation checks. Semantic support and whether the
    decomposition is complete still require independent review and evaluation.
    """
    errors = list(check_answer(answer, evidence)["errors"])
    if not isinstance(answer, dict) or not isinstance(answer.get("claims"), list):
        return {"ok": False, "errors": errors}
    if not isinstance(report, dict) or not isinstance(report.get("task_type"),str) or report.get("task_type") not in SECTIONS:
        return {"ok": False, "errors": [*errors, {"code": "invalid_report"}]}
    facets = report.get("subquestions")
    coverage = report.get("coverage")
    if (not isinstance(facets, list) or not 1 <= len(facets) <= 4 or
            any(not isinstance(f, dict) or not isinstance(f.get("id"), str) or
                not isinstance(f.get("question"), str) or not 1 <= len(f["question"].strip()) <= 500 for f in facets)):
        return {"ok": False, "errors": [*errors, {"code": "invalid_subquestions"}]}
    ids = {f["id"] for f in facets}
    by_id = {c["id"]: c for c in evidence}
    if len(ids) != len(facets) or not isinstance(coverage, list) or len(coverage) != len(facets):
        return {"ok": False, "errors": [*errors, {"code": "invalid_coverage"}]}
    seen, unresolved = set(), set()
    for item in coverage:
        if not isinstance(item, dict):
            errors.append({"code": "invalid_coverage"})
            continue
        facet = item.get("facet_id")
        chunks = item.get("evidence_ids")
        status = item.get("status")
        if (not isinstance(facet, str) or facet not in ids or facet in seen or
                not isinstance(status,str) or status not in {"supported", "partial", "missing"} or not isinstance(chunks, list) or
                any(not isinstance(i, str) or i not in by_id for i in chunks) or
                len(chunks) != len(set(chunks)) or (status == "supported" and not chunks) or
                (status == "missing" and chunks)):
            errors.append({"code": "invalid_coverage"})
        if isinstance(facet, str):
            seen.add(facet)
            if status != "supported":
                unresolved.add(facet)
    if seen != ids:
        errors.append({"code": "missing_facet_coverage"})
    if errors:
        return {"ok":False,"errors":errors}
    if (not isinstance(report.get('title'),str) or not 1 <= len(report['title'].strip()) <= 200):
        errors.append({'code':'invalid_report_title'})
    for key,maximum in (('gaps',5),('checks',6)):
        value=report.get(key)
        if (not isinstance(value,list) or len(value)>maximum or
                any(not isinstance(item,str) or not 1 <= len(item.strip()) <= 2000 for item in value)):
            errors.append({'code':'invalid_report_'+key})
    followups=report.get('followup_queries')
    if (not isinstance(followups,list) or len(followups)>3 or
            any(not isinstance(q,dict) or not isinstance(q.get('facet_id'),str) or q['facet_id'] not in ids or
                not isinstance(q.get('query'),str) or not 1 <= len(q['query'].strip()) <= 500 for q in followups)):
        errors.append({'code':'invalid_report_followup'})
    trace=report.get('search_trace')
    if (not isinstance(trace,list) or len(trace)>22 or
            any(not isinstance(row,dict) or not isinstance(row.get('query'),str) or
                not isinstance(row.get('method'),str) or row['method'] not in {'bm25','dense','hybrid'} or
                not isinstance(row.get('phase'),str) or row['phase'] not in {'initial','planned','followup'} or
                not isinstance(row.get('chunk_ids'),list) or any(not isinstance(i,str) for i in row['chunk_ids'])
                for row in trace)):
        errors.append({'code':'invalid_report_search_trace'})
    declared = answer.get("unresolved_facets")
    if (not isinstance(declared, list) or any(not isinstance(i, str) for i in declared) or
            set(declared) != unresolved or len(declared) != len(set(declared))):
        errors.append({"code": "hidden_evidence_gap"})
    for claim in answer.get("claims", []):
        if not isinstance(claim, dict):
            continue
        refs = claim.get("facet_ids")
        if (claim.get("section") not in SECTIONS[report["task_type"]] or
                not isinstance(claim.get("kind"),str) or claim.get("kind") not in {"fact", "recommendation"} or
                not isinstance(refs, list) or not refs or
                any(not isinstance(i, str) or i not in ids for i in refs)):
            errors.append({"code": "invalid_report_claim"})
        elif any(next(c['status'] for c in coverage if c['facet_id']==i)=='missing' for i in refs):
            errors.append({"code":"claim_for_missing_facet"})
    if not by_id and not answer.get("abstain"):
        errors.append({"code": "answer_without_evidence"})
    conflicts = report.get("conflicts", [])
    if not isinstance(conflicts, list) or len(conflicts) > 4:
        errors.append({"code": "invalid_conflicts"})
    else:
        for conflict in conflicts:
            if (not isinstance(conflict, dict) or not isinstance(conflict.get("description"), str) or
                    not isinstance(conflict.get("citations"), list) or len(conflict["citations"]) != 2):
                errors.append({"code": "invalid_conflict"})
                continue
            checked = check_answer({"abstain": False, "claims": [
                {"text": "Potential document conflict", "citations": conflict["citations"]}]}, evidence)
            if not checked["ok"]:
                errors.append({"code": "unsupported_conflict"})
    return {"ok": not errors, "errors": errors,
            "scope": "Report structure, explicit evidence gaps and exact quotations; not semantic correctness"}


class InvestigationFlow:
    dag = INVESTIGATION_DAG

    def __init__(self, packet, state):
        self.state, self.question = state, packet["question"]
        self.task_type = packet["task_type"]
        if self.task_type not in SECTIONS:
            raise ValueError("Unsupported investigation task")
        self.config = RetrievalConfig(**packet["config"])
        self.store = Store(packet["store_root"])
        self.retriever = Retriever(self.store)
        self.snapshot = packet["snapshot_id"]
        manifest = self.store.snapshot(self.snapshot)[0] if self.snapshot else {'documents':[]}
        self.catalog = [d["source"] for d in manifest["documents"]]
        self.candidates, self.diagnostics, self.search_trace = {}, [], []
        self.encoder = None
        self.max_selected = min(12, max(5, self.config.top_k * 2))
        self.search_batch([self.question], phase="initial", compare=False)
        common = {"question": self.question, "snapshot_id": self.snapshot, "task_type": self.task_type,
                  "document_catalog": self.catalog,
                  "scope": "Only the supplied snapshot. No external search or invented commands/results."}
        self.payloads = {role: dict(common) for role in (EVIDENCE, ANALYST, WRITER, AUDITOR)}
        if any(source.startswith('papers/') for source in self.catalog):
            from .task_skills import load_skill
            skill=load_skill('literature-discovery')
            for payload in self.payloads.values():payload['literature_skill']=skill
        self.contracts = {role: "Read task_context.contract for the currently assigned task; use only its trusted inputs."
                          for role in self.payloads}
        self.task_contracts = {
            "docs_scope": '{"title":"short report title","subquestions":[{"id":"q1","question":"a specific retrieval subquestion"}]}. Decompose the user request into 1–4 distinct subquestions. Use document catalog vocabulary. For implementation include prerequisites, rollout, verification and rollback as appropriate; do not invent document contents.',
            "docs_evidence": self.selection_contract(),
            "docs_benchmark": '{"observations":["at most 8 observations from measured_retrieval"],"limitations":["at least 1, at most 8 caveats"]}. Compare actual retrieval lists and identify weak coverage. Scores/overlap/latency without labels are NOT accuracy. Do not infer facts from titles alone.',
            "docs_challenge": '{"checks":["at most 6 missing conditions, assumptions or verification questions"],"conflicts":[{"description":"potential incompatibility; do not resolve without support","citations":[{"chunk_id":"id","quote":"exact passage >=8 chars"},{"chunk_id":"id","quote":"exact passage >=8 chars"}]}]}. Independently inspect original candidates for contradictory versions/conditions. At most 4 conflicts; empty if none evidenced. checks are questions, not established facts.',
            "docs_followup": '{"queries":[{"facet_id":"q1","query":"targeted missing-fact search"}]}. Review evidence gaps, diagnostic limitations and independent challenge. Choose 0–3 targeted follow-up queries. Trusted application code executes them locally once; do not claim to have seen their results yet. Empty if sufficient.',
            "docs_synthesis": self.selection_contract() + ' Re-evaluate the expanded candidates after follow-up. Keep both cited sides of every conflict in selected_ids. Do not mark missing information supported merely because search returned something.',
            "docs_answer": self.writer_contract(),
            "docs_revise": self.writer_contract() + ' Address the latest rejecting audit; preserve unresolved facets honestly.',
            "docs_review": '{"approved":bool,"findings":["specific issue; empty only if approved"]}. Independently check EVERY claim against original quotes, question and coverage matrix; reject wrong conditions, unsupported recommendations/commands, omissions and false completeness. Check the application_gate; cannot override failure. Honest partial answers/abstention with explicit gaps may be approved.',
            "docs_rereview": '{"approved":bool,"findings":["remaining specific issue; empty only if approved"]}. Review docs_revise, not the old answer; apply the same evidence, scope, coverage and application_gate checks.',
        }

    def selection_contract(self):
        return ('{"selected_ids":["at most '+str(self.max_selected)+' candidate IDs"],"gaps":["at most 5 missing facts"],'
                '"coverage":[{"facet_id":"q1","status":"supported|partial|missing","evidence_ids":["selected IDs"]}]}. '
                'Include each planned subquestion exactly once. supported requires evidence; missing has no evidence. '
                'Use partial for incomplete support. Every evidence_id must also occur in selected_ids.')

    def writer_contract(self):
        return ('{"abstain":bool,"unresolved_facets":["EXACTLY all partial/missing facet IDs"],"claims":['
                '{"section":"one of '+" / ".join(SECTIONS[self.task_type])+'","kind":"fact|recommendation",'
                '"facet_ids":["q1"],"text":"concise text in user language",'
                '"citations":[{"chunk_id":"selected ID","quote":"verbatim support >=8 chars"}]}]}. '
                'At most 8 claims, only selected evidence. Distinguish your recommendations from documented facts. '
                'Never invent commands, measurements, compatibility, rollback steps or guarantees. '
                'If unsupported abstain=true with claims=[]. All sections are optional when evidence is absent; expose gaps instead of filling them.')

    def search_batch(self, queries, *, phase, compare=True):
        # RRF here only merges bounded query results; it is not a quality metric.
        scores, found_by_id = defaultdict(float), {}
        if not self.snapshot:return {'phase':phase,'queries':len(queries),'retrieval_calls':0,'candidate_count':0,'external_requests':0}
        methods = ("bm25", "dense", "hybrid") if compare and self.config.method != 'auto' else (self.config.method,)
        for query in queries:
            for method in methods:
                started = time.perf_counter()
                found, self.encoder = self.retriever.search(self.snapshot, query, RetrievalConfig(
                    **{**self.config.to_dict(), "method": method, "top_k": min(20, max(5, self.config.top_k))}))
                row = {"phase": phase, "query": query, "method": self.encoder['retrieval_decision']['method'],
                       "retrieval_decision":self.encoder['retrieval_decision'],
                       "chunk_ids": [c["id"] for c in found], "count": len(found),
                       "retrieval_ms": round((time.perf_counter()-started)*1000, 3)}
                self.search_trace.append(row)
                self.diagnostics.append(row)
                for rank, chunk in enumerate(found):
                    found_by_id[chunk["id"]] = chunk
                    scores[chunk["id"]] += 1 / (60 + rank + 1)
        # Preserve old evidence IDs across expansion; all pools stay bounded.
        newly_admitted=[]
        current_chars=sum(len(c['text']) for c in self.candidates.values())
        for ident in sorted(scores, key=lambda i: (-scores[i], i)):
            if ident in self.candidates or (len(self.candidates) < 48 and
                    current_chars+len(found_by_id[ident]['text']) <= CANDIDATE_CHAR_LIMIT):
                if ident not in self.candidates:
                    newly_admitted.append(ident)
                    current_chars+=len(found_by_id[ident]['text'])
                self.candidates[ident] = found_by_id[ident]
        for row in self.search_trace:
            if row['phase']==phase:
                row['admitted_chunk_ids']=[i for i in row['chunk_ids'] if i in self.candidates]
                row['omitted_chunk_ids']=[i for i in row['chunk_ids'] if i not in self.candidates]
        return {"phase": phase, "queries": len(queries), "retrieval_calls": len(queries)*len(methods),
                "candidate_count": len(self.candidates),"candidate_characters":current_chars,
                "candidate_character_limit":CANDIDATE_CHAR_LIMIT,"new_candidate_ids":newly_admitted, "external_requests": 0}

    def evidence(self, results):
        selection = results.get("docs_synthesis", results.get("docs_evidence", {}))
        return [self.candidates[i] for i in selection.get("selected_ids", [])]

    def context_for(self, role, task_id, results):
        if role == LEADER:
            return {"task_type": self.task_type, "scope_completed": "docs_scope" in results,
                    "unresolved_facets": self.state.get("proposed_answer", {}).get("unresolved_facets", [])}
        dependencies = {
            "docs_evidence": ("docs_scope",), "docs_benchmark": ("docs_scope",), "docs_challenge": ("docs_scope",),
            "docs_followup": ("docs_scope", "docs_evidence", "docs_benchmark", "docs_challenge"),
            "docs_synthesis": ("docs_scope", "docs_evidence", "docs_followup", "docs_challenge"),
            "docs_answer": ("docs_scope", "docs_synthesis", "docs_benchmark", "docs_challenge"),
            "docs_review": ("docs_scope", "docs_synthesis", "docs_challenge", "docs_answer"),
            "docs_revise": ("docs_scope", "docs_synthesis", "docs_challenge", "docs_answer", "docs_review"),
            "docs_rereview": ("docs_scope", "docs_synthesis", "docs_challenge", "docs_revise"),
        }
        context = {"contract": self.task_contracts.get(task_id, "Wait for your assigned task."),
                   "candidate_limits":{"chunks":48,"characters":CANDIDATE_CHAR_LIMIT,
                       "note":"Only admitted whole passages are supplied. Retrieval hits outside this pool have not been read."},
                   "upstream_results": {k: results[k] for k in dependencies.get(task_id, ()) if k in results}}
        def obj(properties):
            return {'type': 'object', 'properties': properties, 'required': list(properties), 'additionalProperties': False}
        def strings(maximum, *, choices=None, length=2000):
            item = {'type': 'string', 'minLength': 1, 'maxLength': length}
            if choices is not None: item['enum'] = list(choices)
            return {'type': 'array', 'maxItems': maximum, 'items': item}
        facets = [f['id'] for f in results.get('docs_scope', {}).get('subquestions', [])]
        candidate_ids = list(self.candidates)
        citation = obj({'chunk_id': {'type': 'string', 'enum': candidate_ids},
            'quote': {'type': 'string', 'minLength': 8, 'maxLength': 1500}})
        if task_id == 'docs_scope':
            context['result_schema'] = obj({'title': {'type': 'string', 'minLength': 1, 'maxLength': 200},
                'subquestions': {'type': 'array', 'minItems': 1, 'maxItems': 4, 'items': obj({
                    'id': {'type': 'string', 'enum': ['q1', 'q2', 'q3', 'q4']},
                    'question': {'type': 'string', 'minLength': 1, 'maxLength': 500}})}})
        elif task_id in {'docs_evidence', 'docs_synthesis'}:
            coverage = obj({'facet_id': {'type': 'string', 'enum': facets},
                'status': {'type': 'string', 'enum': ['supported', 'partial', 'missing']},
                'evidence_ids': strings(self.max_selected, choices=candidate_ids)})
            context['result_schema'] = obj({'selected_ids': strings(self.max_selected, choices=candidate_ids),
                'gaps': strings(5), 'coverage': {'type': 'array', 'minItems': len(facets),
                    'maxItems': len(facets), 'items': coverage}})
        elif task_id == 'docs_benchmark':
            context['result_schema'] = obj({'observations': strings(8),
                'limitations': {**strings(8), 'minItems': 1}})
        elif task_id == 'docs_challenge':
            conflict = obj({'description': {'type': 'string', 'minLength': 1, 'maxLength': 2000},
                'citations': {'type': 'array', 'minItems': 2, 'maxItems': 2, 'items': citation}})
            context['result_schema'] = obj({'checks': strings(6),
                'conflicts': {'type': 'array', 'maxItems': 4, 'items': conflict}})
        elif task_id in {'docs_answer', 'docs_revise'} and self.task_type in {'research', 'implementation'}:
            selected = [c['id'] for c in self.evidence(results)]
            reference = obj({'chunk_id': {'type': 'string', 'enum': selected},
                'quote': {'type': 'string', 'minLength': 8, 'maxLength': 1500}})
            claim = obj({'section': {'type': 'string', 'enum': list(SECTIONS[self.task_type])},
                'kind': {'type': 'string', 'enum': ['fact', 'recommendation']},
                'facet_ids': {**strings(4, choices=facets), 'minItems': 1},
                'text': {'type': 'string', 'minLength': 1, 'maxLength': 2000},
                'citations': {'type': 'array', 'minItems': 1, 'maxItems': 3, 'items': reference}})
            context['result_schema'] = obj({'abstain': {'type': 'boolean'},
                'unresolved_facets': strings(4, choices=facets),
                'claims': {'type': 'array', 'maxItems': 8, 'items': claim}})
        elif task_id in {'docs_review', 'docs_rereview'}:
            context['result_schema'] = obj({'approved': {'type': 'boolean'}, 'findings': strings(8)})
        if task_id in {"docs_evidence", "docs_challenge", "docs_synthesis"}:
            context["candidate_chunks"] = [self.compact(c) for c in self.candidates.values()]
        if task_id == "docs_benchmark":
            context["measured_retrieval"] = copy.deepcopy(self.diagnostics)
        if task_id == "docs_followup":
            facet_ids = [f['id'] for f in results['docs_scope']['subquestions']]
            context['result_schema'] = {'type': 'object', 'properties': {
                'queries': {'type': 'array', 'maxItems': 3, 'items': {
                    'type': 'object', 'properties': {
                        'facet_id': {'type': 'string', 'enum': facet_ids},
                        'query': {'type': 'string', 'minLength': 1, 'maxLength': 500}},
                    'required': ['facet_id', 'query'], 'additionalProperties': False}}},
                'required': ['queries'], 'additionalProperties': False}
            context['contract'] += (' Return only queries. This task already requests the local follow-up batch. '
                'Do not include evidence_requests, reconciliation, a summary or application_validation. '
                'Every facet_id must refer to the planned question being searched; never reuse q1 for an unrelated facet.')
        if task_id in {"docs_answer", "docs_review", "docs_revise", "docs_rereview"}:
            context["selected_original_chunks"] = [self.compact(c) for c in self.evidence(results)]
        return context

    @staticmethod
    def compact(chunk):
        return {k: chunk[k] for k in ("id", "source", "heading", "text", "start_line", "end_line","origin","locations") if k in chunk}

    def report(self, results):
        return {"task_type": self.task_type, "title": results["docs_scope"]["title"],
                "subquestions": results["docs_scope"]["subquestions"],
                "coverage": results["docs_synthesis"]["coverage"],
                "gaps": results["docs_synthesis"]["gaps"],
                "checks": results["docs_challenge"]["checks"],
                "conflicts": results["docs_challenge"]["conflicts"],
                "followup_queries": results["docs_followup"]["queries"],
                "search_trace": copy.deepcopy(self.search_trace), "external_search": False,
                "candidate_limits":{"chunks":48,"characters":CANDIDATE_CHAR_LIMIT,
                    "selected_chunks":self.max_selected,"admitted_characters":sum(len(c['text']) for c in self.candidates.values())}}

    def validate(self, task_id, value, results):
        if task_id == "docs_scope":
            facets = value.get("subquestions")
            if (not isinstance(value.get("title"), str) or not value["title"].strip() or len(value["title"]) > 200 or
                    not isinstance(facets, list) or not 1 <= len(facets) <= 4):
                raise ValueError("Invalid bounded investigation plan")
            for i, facet in enumerate(facets, 1):
                if (not isinstance(facet, dict) or facet.get("id") != f"q{i}" or
                        not isinstance(facet.get("question"), str) or not 1 <= len(facet["question"].strip()) <= 500):
                    raise ValueError("Subquestions must use consecutive q1–q4 IDs and bounded text")
            return self.search_batch([f["question"] for f in facets], phase="planned")
        if task_id in {"docs_evidence", "docs_synthesis"}:
            ids = text_list(value, "selected_ids", self.max_selected)
            text_list(value, "gaps", 5)
            if len(ids) != len(set(ids)) or any(i not in self.candidates for i in ids):
                raise ValueError("Investigation selection has foreign or duplicate IDs")
            if task_id == "docs_synthesis":
                # The independent challenge already validated both sides of
                # every reported conflict. Keeping both in the final selection
                # is an application invariant, so add an omitted cited side
                # instead of discarding the whole run; the selection bound
                # still applies and report validation runs afterwards.
                cited = {c["chunk_id"] for conflict in results.get("docs_challenge", {}).get("conflicts", [])
                         for c in conflict.get("citations", []) if isinstance(c, dict)}
                missing = [i for i in sorted(cited - set(ids)) if i in self.candidates]
                if missing and len(ids) + len(missing) <= self.max_selected:
                    ids = ids + missing
                    value["selected_ids"] = ids
                    value["conflict_ids_added"] = missing
            report = {"task_type": self.task_type,"title":results['docs_scope']['title'],
                      "subquestions": results["docs_scope"]["subquestions"],
                      "coverage": value.get("coverage"),'gaps':value['gaps'],'checks':[],
                      'followup_queries':[],'search_trace':[]}
            coverage = report["coverage"]
            unresolved = [r.get("facet_id") for r in coverage if isinstance(r, dict) and r.get("status") != "supported"] if isinstance(coverage, list) else []
            checked = validate_report({"abstain": True, "claims": [], "unresolved_facets": unresolved}, report,
                                      [self.candidates[i] for i in ids])
            if not checked["ok"]:
                raise ValueError("Invalid facet coverage or evidence references")
            if task_id == "docs_synthesis":
                conflicts = results["docs_challenge"]["conflicts"]
                cited = {c["chunk_id"] for conflict in conflicts for c in conflict["citations"]}
                if not cited.issubset(ids):
                    raise ValueError("Final selection must preserve both sides of reported conflicts")
                self.state["evidence"] = [self.candidates[i] for i in ids]
        elif task_id == "docs_benchmark":
            text_list(value, "observations", 8)
            text_list(value, "limitations", 8, required=True)
        elif task_id == "docs_challenge":
            text_list(value, "checks", 6)
            conflicts = value.get("conflicts")
            if not isinstance(conflicts, list) or len(conflicts) > 4:
                raise ValueError("Invalid conflict list")
            for conflict in conflicts:
                if (not isinstance(conflict, dict) or not isinstance(conflict.get("description"), str) or
                        not 1 <= len(conflict["description"]) <= 2000 or
                        not isinstance(conflict.get("citations"), list) or len(conflict["citations"]) != 2 or
                        not check_answer({"abstain": False, "claims": [{"text": "Potential conflict",
                            "citations": conflict["citations"]}]}, list(self.candidates.values()))["ok"]):
                    raise ValueError("Conflict must cite two real original passages")
        elif task_id == "docs_followup":
            if set(value) != {'queries'}:
                raise ValueError('Follow-up must contain only its bounded queries')
            queries = value.get("queries")
            if not isinstance(queries, list) or len(queries) > 3:
                raise ValueError("Only one batch of up to three follow-up queries is allowed")
            facet_ids = {f["id"] for f in results["docs_scope"]["subquestions"]}
            for query in queries:
                if (not isinstance(query, dict) or query.get("facet_id") not in facet_ids or
                        not isinstance(query.get("query"), str) or not 1 <= len(query["query"].strip()) <= 500):
                    raise ValueError("Follow-up query must reference a planned facet")
            return self.search_batch([q["query"] for q in queries], phase="followup")
        elif task_id in {"docs_answer", "docs_revise"}:
            if type(value.get("abstain")) is not bool or not isinstance(value.get("claims"), list) or len(value["claims"]) > 8:
                raise ValueError("Invalid bounded report answer")
            self.state["proposed_answer"] = value
            return {"application_gate": validate_report(value, self.report(results), self.evidence(results))}
        elif task_id in {"docs_review", "docs_rereview"}:
            approved, _ = audit_decision(value, 8)
            answer = results.get("docs_revise", results.get("docs_answer"))
            if approved and not validate_report(answer, self.report(results), self.evidence(results))["ok"]:
                raise ValueError("Auditor cannot override report gaps, quotations or unresolved findings")
        else:
            raise ValueError("Unknown investigation task")

    def finish(self, team, final):
        results = team.ledger.results
        answer = results.get("docs_revise", results["docs_answer"])
        review = results.get("docs_rereview", results["docs_review"])
        report = self.report(results)
        gate = validate_report(answer, report, self.evidence(results))
        return {"evidence": self.evidence(results), "proposed_answer": answer,
                "approved": gate["ok"] and review["approved"] and final["approved"],
                "review": review, "final_decision": final, "report": report,
                "revision_count": int("docs_revise" in results),
                "retrieval_diagnostics": self.diagnostics, "encoder": self.encoder}

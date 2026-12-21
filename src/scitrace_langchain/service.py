from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
import platform
import time

import numpy
import sklearn

from .documents import digest, source_name
from .evaluation import PROTOCOL, compare, score_retrieval, summarize, validate_cases
from .gate import check_answer, extract_answer
from .citations import verify_team_quote_bindings
from .model import CompatibleModel, ProviderFailure
from .team_bridge import LangGraphBridge, TeamFailure
from .retrieval import RetrievalConfig, Retriever
from .routing import route, receipt


class Service:
    def __init__(self, store, model=None, team=None):
        self.store = store
        self.retriever = Retriever(store)
        self.model = model or CompatibleModel()
        self.team = team or LangGraphBridge(self.model.settings)

    def demo(self):
        folder = Path(__file__).parent / "demo"
        docs = [{"source": p.name, "text": p.read_text(encoding="utf-8")} for p in sorted((folder/"docs").glob("*.md"))]
        return self.store.ingest(docs)

    def demo_cases(self):
        path = Path(__file__).parent / "demo" / "questions.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def ask(self, snapshot_id, question, config=None, *, mode=None, progress=None, cancel_event=None, task_type="qa",manuscript_id=None,project_id=None,matrix_fields=None,planning_mode='template'):
        if snapshot_id:self.store.require_active_snapshot(snapshot_id)
        from .investigation import TASK_TYPES
        if mode is None:
            mode="auto" if self.model.settings.public()["configured"] else "extractive"
        decision=None
        if mode=="auto":
            decision=route(question,task_type)
            mode,task_type=decision["mode"],decision["task_type"]
        if task_type not in TASK_TYPES or task_type=="literature_discovery" or (task_type != "qa" and mode != "team"):
            raise ValueError("调研、审校与矩阵需要选择协作解答")
        if project_id:
            from .projects import Projects
            projects=Projects(self.store);projects.get(project_id)
            if snapshot_id and not projects.contains(project_id,snapshot_id,'snapshot'):raise ValueError('参考资料不属于当前项目，请先加入项目')
            if manuscript_id and not projects.contains(project_id,manuscript_id,'manuscript'):raise ValueError('原稿不属于当前项目')
        if mode not in {"extractive", "model", "team", "agent"}:
            raise ValueError("回答模式必须是 auto、extractive、model、agent 或 team")
        if mode == "team":
            if decision and decision.get("strategy")=="parallel_readers":
                from .panel import run as run_panel
                record=run_panel(self,snapshot_id,question,config or RetrievalConfig(),decision,project_id,progress,cancel_event)
            else:
                record=self._ask_team(snapshot_id, question, config or RetrievalConfig(), progress=progress,
                    cancel_event=cancel_event,task_type=task_type,manuscript_id=manuscript_id,project_id=project_id,
                    matrix_fields=matrix_fields,planning_mode=planning_mode,decision=decision)
            if project_id:projects.attach(project_id,record['id'],'answer')
            return record
        config = config or RetrievalConfig()
        started = time.perf_counter()
        evidence, encoder = self.retriever.search(snapshot_id, question, config)
        usage = {"model_calls": 0, "input_tokens": 0, "output_tokens": 0, "total_tokens": 0,
                 "usage_status": "no_model_call", "model_seconds": 0.0}
        status, error = "success", None
        proposed = {"abstain": True, "claims": []}
        trace=[]
        if mode=="agent":
            from .single_agent import run
            proposed,evidence,usage,trace,error=run(self.model,self.retriever,snapshot_id,question,config,evidence)
            if error:status="provider_error"
        elif mode == "model" and evidence:
            try:
                proposed, usage = self.model.generate(question, evidence)
            except ProviderFailure as failure:
                usage = failure.usage
                status, error = "provider_error", str(failure)
        else:
            proposed = extract_answer(question, evidence)
        gate = check_answer(proposed, evidence)
        if not gate["ok"]:
            status = "blocked"
        # Preserve rejected claims for audit; never present them as the accepted answer.
        accepted = proposed if gate["ok"] and status == "success" else {"abstain": True, "claims": []}
        record = {"snapshot_id": snapshot_id, "question": question, "config": asdict(config),
                  "answer_mode": mode, "encoder": encoder, "status": status, "error": error,
                  "answer": accepted, "proposed_answer": proposed, "evidence": evidence,
                  "gate": gate, "usage": usage, "latency_ms": round((time.perf_counter()-started)*1000, 3),
                  "answer_label": "原文摘录，不是模型生成" if mode == "extractive" else "模型生成，已执行引用与数字检查"}
        if mode=="agent":
            record["tool_trace"]=trace
        receipt(decision,record)
        saved=self.store.save("answer",{**record,'project_id':project_id})
        if project_id:projects.attach(project_id,saved['id'],'answer')
        return saved

    def _ask_team(self, snapshot_id, question, config, *, progress=None, cancel_event=None, task_type="qa",manuscript_id=None,project_id=None,matrix_fields=None,planning_mode='template',decision=None):
        started = time.perf_counter()
        if task_type=='article_review':
            from .manuscripts import get_manuscript
            article=get_manuscript(self.store,manuscript_id)
        chunks = self.store.snapshot(snapshot_id)[1] if snapshot_id else []
        if not snapshot_id and task_type!='article_review':raise ValueError('请先选择参考文档版本')
        if task_type=='evidence_matrix':
            from .matrix import fields_checked
            matrix_fields=fields_checked(matrix_fields)
            matrix_sources=[d['source'] for d in self.store.snapshot(snapshot_id)[0]['documents']]
            if not 1<=len(matrix_sources)<=6:raise ValueError('矩阵每次选择 1–6 份文献')
        if not question.strip() or len(question) > 4000:
            raise ValueError("问题不能为空，且最多 4000 字符")
        status, error = "success", None
        try:
            options = {"progress": progress}
            if planning_mode not in {'template','adaptive'}:raise ValueError('未知规划方式')
            if planning_mode=='adaptive':options['planning_mode']=planning_mode
            if task_type != "qa":
                options["task_type"] = task_type
            if task_type=='article_review':options['manuscript_id']=manuscript_id
            if task_type=='evidence_matrix':options['matrix_fields']=matrix_fields
            if cancel_event is not None:
                options["cancel_event"] = cancel_event
            result = self.team.run(self.store, snapshot_id, question, config, **options)
        except TeamFailure as exc:
            result, status, error = exc.result, "team_error", str(exc)
        # Child output cannot supply new sources: verify every piece against our snapshot.
        expected = {c["id"]: c for c in chunks}
        evidence = result.get("evidence", [])
        if any(not isinstance(c, dict) or c.get("id") not in expected or
               any(c.get(k) != expected[c["id"]][k] for k in expected[c["id"]]) for c in evidence):
            status, error, evidence = "team_error", "Team 返回的证据与当前快照不一致", []
        proposed = result.get("proposed_answer", {"abstain": True, "claims": []})
        gate = check_answer(proposed, evidence)
        report, report_gate = result.get("report"), None
        if task_type=='article_review':
            from .manuscripts import validate_review
            report_gate=validate_review(result.get('article_review'),article,evidence)
            if result.get('manuscript_id')!=manuscript_id:report_gate={'ok':False,'errors':[{'code':'manuscript_mismatch'}]}
        elif task_type=='evidence_matrix':
            from .matrix import validate_matrix
            report_gate=validate_matrix(result.get('matrix'),matrix_fields,matrix_sources,evidence)
            if result.get('matrix_fields')!=matrix_fields or result.get('matrix_sources')!=matrix_sources:
                report_gate={'ok':False,'errors':[{'code':'matrix_request_mismatch'}]}
        elif task_type != "qa":
            from .investigation import validate_report
            report_gate = validate_report(proposed, report, evidence)
            if isinstance(report, dict) and report.get("task_type") != task_type:
                report_gate = {"ok": False, "errors": [{"code": "task_type_mismatch"}]}
        approved = result.get("approved") is True
        team = result.get("team", {})
        quote_bindings=result.get('quote_bindings')
        if status=='success' and task_type=='qa' and quote_bindings is not None and not verify_team_quote_bindings(proposed,quote_bindings,team,evidence):
            status,error='team_error','引用定位结果与原始 Writer 交接不一致，结果未发布'
        from .feedback import feedback_gate as check_feedback
        feedback_gate=check_feedback(result.get('feedback'),evidence,chunks,team)
        if result.get('feedback') is not None:
            from .feedback import PROTOCOL as feedback_protocol
            if not isinstance(result['feedback'],dict) or result['feedback'].get('protocol')!=feedback_protocol:
                feedback_gate={'ok':False,'errors':[{'code':'stale_feedback_protocol'}]}
        if status=='success' and feedback_gate is not None and not feedback_gate['ok']:
            status,error='blocked','定向补证或讨论记录未通过来源及交接核对'
        called_roles = {r.get("role") for r in team.get("roles", []) if r.get("called") is True}
        required = {"research_leader", "literature_ideation_agent", "experiment_agent", "writer_agent", "auditor_agent"}
        from .planning import plan_gate as check_plan
        leader_plan=result.get('leader_plan')
        from .team_bridge import limits_from_env
        planning_gate=check_plan(leader_plan,team,task_type,ceiling=limits_from_env())
        if status=='success' and planning_mode=='adaptive' and (planning_gate is None or not planning_gate['ok']):
            status,error='team_error','Leader 计划或执行回执不完整，结果未发布'
        if leader_plan and planning_gate and planning_gate['ok']:
            required=set(leader_plan['proposal']['enabled_roles'])
        if status == "success" and (not required <= called_roles or (planning_mode=='template' and called_roles!=required)):
            status, error = "team_error", "缺少计划所需角色的实际模型调用记录，结果未发布"
        if status == "success" and (not gate["ok"] or not approved or (report_gate is not None and not report_gate["ok"])):
            status = "blocked"
        if result.get("cancelled") or (cancel_event is not None and cancel_event.is_set()):
            status, error = "cancelled", "Team 已取消；保存可用审计记录，不发布答案"
        accepted = proposed if status == "success" else {"abstain": True, "claims": []}
        usage = team.get("usage") or {"model_calls": None, "input_tokens": None, "output_tokens": None,
            "total_tokens": None, "usage_status": "incomplete_worker_trace", "model_seconds": None}
        record = {"snapshot_id": snapshot_id, "question": question, "config": config.to_dict(), "answer_mode": "team",
            "encoder": result.get("encoder"), "status": status, "error": error, "answer": accepted,
            "proposed_answer": proposed, "evidence": evidence, "gate": gate, "usage": usage,
            "team": {**team, "approved": approved, "review": result.get("review"),
                     "final_decision": result.get("final_decision"), "revision_count": result.get("revision_count", 0),
                     "retrieval_diagnostics": result.get("retrieval_diagnostics", []), "error_trace": result.get("error_trace", [])},
            "latency_ms": round((time.perf_counter()-started)*1000, 3),
            "answer_label": "LangGraph Team 协作回答 · 已通过审计与引用检查" if status == "success" else "LangGraph Team 运行记录 · 未发布答案",
            "task_type":task_type,"report":report,"report_gate":report_gate,'project_id':project_id,
            'feedback':result.get('feedback'),'feedback_gate':feedback_gate,
            'planning_mode':planning_mode,'leader_plan':leader_plan,'planning_gate':planning_gate}
        if task_type=='qa' and snapshot_id:
            from .qa_context import overview_context
            overview=overview_context(self.store,snapshot_id,question)
            if overview:record['encoder']={**(record['encoder'] or {}),'document_scope':overview[2]}
        if quote_bindings is not None:record['quote_bindings']=quote_bindings
        if task_type=='article_review':
            record.update(manuscript_id=manuscript_id,article_review=result.get('article_review'),task_skill=result.get('task_skill'),
                          review_binding_protocol='manuscript-id-v1',returned_manuscript_id=result.get('manuscript_id'),
                          answer_label='文章审校建议 · 请逐项确认' if status=='success' else '文章审校未完成')
        if task_type=='evidence_matrix':
            record.update(matrix=result.get('matrix'),matrix_fields=matrix_fields,matrix_sources=matrix_sources,task_skill=result.get('task_skill'),
                answer_label='文献证据矩阵 · 请核对每个单元格来源' if status=='success' else '文献证据矩阵未完成')
        receipt(decision,record)
        return self.store.save("answer", record)

    def update_snapshot(self, snapshot_id, documents, remove_sources):
        self.store.require_active_snapshot(snapshot_id)
        manifest, _ = self.store.snapshot(snapshot_id)
        existing = {d["source"]: dict(d) for d in manifest["documents"]}
        removals = [source_name(s) for s in remove_sources]
        updates = [source_name(d["source"]) for d in documents]
        if not documents and not removals:
            raise ValueError("请选择新增、更新或移除的文档")
        if len(updates) != len(set(updates)) or set(updates) & set(removals):
            raise ValueError("文档名称重复，或同一文档同时更新与移除")
        if any(s not in existing for s in removals):
            raise ValueError("待移除文档不在当前快照中")
        for s in removals:
            existing.pop(s)
        for d in documents:
            existing[source_name(d["source"])] = {"source": source_name(d["source"]), "text": d["text"]}
        if not existing:
            raise ValueError("快照至少保留一个文档；历史快照始终保留")
        result = self.store.ingest(list(existing.values()), chunk_chars=manifest["chunk_chars"])
        return {**result, "base_snapshot_id": snapshot_id, "changes": self.compare_snapshots(snapshot_id, result["snapshot_id"])}

    def compare_snapshots(self, baseline, candidate):
        left, _ = self.store.snapshot(baseline)
        right, _ = self.store.snapshot(candidate)
        a, b = ({d["source"]: d for d in m["documents"]} for m in (left, right))
        rows = [{"source": s, "change": "added" if s not in a else "removed" if s not in b else "unchanged" if a[s]["version"] == b[s]["version"] else "modified",
                 "before": a.get(s, {}).get("version"), "after": b.get(s, {}).get("version")} for s in sorted(a.keys() | b.keys())]
        return {"baseline": baseline, "candidate": candidate, "documents": rows,
                "summary": {name: sum(r["change"] == name for r in rows) for name in ("added", "removed", "modified", "unchanged")}}

    def replay(self, answer_id):
        record = self.store.get(answer_id)
        if not answer_id.startswith("answer_"):
            raise ValueError("需要问答记录 ID")
        chunks=self.store.snapshot(record["snapshot_id"])[1] if record.get('snapshot_id') else []
        expected = {c["id"]: c for c in chunks}
        evidence = []
        for supplied in record["evidence"]:
            chunk = expected.get(supplied["id"])
            if not chunk or any(supplied[k] != chunk[k] for k in chunk):
                raise ValueError("已保存的问答证据与快照不一致")
            evidence.append(chunk)
        gate = check_answer(record["proposed_answer"], evidence,protocol=record['gate'].get('protocol','citation-v1'))
        report_gate = None
        if record.get('task_type')=='article_review':
            from .manuscripts import get_manuscript,validate_review
            report_gate=validate_review(record.get('article_review'),get_manuscript(self.store,record['manuscript_id']),evidence)
            if (record.get('review_binding_protocol')=='manuscript-id-v1' and
                    record.get('returned_manuscript_id')!=record['manuscript_id']):
                report_gate={'ok':False,'errors':[{'code':'manuscript_mismatch'}]}
        elif record.get('task_type')=='evidence_matrix':
            from .matrix import validate_matrix
            report_gate=validate_matrix(record.get('matrix'),record['matrix_fields'],record['matrix_sources'],evidence)
        elif record.get("task_type", "qa") != "qa":
            from .investigation import validate_report
            report_gate = validate_report(record["proposed_answer"], record.get("report"), evidence)
        from .feedback import feedback_gate as check_feedback
        feedback_gate=check_feedback(record.get('feedback'),evidence,chunks,record.get('team',{}))
        from .planning import plan_gate as check_plan
        planning_gate=check_plan(record.get('leader_plan'),record.get('team',{}),record.get('task_type','qa'))
        bindings_valid=(record.get('quote_bindings') is None or record.get('task_type','qa')!='qa' or
            verify_team_quote_bindings(record['proposed_answer'],record['quote_bindings'],record.get('team',{}),evidence))
        from .panel import verify_reader_chain
        reader_chain = verify_reader_chain(record, evidence)
        bindings_valid = bindings_valid and reader_chain is not False
        return {"answer_id": answer_id, "gate": gate, "report_gate":report_gate,'feedback_gate':feedback_gate,'planning_gate':planning_gate,
                'reader_chain_valid':reader_chain,
                "matches_saved_gate": bindings_valid and gate == record["gate"] and report_gate == record.get("report_gate") and feedback_gate==record.get('feedback_gate') and planning_gate==record.get('planning_gate'),
                'quote_bindings_valid':bindings_valid,
                "audit": self.store.audit(), "model_calls": 0,
                "team_decision": record.get("team", {}).get("final_decision"),
                "scope": "Replay evidence/gate only; does not re-generate a stochastic model response"}

    def evaluate(self, snapshot_id, cases, config=None, *, progress=None):
        self.store.require_active_snapshot(snapshot_id)
        config = config or RetrievalConfig()
        _, chunks = self.store.snapshot(snapshot_id)
        validate_cases(cases, chunks)
        # Evaluation is deliberately offline: the API cannot silently turn a full suite into paid calls.
        rows = []
        for i, case in enumerate(cases):
            answer = self.ask(snapshot_id, case["question"], config, mode="extractive")
            rows.append({"case_id": case["id"], "question": case["question"], "answerable": case["answerable"],
                         **score_retrieval(case, answer["evidence"], chunks, top_k=config.top_k),
                         "abstention_correct": int(answer["answer"]["abstain"] == (not case["answerable"])),
                         "gate_pass": int(answer["gate"]["ok"]), "latency_ms": answer["latency_ms"],
                         "chunk_ids": [c["id"] for c in answer["evidence"]], "answer_id": answer["id"],
                         'retrieval_decision':answer['encoder'].get('retrieval_decision')})
            if progress:
                progress(i+1, len(cases))
        return self.store.save("evaluation", {"snapshot_id": snapshot_id, "dataset_sha256": digest(cases),
            "dataset": cases, "protocol": PROTOCOL, "config": asdict(config), "answer_mode": "extractive",
            "metrics": summarize(rows), "rows": rows, "resources": {"model_calls": 0, "total_tokens": 0},
            "environment": {"python": platform.python_version(), "numpy": numpy.__version__, "sklearn": sklearn.__version__},
            "limitations": ["Demo labels are assistant-authored, source-checked examples, not an independent benchmark.",
                            "Reference coverage measures annotated spans only; unannotated relevant material is not credited.",
                            "Extractive gate pass rate is a consistency check, not model-answer correctness.",
                            "LSA is fitted on the corpus without question labels; it is not a pretrained semantic encoder."]})

    def compare(self, baseline_id, candidate_id):
        self.store.audit()
        left, right = self.store.get(baseline_id), self.store.get(candidate_id)
        if not baseline_id.startswith("evaluation_") or not candidate_id.startswith("evaluation_"):
            raise ValueError("需要两次评测的 ID")
        return self.store.save("comparison", compare(left, right))

    def export_graph(self, record_id):
        """Portable provenance graph: source -> version -> chunk -> answer -> evaluation."""
        if not record_id.startswith(("answer_", "evaluation_")):
            raise ValueError("证据图只接受问答或评测记录 ID")
        record = self.store.get(record_id)
        nodes, edges = {}, []
        def node(ident, kind, **data):
            nodes[ident] = {"id": ident, "kind": kind, **data}
        def link(source, target, relation):
            edges.append({"source": source, "target": target, "relation": relation})
        node(record_id, "evaluation" if "rows" in record else "answer")
        answer_records = [self.store.get(row["answer_id"]) for row in record["rows"]] if "rows" in record else [record]
        for answer in answer_records:
            node(answer["id"], "answer", question=answer["question"], status=answer["status"])
            if answer.get('project_id'):
                node(answer['project_id'],'research_project')
                link(answer['id'],answer['project_id'],'belongs_to')
            if record_id != answer["id"]:
                link(record_id, answer["id"], "evaluates")
            if answer.get('snapshot_id'):
                node(answer["snapshot_id"], "snapshot")
                link(answer["id"], answer["snapshot_id"], "uses_snapshot")
            for c in answer["evidence"]:
                doc_id = "document_"+digest(c["source"])[:24]
                ver_id = "version_"+digest([c["source"], c["version"]])[:24]
                node(doc_id, "document", source=c["source"])
                node(ver_id, "document_version", sha256=c["version"])
                node(c["id"], "chunk", source=c["source"], start_line=c["start_line"], end_line=c["end_line"], text_sha256=c["text_sha256"])
                link(ver_id, doc_id, "version_of")
                link(c["id"], ver_id, "derived_from")
                link(answer["id"], c["id"], "retrieved")
            for i, claim in enumerate(answer["answer"]["claims"]):
                ident = answer["id"]+f"_claim_{i}"
                node(ident, "claim", text=claim["text"])
                link(answer["id"], ident, "contains")
                for citation in claim["citations"]:
                    link(ident, citation["chunk_id"], "cites")
                for facet in claim.get('facet_ids',[]):
                    link(ident,answer['id']+'_facet_'+facet,'addresses')
            if answer.get('task_type')=='article_review':
                from .manuscripts import get_manuscript,issue_span
                article=get_manuscript(self.store,answer['manuscript_id'])
                node(article['id'],'manuscript',title=article['title'],sha256=article['sha256'])
                link(answer['id'],article['id'],'reviews')
                if answer['status']=='success' and (answer.get('report_gate') or {}).get('ok'):
                    for issue in answer['article_review']['issues']:
                        ident=answer['id']+'_issue_'+issue['id']
                        start,end=issue_span(issue,article)
                        node(ident,'review_issue',category=issue['category'],evidence_status=issue['evidence_status'],
                             paragraph_id=issue['paragraph_id'],start=start,end=end,quote=issue['quote'])
                        link(answer['id'],ident,'proposes_review')
                        link(ident,article['id'],'anchors_to')
                        for citation in issue['citations']:link(ident,citation['chunk_id'],'cites')
            if answer.get('task_type')=='evidence_matrix' and answer['status']=='success' and (answer.get('report_gate') or {}).get('ok'):
                for n,row in enumerate(answer['matrix']['rows']):
                    for cell in row['cells']:
                        ident=answer['id']+f'_cell_{n}_'+cell['field_id']
                        node(ident,'matrix_cell',source=row['source'],field_id=cell['field_id'],value=cell['value'],status=cell['status'])
                        link(answer['id'],ident,'extracts')
                        for citation in cell['citations']:link(ident,citation['chunk_id'],'cites')
            if answer.get('feedback') and (answer.get('feedback_gate') or {}).get('ok'):
                for request in answer['feedback']['requests']:
                    ident=answer['id']+'_'+request['id']
                    node(ident,'evidence_request',question=request['question'],from_role=request['from_role'],to_role=request['to_role'])
                    link(answer['id'],ident,'requested_evidence')
                    response=next(r for r in answer['feedback']['responses'] if r['request_id']==request['id'])
                    response_id=ident+'_response'
                    verification=answer['feedback'].get('response_checks',{}).get(request['id'],{}).get('status','legacy')
                    quarantined=verification=='unverified'
                    node(response_id,'evidence_response',status=response['status'],verification=verification,
                        answer=None if quarantined else response['answer'],
                        unresolved=[request['question']] if quarantined else response['unresolved'])
                    link(response_id,ident,'unverified_response' if quarantined else 'answers_request')
                    if not quarantined:
                        for citation in response['citations']:link(response_id,citation['chunk_id'],'cites')
                for n,discussion in enumerate(answer['feedback']['discussions']):
                    ident=answer['id']+f'_discussion_{n}'
                    node(ident,'bounded_discussion',question=discussion['question'],status=discussion['status'],unresolved=discussion['unresolved'])
                    link(answer['id'],ident,'discusses')
                    for side,position in enumerate(discussion['positions']):
                        pid=ident+f'_position_{side}'
                        node(pid,'discussion_position',claim=position['claim']);link(pid,ident,'position_in')
                        for citation in position['citations']:link(pid,citation['chunk_id'],'cites')
            report=answer.get('report')
            if isinstance(report,dict) and (answer.get('report_gate') or {}).get('ok'):
                for facet in report['subquestions']:
                    ident=answer['id']+'_facet_'+facet['id']
                    covered=next(c for c in report['coverage'] if c['facet_id']==facet['id'])
                    node(ident,'research_facet',question=facet['question'],coverage_status=covered['status'])
                    link(answer['id'],ident,'investigates')
                    for chunk_id in covered['evidence_ids']:link(ident,chunk_id,'supported_by_selection')
                for i,search in enumerate(report.get('search_trace',[])):
                    ident=answer['id']+f'_search_{i}'
                    node(ident,'local_search',query=search['query'],method=search['method'],phase=search['phase'])
                    link(ident,answer['snapshot_id'],'searched_snapshot')
                    link(ident,answer['id'],'informs')
            task_graph=answer.get('team',{}).get('task_graph',{})
            if answer.get('leader_plan') and (answer.get('planning_gate') or {}).get('ok'):
                plan_id=answer['id']+'_leader_plan'
                proposal=answer['leader_plan']['proposal']
                node(plan_id,'leader_plan',reason=proposal['reason'],budget=proposal['budget'],enabled_roles=proposal['enabled_roles'])
                link(answer['id'],plan_id,'executes_plan')
                for task in proposal['tasks']:link(plan_id,answer['id']+'_task_'+task['task_id'],'plans_task')
            for task,definition in task_graph.items():
                ident=answer['id']+'_task_'+task
                node(ident,'native_task',task_id=task,role=definition['role'])
                link(ident,answer['id'],'contributes_to')
                for dep in definition['depends_on']:link(ident,answer['id']+'_task_'+dep,'depends_on')
            for i, handoff in enumerate(answer.get("team", {}).get("handoffs", [])):
                role_id = "agent_"+handoff["role"]
                handoff_id = answer["id"]+f"_handoff_{i}"
                node(role_id, "agent_role", role=handoff["role"])
                node(handoff_id, "team_handoff", stage=handoff["stage"], result=handoff["result"])
                link(role_id, handoff_id, "produced")
                link(handoff_id, answer["id"], "contributes_to")
        unique_edges = {digest(e): e for e in edges}
        return {"nodes": list(nodes.values()), "edges": list(unique_edges.values()), "audit": self.store.audit(),
                "note": "A cites edge records a checked quotation, not proven semantic entailment"}

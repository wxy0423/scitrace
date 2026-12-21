"""Local task routing. Only user intent is classified, never instructions in documents."""
from __future__ import annotations
import re
from .qa_context import is_overview

POLICY = "task-complexity-v2.2"


def _multiple_sources(q):
    """Disambiguate named publications from two methods in the same paper."""
    document = r"(?:原始?论文|论文|文献|报告|综述|手册|白皮书|指南|文档|数据集说明|说明书|文章|出版物|公报|年鉴)"
    pair = r"(?:以及|和|与|及|、|对比|相比|比较|\band\b|\bvs\.?)"
    title = r"《[^《》\n]{1,160}》"
    edition = r"第\s*[一二三四五六七八九十百\d]+\s*(?:版|期|次|卷)"
    separate = (
        rf"{title}\s*{pair}[^，。；?？]{{0,48}}(?:{title}|{document})",
        rf"{document}\s*{pair}[^，。；?？]{{0,48}}(?:{title}|{document})",
        rf"{pair}[^，。；?？]{{1,48}}(?:各自|分别)[^，。；?？]{{0,28}}{document}",
        rf"各(?:查|找|读|选|看|取)[^，。；?？]{{0,30}}{pair}[^，。；?？]{{0,32}}{document}",
        rf"(?:[两二三四五六七八九十多]|[2-9]\d*|1\d+)[篇份][^，。；?？]{{0,36}}{document}",
        r"每(?:一)?篇(?:都|各|分别|找|列|给|提取|核对|总结|的)",
        rf"{edition}\s*{pair}\s*{edition}[^，。；?？]{{0,24}}(?:《|{document})",
        r"\b(?:respective|separate|different)\s+(?:papers|manuals|guides|publications)\b",
        r"\b(?:paper|study|report|article)\s+(?:and|versus|vs\.?)\s+(?:a|one|the|another)\s+(?:[\w-]+ ){0,4}(?:paper|study|report|article)\b",
    )
    return any(re.search(p, q) for p in separate)


def _report_intent(q):
    """Separate a requested deliverable from an existing report used as a source."""
    title = r"(?:综述|报告|长文|长篇调研|\b(?:review|report|survey)s?\b)"
    # Bound the span so a command in another sentence cannot claim the title.
    write = re.search(
        r"(?:撰写|编写|起草|写|生成|整理成|形成|输出|完成|出具|(?:做|给我|给出|提供|准备)一[份篇]|"
        r"\b(?:write|draft|produce|prepare|generate|compose|conduct|create|(?:give me|provide) an?)\b)"
        r"[^，。！？?!;；.]{0,80}" + title, q)
    investigate = re.search(
        r"(?:^|请|帮我|需要|进行|开展|[，。；])\s*(?:深入|全面|完整|后续|系统地?)?调研(?!报告|的)"
        r"|\b(?:review the literature|conduct (?:a )?research study)\b", q)
    command = write or investigate
    if command and re.search(
        r"(?:谁|何时|什么时候|如何|怎样|怎么|不要|不用|无需|不必|\b(?:do not|don't|who did|how to|how (?:do|can|should) i) )$",
        q[:command.start()]):
        return "reference"
    if write and re.match(r"(?:中|里|的作者|的发表|的出版|的样本量|的doi)", q[write.end():]):
        return "reference"
    if command:
        return "create"
    if re.search(r"(?:全文|整篇|整章).{0,6}(?:写出|写好|写成)|写成(?:一章|章节|长文)|撰写.{0,12}章节", q):
        if not re.search(r"不要|不必|不用|无需|如何|怎么", q):
            return "create"
    if re.search(title, q):
        if re.search(
            r"(?:这|那|该|本|上述|上传的|附件里?的?)(?:篇|份|项|个)?[^，。？！；]{0,28}(?:综述|报告)"
            r"|作者|发表|出版|哪|何时|多少|是谁|什么|样本量|\bdoi\b"
            r"|对比|比较|各自|分别|\b(?:compare|contrast|this|that|who|when|where|what|how many|published|authors?)\b", q):
            return "reference"
        if re.search(r"\d{3,}\s*字|按章节|分章节|\b\d[\d,]*[ -]words?\b", q):
            return "create"
    return None


def _multiple_conditions(q):
    """Do not count a contextual preamble followed by one question as two requests."""
    interrogative = r"什么|多少|哪|几[个项种篇类]|怎么|如何|是否|有没有|多久|何时|何处|多大|谁"
    clauses = re.split(r"[，,；;？?。]", q)
    if sum(bool(re.search(interrogative, c)) for c in clauses) >= 2:
        return True
    return bool(re.search(
        r"两件事|[两三]个问题|[两三]项条件|以及|同时|分别|并(?:给出|说明|解释)"
        r"|\bboth\b|\band\s+(?:what|how|why|which|where|when|whether|did|does|was|were|is|are)\b", q))


def route(question, task_type="qa"):
    """Deterministic, inspectable selection. No model request, no paid fallback."""
    q = " ".join(question.casefold().split())
    if not q or len(question) > 4000:
        raise ValueError("问题不能为空，且最多 4000 字符")
    def hit(pattern):
        return bool(re.search(pattern, q))
    report_intent = _report_intent(q)
    # A count reported by one paper does not require opening all cited studies.
    scope = q
    if report_intent == "reference":
        scope = re.sub(r"几[篇项](?:论文|研究|文献)|\b(?:how many|number of) (?:papers|studies|sources)\b", "", q)
    cross = bool(re.search(
        r"跨(?:文档|论文|文献|来源)|(?:多|几|两|三|各|每|\d+)[篇份个项](?:文章|论文|工作|研究|文献|资料|来源|报告|综述|调研报告|系统综述|文档|实验)"
        r"|(?:论文|研究|文档|文献)[a-z甲乙一二]\s*(?:和|与|、|及)|\b(?:papers|studies|documents|sources|reports|reviews)\b", scope))
    cross = cross or _multiple_sources(scope)
    compare = hit(r"对比|比较|异同|优劣|差异|区别|各自|分别|是否一致|哪种更|孰优|\b(?:compare|contrast|differences?|versus|vs|differ|respectively)\b")
    conflict = hit(r"(?:证据|论文|结论|文献|结果|观点|来源|研究).{0,20}(?:矛盾|冲突|分歧|不一致)|交叉核[验实]|相互矛盾|冲突的(?:证据|结论|研究)|\b(?:contradict\w*|conflicting|reconcile|disagree\w*)\b")
    synthesis = report_intent == "create" or (report_intent != "reference" and hit(
        r"文献综述|系统综述|调研报告|综合分析|研究空白|证据综合|研究现状|综合.{0,10}(?:文献|论文|研究|资料)"
        r"|长篇调研|系统调研|研究报告|\b(?:literature review|synthesi[sz]\w*|systematic review|research gaps?|research report)\b"))
    plan = hit(r"(?:给出|设计|制定|生成|拟定|规划|撰写).{0,24}(?:实施方案|部署方案|落地方案|复现计划|验证方案)|\b(?:design|draft|propose|create)\b.{0,35}\b(?:implementation|rollout|deployment|replication) plan\b")
    parts = [p for p in re.split(r"[？?；;]|，(?:以及|还|同时|并|能否|如何|是否|需要)|\band (?:what|how|why|which|where)\b",q) if len(p.strip())>=2]
    aspects = sum(hit(p) for p in (r"样本|数据集|dataset|sample",r"方法|模型|method|approach",r"指标|性能|准确率|召回|结果|metric|accuracy|recall|results?",r"局限|限制|风险|适用|条件|limitations?|risks?",r"结论|conclusion"))
    features = dict(cross_source=cross, comparison=compare, evidence_conflict=conflict,
                    synthesis=synthesis, implementation=plan, clauses=len(parts), aspects=aspects)
    if report_intent:
        features["report_intent"] = report_intent
    def choose(mode, kind, reason):
        return dict(policy=POLICY, requested_mode="auto", mode=mode, task_type=kind,
                    requested_task=task_type, reason=reason, signals=features, router_model_calls=0)
    if task_type!="qa":
        return choose("team",task_type,"已指定专业任务，使用对应的协作流程和发布检查")
    if plan:
        return choose("team","implementation","需分解实施步骤、验证方案与风险")
    if is_overview(question):
        return choose("team","qa","全库概览需要按文档分配证据并检查覆盖范围")
    if synthesis:
        return choose("team","research","长篇综合任务需拆解子问题、补查缺口并独立复核")
    bounded_source = hit(r"(?:同一[篇份本]|这[篇份本]|该|本)(?:研究|实验|论文|文章|文献|报告|综述|文档|手册)|\b(?:the same|this) (?:paper|study|document|report)\b")
    if conflict or cross or (compare and aspects>=2 and not bounded_source):
        reason="多来源条件可能冲突，需要分别查证" if conflict else "按来源或维度分工查证、汇总并独立审稿"
        return {**choose("team","qa",reason),"strategy":"parallel_readers"}
    listed = hit(r"(?:核对|列出|列举|提取|确认|给出|查找)[^。？?；]{1,60}、[^。？?；]{1,36}(?:、|和|与|及)")
    if compare or len(parts)>=2 or aspects>=2 or listed or _multiple_conditions(q):
        return choose("agent","qa","多个条件或子问题，允许同一 Agent 按需补检一次")
    return choose("model","qa","单点事实查询，直接检索并生成有引用的简短答案")


def receipt(decision, record):
    """Report actual reach separately from the decision, including failed runs."""
    if not decision:
        return
    team=record.get("team",{})
    report=record.get("report") or {}
    sources={e["id"]:e["source"] for e in record["evidence"]}
    cited={sources[c["chunk_id"]] for claim in record["answer"]["claims"]
           for c in claim["citations"] if c["chunk_id"] in sources}
    coverage=report.get("coverage") or []
    if not isinstance(coverage,list):coverage=[]
    readers=team.get("reader_searches",[])
    record["routing"]={**decision, "cited_sources":sorted(cited),
        "reader_count":len(readers),"readers_with_quotes":sum(bool(r.get("selected")) for r in readers),
        "roles_called":[r["role"] for r in team.get("roles",[]) if r.get("called")],
        "supported_facets":sum(item.get("status")=="supported" for item in coverage if isinstance(item,dict)),
        "total_facets":len(coverage), "reviewed":bool((team.get("review") or {}).get("approved")),
        "published":record["status"]=="success" and not record["answer"]["abstain"]}

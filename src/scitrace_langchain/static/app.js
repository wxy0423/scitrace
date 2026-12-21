"use strict";
const $ = id => document.getElementById(id);
const state = {snapshot: "", answer: null, cases: null, evaluations: [], page: "qa", historyOffset: 0, snapshots: [], allSnapshots: [], libraryRequest: 0, libraryLoading: false, asking: false, uploading: false, activeJob: null};
const teamStages = {docs_plan: "安排协作",docs_scope:"拆解子问题",docs_challenge:"独立排查冲突",docs_followup:"针对缺口补查",docs_synthesis:"核对证据覆盖", docs_evidence: "查找原文", docs_benchmark: "对比检索结果", docs_answer: "整理答案", docs_review: "独立核对", docs_revise: "修改答案", docs_rereview: "重新核对", docs_finalize: "完成发布检查", docs_dag: "协作处理"};
const teamRoles = {research_leader: "Research Leader · 协调与发布", literature_ideation_agent: "Evidence Agent · 证据与补查", experiment_agent: "Retrieval Analyst · 拆解与检索验证", writer_agent: "Writer Agent · 答案与报告", auditor_agent: "Auditor Agent · 冲突排查与审计"};
const names = {qa: "文档问答", knowledge: "我的文档", projects:"研究项目与全文",matrix:"文献证据矩阵",papers:"论文搜集",venues:"期刊与会议库",manuscripts:"文章审校",experiments: "检索评测", history: "历史记录", system: "使用帮助"};
const statusNames = {success:"已保存", blocked:"未通过核对", provider_error:"模型服务异常", team_error:"解答未完成", cancelled:"已取消", queued:"排队中", running:"执行中", cancelling:"取消中", completed:"已完成", failed:"失败", interrupted:"已中断"};
const modeNames = {auto:"自动分流",agent:"单 Agent",extractive:"查找原文", model:"简明回答", team:"协作解答"};
const taskNames = {qa:"简短问答",research:"跨文档调研",implementation:"实施方案",article_review:"文章审校",evidence_matrix:"文献证据矩阵"};
const coverageNames = {supported:"有证据支持",partial:"仅部分支持",missing:"尚缺证据"};
const dateText = value => value ? new Date(value).toLocaleString("zh-CN", {hour12:false}) : "—";
const methods = {auto: "自动选择", bm25: "BM25", dense: "Dense · LSA", hybrid: "Hybrid · RRF"};
const pct = n => n == null ? "—" : `${(100 * n).toFixed(1)}%`;
const short = id => id ? id.replace(/^(snapshot|evaluation|answer)_/, "").slice(0, 12) : "—";
function node(tag, text, cls) {const n = document.createElement(tag); if (text !== undefined) n.textContent = String(text); if (cls) n.className = cls; return n;}
function toast(message) {$("toast").textContent = message; $("toast").hidden = false; clearTimeout(toast.timer); toast.timer = setTimeout(() => $("toast").hidden = true, 6500);}
async function api(path, body) {
  const response = await fetch(`/api/${path}`, body === undefined ? {} : {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  const result = await response.json();
  if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : JSON.stringify(result.detail || result));
  return result;
}
function action(label, fn) {const b = node("button", label, "text-button"); b.type = "button"; b.onclick = () => run(b, fn); return b;}
async function run(button, fn) {button.disabled = true; try {return await fn();} catch (e) {toast(e.message || String(e));} finally {button.disabled = false; syncWorkspace();}}
function showDetails(title, data) {$("detail-title").textContent = title; $("detail-body").textContent = JSON.stringify(data, null, 2); $("detail").showModal();}
function download(name, data) {const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], {type: "application/json"})); const a = node("a"); a.href = url; a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);}
function config(prefix) {return {method: $(`${prefix}-method`).value, top_k: Number($(`${prefix}-k`).value), bm25_weight: Number($(`${prefix}-weight`).value)};}
function planningMode(){return $("team-planning")?.value||"adaptive";}
function requireSnapshot() {if (!state.snapshot || state.libraryLoading || !state.snapshots.some(s=>s.id===state.snapshot)) throw new Error("请先选择当前项目的可用文档版本，或添加文档。"); return state.snapshot;}
function table(headers, rows) {const t = node("table"), head = node("thead"), tr = node("tr"); headers.forEach(h => tr.append(node("th", h))); head.append(tr); t.append(head); const body = node("tbody"); rows.forEach(cells => {const row = node("tr"); cells.forEach(content => {const td = node("td"); td.append(content instanceof Node ? content : node("span", content)); row.append(td);}); body.append(row);}); t.append(body); return t;}
function metricBar(metrics) {const bar = node("div", undefined, "metric-bar"); metrics.forEach(([name, value]) => {const item = node("span", name); item.append(node("b", value)); bar.append(item);}); return bar;}
function switchPage(page) {state.page = page; if (page === "experiments") $("advanced-nav").open = true; document.querySelectorAll(".page").forEach(n => n.hidden = n.id !== `page-${page}`); document.querySelectorAll(".nav").forEach(n => n.classList.toggle("active", n.dataset.page === page)); $("page-name").textContent = names[page]; const refresh = page === "experiments" ? refreshEvaluations : page === "history" ? refreshHistory : page === "system" ? refreshSystem : page === "venues" ? refreshVenueStats : null; if (refresh) refresh().catch(e => toast(e.message));}
document.querySelectorAll(".nav").forEach(n => n.onclick = () => switchPage(n.dataset.page));
$("close-detail").onclick = () => $("detail").close();
$("audit").onclick = () => run($("audit"), async () => {const r = await api("audit"); showText("记录完整性", r.ok ? "当前工作区的本地记录完整性检查通过。\n\n这项检查不判断答案是否正确，也不是外部签名或防篡改保证。" : "记录检查未通过，请保留数据并联系维护人员。");});

function showText(title, text) {$("detail-title").textContent = title; $("detail-body").textContent = text; $("detail").showModal();}
function disclosure(title, ...children) {const d = node("details", undefined, "advanced-panel"); d.append(node("summary",title), ...children); return d;}
function snapshotLabel(id) {const s=state.allSnapshots.find(s=>s.id===id)||state.snapshots.find(s=>s.id===id);return s ? `版本 ${s.version_number} · ${dateText(s.created)} · ${s.documents} 份文档${s.deleted ? "（已删除）" : ""}` : "历史文档版本";}
function snapshotStorageKey(){return `scitrace-snapshot:${selectedProject()||"all"}`;}
function askLabel() {return {auto:"自动分流并回答 ↗",agent:"单 Agent 解答 ↗",extractive:"查找原文 ↗",model:"生成简明回答 ↗",team:"开始协作解答 ↗"}[$("answer-mode").value];}
function syncWorkspace() {
  if(typeof syncResearchControls==="function")syncResearchControls();
  $("onboarding").hidden = !!state.snapshot;
  $("ask").disabled = !state.snapshot || state.asking || state.libraryLoading;
  if (!state.asking) $("ask").textContent = askLabel();
  for (const id of ["snapshot","demo","answer-mode","team-task","question","onboard-import","onboard-demo"]) $(id).disabled = state.asking || state.libraryLoading || state.uploading;
  document.querySelectorAll("[data-question]").forEach(button => button.disabled = state.asking);
  $("documents").disabled = state.asking || state.uploading || state.libraryLoading || workspace.switching;
  $("version-compare").disabled = state.snapshots.length < 2 || state.libraryLoading;
  $("delete-snapshot").disabled = !state.snapshot || state.asking || state.uploading || state.libraryLoading || academic.reviewing || workspace.matrixBusy || academic.fulltextBusy || academic.paperSearching;
  $("go-ask").disabled = !state.snapshot;
}
$("route-preview").onclick=()=>run($("route-preview"),async()=>{
  const question=$("question").value.trim();
  if(!question)throw new Error("请先填写问题。");
  const r=await api("route",{question});
  if(question===$("question").value.trim())$("route-result").textContent="自动模式预计采用 "+routeText(r);
});
$("question").addEventListener("input",()=>{$("route-result").textContent="";});
function updateModeHint() {
  $("route-result").textContent="";
  const mode = $("answer-mode").value;
  $("team-task-field").hidden = mode !== "team";
  $("team-task-hint").hidden = mode !== "team" || $("team-task").value === "qa";
  $("model-hint").textContent = mode === "extractive"
    ? "在本机查找并显示相关原文，不会调用模型。检索到的段落仍需要你判断是否回答了问题。" + (!state.modelReady ? " 如需自动整理答案，可在使用帮助中查看模型配置步骤。" : "")
    : mode === "auto"
      ? "问题和相关原文会发送到已配置的模型服务。简单问题直接回答，多条件问题按需补检，跨文献和冲突分析可触发多次付费调用。可先预览分流。"
    : mode === "agent"
      ? "单 Agent 可补检一次，最多调用模型两次。问题和相关片段会发送到模型服务。"
    : mode === "model"
      ? "会将本次问题和相关原文发给已配置的模型服务，产生调用费用。结果自动保存；关键结论请核对来源。"
      : "会通过五个协作角色多次请求已配置的模型服务，发送问题和相关原文，通常更慢、费用更高。最长约 10 分钟，可停止任务；多步核对不保证答案正确。";
  syncWorkspace();
}
$("answer-mode").onchange = updateModeHint;
$("team-task").onchange = updateModeHint;
$("onboard-import").onclick = () => switchPage("knowledge");
$("onboard-demo").onclick = () => $("demo").click();
$("go-ask").onclick = () => {switchPage("qa"); $("question").focus();};
async function loadSnapshots(preferred) {
  const project=selectedProject(),request=++state.libraryRequest;
  state.libraryLoading=true;syncWorkspace();
  $("document-list").replaceChildren(node("p","正在加载当前范围的文档…","hint"));
  try{
    const [items,all]=await Promise.all([api("snapshots"+(project?`?${new URLSearchParams({project_id:project})}`:"")),api("snapshots?include_deleted=true")]);
    if(request!==state.libraryRequest||project!==selectedProject())return;
    state.snapshots=items;state.allSnapshots=all;
    $("snapshot").replaceChildren();
    for(const id of ["version-base","version-candidate"]){$(id).replaceChildren();items.forEach(s=>$(id).append(new Option(snapshotLabel(s.id),s.id)));}
    $("version-diff").replaceChildren();
    if(items.length>1)$("version-base").value=items[1].id;
    $("library-scope").textContent=project?`仅显示“${workspace.project.title}”关联的文档版本。上传的文档会自动加入该项目。`:"显示全部可用文档版本；选择研究项目可只看该项目资料。";
    if(!items.length){
      state.snapshot="";$("snapshot").append(new Option(project?"该项目暂无文档，请上传或加入已有版本":"请先添加文档",""));
      localStorage.removeItem(snapshotStorageKey());$("snapshot-stats").replaceChildren();$("demo-suggestions").hidden=true;
      $("document-list").replaceChildren(node("p",project?"当前项目还没有文档。可以上传文件，或到“研究项目与全文”加入已有版本。":"还没有可用文档。请上传文件、试用示例，或恢复已删除版本。","hint"));
    }else{
      items.forEach(s=>$("snapshot").append(new Option(snapshotLabel(s.id),s.id)));
      const wanted=preferred||localStorage.getItem(snapshotStorageKey());
      state.snapshot=items.some(s=>s.id===wanted)?wanted:items[0].id;
      $("snapshot").value=state.snapshot;await showSnapshot();
    }
    renderDeletedSnapshots();
    if(typeof refreshAttachOptions==="function")refreshAttachOptions();
  }catch(error){
    if(request===state.libraryRequest){state.snapshot="";state.snapshots=[];$("snapshot").replaceChildren(new Option("文档加载失败，请刷新",""));$("snapshot-stats").replaceChildren();$("document-list").replaceChildren(node("p","当前范围未能加载；为避免误用其他项目资料，已清空选择。","error-note"));}
    throw error;
  }finally{if(request===state.libraryRequest){state.libraryLoading=false;syncWorkspace();}}
}
async function showSnapshot() {
  if (!state.snapshot) return;
  const ident=state.snapshot,request=state.libraryRequest,s = await api(`snapshots/${encodeURIComponent(ident)}`);
  if(ident!==state.snapshot||request!==state.libraryRequest)return;
  localStorage.setItem(snapshotStorageKey(),s.id); $("snapshot-stats").replaceChildren();
  const meta = state.snapshots.find(v => v.id === s.id);
  [["文档数量",s.documents.length],["原文总行数",s.documents.reduce((n,d)=>n+d.lines,0)],["版本保存时间",dateText(meta?.created)]].forEach(([label,value],i)=>{const box=node("div",undefined,`stat${i===2 ? " saved-date" : ""}`);box.append(node("small",label),node("strong",value));$("snapshot-stats").append(box);});
  $("demo-suggestions").hidden = !(s.documents.length === 10 && s.documents.some(d => d.source === "日志.md"));
  $("document-list").replaceChildren(table(["文档名称","行数","操作"],s.documents.map(d=>{
    const actions=node("div",undefined,"action-row"); actions.append(action("查看原文",()=>openSource(s.id,d.source)),action("版本信息",()=>showText("文档版本信息",`${d.source}\n${snapshotLabel(s.id)}\n\n内容校验值（SHA-256）：\n${d.version}`)),action("从此版本移除",async()=>{const result=await api(`snapshots/${s.id}/update`,{remove_sources:[d.source],project_id:selectedProject()});await reloadLibrary(result.snapshot_id);resetAnswerForSnapshot();toast("已保存不含该文档的新版本，并关联当前项目。旧版本与历史回答仍可查看。");}));return [d.source,d.lines,actions];
  })));
  syncWorkspace();
}
function resetAnswerForSnapshot(){
  state.answer=null;history.replaceState(null,"",location.pathname+location.search);
  const root=$("answer-result");root.classList.add("empty-state");root.replaceChildren(node("h2",state.snapshot?"文档已准备好，可以提问了":"当前范围还没有可用文档"),node("p",state.snapshot?"下一次提问会使用上方选择的文档版本。以前的回答仍可在历史记录找到。":"请上传文档、加入已有版本，或恢复已删除版本；历史回答仍保留。"));
}
$("snapshot").onchange = () => {state.snapshot=$("snapshot").value;resetAnswerForSnapshot();showSnapshot().catch(e=>toast(e.message));};
$("demo").onclick = () => run($("demo"),async()=>{const s=await api("demo",{project_id:selectedProject()});await reloadLibrary(s.snapshot_id);resetAnswerForSnapshot();toast(`已添加 ${s.documents} 份公开示例文档${selectedProject()?"并加入当前项目":""}。仅“查找原文”无需模型费用。`);});
$("documents").onchange = async event => {
  const files=[...event.target.files];if(!files.length)return;
  const snapshot=state.snapshot, merge=$("import-mode").value === "merge";
  state.uploading=true;syncWorkspace();$("import-status").textContent=`正在读取 ${files.length} 份文档，请稍候…`;
  try {
    if(files.length>200 || files.some(f=>f.size>2_000_000) || files.reduce((n,f)=>n+f.size,0)>10_000_000) throw new Error("选择的文件超过上限：每个 2 MB，最多 200 份，合计 10 MB。");
    if(files.some(f=>!/(\.md|\.txt)$/i.test(f.name)))throw new Error("此入口请选择 .md 或 .txt 文件；PDF/DOCX 请到“研究项目与全文”导入。");
    const decoder=new TextDecoder("utf-8",{fatal:true});
    let documents;
    try {documents=await Promise.all(files.map(async f=>({source:f.webkitRelativePath||f.name,text:decoder.decode(await f.arrayBuffer())})));}
    catch {throw new Error("无法按 UTF-8 读取文件。请在文本编辑器中另存为 UTF-8 后再导入。");}
    const result=await api(snapshot && merge ? `snapshots/${snapshot}/update` : "import",{documents,project_id:selectedProject()});
    await reloadLibrary(result.snapshot_id);resetAnswerForSnapshot();$("import-status").textContent=`已保存 ${files.length} 份文件${selectedProject()?"，已加入当前项目":""}。现在可以点击“去提问”；旧版本仍保留。`;toast("文档已保存，可以开始提问。");
  }catch(e){$("import-status").textContent=`未能导入：${e.message}`;toast(e.message);}
  finally{state.uploading=false;event.target.value="";syncWorkspace();}
};

document.querySelectorAll("[data-question]").forEach(b => b.onclick = () => {$("route-result").textContent=""; $("question").value = b.dataset.question; $("question").focus();});
$("cancel-answer").onclick = () => run($("cancel-answer"),async()=>{if(state.activeJob){await api(`jobs/${state.activeJob}/cancel`,{});$("team-progress").textContent="正在停止本次解答，已发送给模型的请求仍可能计费…";}});
$("ask-form").onsubmit = event => {event.preventDefault();run($("ask"),async()=>{
  const snapshot_id=requireSnapshot(), question=$("question").value.trim(), mode=$("answer-mode").value;
  if(!question)throw new Error("请先写下你想了解的问题。");
  state.asking=true;state.activeJob=null;syncWorkspace();$("ask").textContent="正在处理…";$("team-progress-box").hidden=true;
  try {
    let result=await api("ask",{snapshot_id,question,config:config("qa"),mode,task_type:mode==="team" ? $("team-task").value : "qa",project_id:selectedProject(),planning_mode:planningMode()});
    if(result.job_id){
      const jobId=result.job_id,started=Date.now();state.activeJob=jobId;$("team-progress-box").hidden=false;
      for(;;){
        const job=await api(`jobs/${jobId}`);
        const running=job.active_stages?.length ? job.active_stages.map(s=>teamStages[s]||"处理资料").join("、") : teamStages[job.stage]||statusNames[job.status]||"处理中";
        $("team-progress").textContent=(result.routing?routeText(result.routing)+" · ":"")+`协作解答：${running} · 已完成 ${job.completed||0} 个步骤`;
        if(job.status === "completed"){result=await api(`records/${job.result_id}`);break;}
        if(["failed","interrupted","cancelled"].includes(job.status)){if(job.result_id){result=await api(`records/${job.result_id}`);break;}throw new Error(job.error||"任务已停止，可在历史记录查看。");}
        if(Date.now()-started>(state.teamTimeout||660)*1000)throw new Error("解答仍在后台处理。请到“历史记录”查看进度，不必重复提交。");
        await new Promise(resolve=>setTimeout(resolve,800));
      }
    }
    if(state.snapshot !== result.snapshot_id)await loadSnapshots(result.snapshot_id);
    showAnswer(result);
  }finally{state.asking=false;state.activeJob=null;$("team-progress-box").hidden=true;syncWorkspace();}
});};
function overviewNotice(answer){
  const scope=answer.encoder?.document_scope;if(scope?.mode!=="document_overview")return "";
  const sources=new Map(answer.evidence.map(c=>[c.id,c.source])),cited=new Set();
  answer.answer.claims.forEach(claim=>claim.citations.forEach(c=>{if(sources.has(c.chunk_id))cited.add(sources.get(c.chunk_id));}));
  const counts=scope.reading_scope_counts||{};
  return `整体概览取材：候选覆盖 ${scope.covered_documents}/${scope.total_documents} 份文档；${answer.status==="success" ? `已发布内容引用 ${cited.size} 份` : "拟稿尚未发布"}。${counts.metadata_only ? `${counts.metadata_only} 份只有书目信息，不能据此概括方法与结果。` : ""}${counts.abstract ? `${counts.abstract} 份提供摘要，不代表已取得全文。` : ""}${counts.extracted_text_only ? `${counts.extracted_text_only} 份已导入 PDF/DOCX 提取正文，仍受本次片段覆盖和解析范围限制。` : ""}${scope.uncovered_sources?.length ? `本次范围上限内尚未覆盖 ${scope.uncovered_sources.length} 份，请分批处理。` : ""}候选覆盖不等于逐篇全文阅读或事实核实。`;
}
function routeText(r) {
  const kind=r.strategy==="parallel_readers"?"并行查证":{research:"跨文档调研",implementation:"实施方案",qa:"文档问答"}[r.task_type]||r.task_type;
  return [modeNames[r.mode],kind,r.reason].join(" · ");
}
function answerText(answer){
  if(answer.task_type==="evidence_matrix")return JSON.stringify(answer.matrix,null,2);
  if(answer.task_type==="article_review")return articleReviewText(answer);
  const lines=["SciTrace LangChain · 已保存的问答","",`问题：${answer.question}`,`回答方式：${modeNames[answer.answer_mode]||answer.answer_mode}`,`结果：${statusNames[answer.status]||answer.status}`,""];
  if(answer.routing)lines.push("自动分流 · "+routeText(answer.routing),"引用文档 "+answer.routing.cited_sources.join(" / "),"");
  if(answer.recovery)lines.push("说明：本记录由原运行输出恢复，未重新生成。模型用量与原记录共享，不应重复累加。","");
  if(answer.answer.abstain)lines.push(answer.status==="success" ? "当前资料没有足够信息形成回答。" : "本次解答未完成，未发布答案；运行记录已保存。","");
  if(answer.status!=="success" && readableFailure(answer))lines.push(`原因：${readableFailure(answer)}`,"");
  if(answer.error)lines.push(`运行诊断：${answer.error}`,"");
  if(overviewNotice(answer))lines.push(overviewNotice(answer),"");
  const sources=new Map(answer.evidence.map(c=>[c.id,c]));
  if(answer.report && answer.status==="success"){
    const r=answer.report;lines.push(`任务：${taskNames[answer.task_type]}`,`报告：${r.title}`,"问题与证据覆盖：");
    r.coverage.forEach(c=>lines.push(`${r.subquestions.find(q=>q.id===c.facet_id)?.question}：${coverageNames[c.status]}`));
    if(r.gaps?.length)lines.push("尚缺信息：",...r.gaps);
    if(r.checks?.length)lines.push("待核实的检查问题（不是已证实结论）：",...r.checks);
    r.conflicts.forEach(c=>{lines.push(`可能冲突（请核对版本与条件）：${c.description}`);c.citations.forEach(s=>lines.push(`来源：${sources.get(s.chunk_id).source}`,`原文：${s.quote}`));});
    lines.push("");
  }
  answer.answer.claims.forEach((claim,i)=>{lines.push(`${i+1}. ${claim.section ? `[${claim.section} · ${claim.kind==="recommendation" ? "建议" : "文档事实"}] ` : ""}${claim.text}`);claim.citations.forEach(c=>{const source=sources.get(c.chunk_id);lines.push(`来源：${source.source}，第 ${source.start_line}–${source.end_line} 行`,...(answer.answer_mode === "extractive" && c.quote === claim.text ? [] : [`原文：${c.quote}`]));});lines.push("");});
  lines.push(`原运行用时：${(answer.latency_ms/1000).toFixed(1)} 秒`,`模型请求：${answer.usage.model_calls ?? "未报告"} 次`,`Token 用量：${answer.usage.total_tokens ?? "未报告"}`,"","请核对原文与适用条件；引用匹配不保证结论正确。","导出内容包含问题和引用原文，分享前请检查是否含有私有资料。");
  if(feedbackText(answer))lines.push("",feedbackText(answer));
  return lines.join("\n");
}
function saveBlob(name,blob){const url=URL.createObjectURL(blob),a=node("a");a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
function readableFailure(answer){
  if(answer.status === "cancelled")return "本次解答已停止，已保存可用的运行记录。已经发给模型服务的请求仍可能计费。";
  if(answer.status === "blocked")return "本次答案未通过来源或内容核对，未作为正式回答发布。请查看原文，补充资料或缩小问题范围。";
  if(answer.status === "provider_error")return "模型服务未能完成本次回答。你可以先用“查找原文”，或请服务维护人员检查账户和模型配置。";
  if(answer.status === "team_error"){
    const code=answer.team?.failure?.code;
    if(code==="invalid_task_mutation")return "协作任务的配置或依赖不符合执行约束，已停止。这次是执行流程故障；请更新并重启服务后重新提问。";
    if(code==="invalid_handoff")return "角色提交的结果格式未通过校验，后续任务已停止。已有原文与记录保留，请查看运行详情。";
    if(code==="provider_error")return "模型服务请求失败，未收到可用响应，协作已停止。请查看运行详情中的 HTTP 状态或联系维护人员检查接口。";
    if(code==="output_truncated")return "生成内容达到单次响应的长度上限，已停止，未发布截断答案。这与总 Token 预算不同；请查看运行详情中的角色与输出上限。";
    return ["global_budget","stage_budget","role_budget"].includes(code) ? "协作解答达到设置的用量或执行上限，已停止。可以先查看原文，或让维护人员检查运行详情。" : "本次协作解答未能完成，已有记录已保留。可以先查看原文；具体原因见下方运行详情。";
  }
  return answer.answer.abstain ? "现有文档没有提供足够信息。请换用文档中的具体词语，或补充资料后再问。" : "";
}
async function checkSources(answer){
  const r=await api(`replay/${answer.id}`,{});
  const chain=r.reader_chain_valid==null?[]:[r.reader_chain_valid?"读者选句与汇总引用一致":"读者选句与汇总引用不一致"];
  showText("核对已保存的来源",[`原文引用检查：${r.gate.ok ? "通过" : "未通过"}`,...chain,
    `与保存时的检查结果：${r.matches_saved_gate ? "一致" : "不一致"}`,`本地记录完整性：${r.audit.ok ? "通过" : "未通过"}`,
    "","本次仅核对已保存的文档与引用，不请求模型、不重新生成答案。","这项检查不能证明结论、否定关系、单位或条件一定正确，请结合原文判断。"].join("\n"));
}
function showAnswer(answer){
  if(answer.task_type==="evidence_matrix")return showMatrix(answer);
  if(answer.task_type==="article_review")return showArticleReview(answer);
  state.answer=answer;history.replaceState(null,"",`#answer=${encodeURIComponent(answer.id)}`);
  const root=$("answer-result");root.classList.remove("empty-state");root.replaceChildren();
  const top=node("div",undefined,"answer-top"),title=node("div");title.append(node("div",modeNames[answer.answer_mode]||"已保存的问答","eyebrow"),node("h2",answer.answer.abstain ? "本次没有可发布的回答" : answer.answer_mode === "extractive" ? "找到这些相关原文" : "回答与出处"));
  top.append(title,node("span",statusNames[answer.status]||answer.status,"tag"));root.append(top,node("p",`问题：${answer.question}`,"answer-question"));
  if(answer.routing){
    const r=answer.routing;
    root.append(node("p","自动分流 · "+routeText(r),"notice"));
    const details=["引用 "+r.cited_sources.length+" 份文档"];
    if(r.reader_count)details.push("找到原文的检索分支 "+r.readers_with_quotes+"/"+r.reader_count);
    if(r.roles_called.length)details.push("实际调用 "+r.roles_called.length+" 个协作角色");
    if(r.total_facets)details.push("证据充分的子问题 "+r.supported_facets+"/"+r.total_facets);
    if(r.reviewed)details.push("审稿通过");
    if(r.reader_count && answer.team?.reader_searches?.length){
      root.append(table(["查证任务","检索范围","提交给读者的行数","选中行数"],answer.team.reader_searches.map(s=>[
        s.focus,s.source||"当前文档库",s.provided_lines==null?"未记录":String(s.provided_lines),String(s.selected?.length||0)
      ])));
      const hints=answer.team.reader_searches.flatMap(s=>s.expansion||[]);
      if(hints.length)root.append(node("p","跨语言检索补充词 · "+[...new Set(hints)].join("、"),"hint"));
    }
    root.append(node("p",details.join(" · "),"hint"));
  }
  if(answer.tool_trace?.length)root.append(node("p",answer.tool_trace.map(t=>t.duplicate?"已跳过重复检索":"补检新增 "+t.added_ids.length+" 个片段").join(" · "),"hint"));
  if(answer.answer_mode === "extractive" && !answer.answer.abstain)root.append(node("p","以下是检索命中的原文，未由模型整理。请判断这些段落是否回答了你的问题。","notice"));
  const failure=readableFailure(answer);if(failure)root.append(node("p",failure,"error-note"));
  if(answer.recovery)root.append(node("p","这条回答由之前运行的完整结果恢复，未重新生成答案。下方用量属于原运行，与原记录共享，不应重复累加。","notice"));
  if(answer.team?.is_simulated)root.append(node("p","这是一条测试记录，模型输出为显式测试替身，不代表真实模型解答。","error-note"));
  root.append(node("p",`来自${snapshotLabel(answer.snapshot_id)}。更新文档不会改动这条记录。`,"hint"));
  if(overviewNotice(answer))root.append(node("p",overviewNotice(answer),"notice"));
  const evidence=new Map(answer.evidence.map(c=>[c.id,c]));
  if(answer.report && answer.status==="success"){
    const r=answer.report;root.append(node("h2",r.title),node("p",`${taskNames[answer.task_type]} · 文档支持情况由 Agent 判断，仍需结合原文核对。`,"hint"));
    root.append(table(["本次拆解的问题","证据情况"],r.coverage.map(c=>[r.subquestions.find(q=>q.id===c.facet_id)?.question||c.facet_id,coverageNames[c.status]])));
    if(r.gaps?.length)root.append(node("p",`尚缺信息：${r.gaps.join("；")}`,"notice"));
    if(r.checks?.length){const details=disclosure("需要继续核实的问题");r.checks.forEach(t=>details.append(node("p",t)));details.append(node("p","以上是检查问题，不是已证实的风险结论。","hint"));root.append(details);}
    r.conflicts.forEach(c=>{const details=disclosure(`可能冲突：${c.description}`);c.citations.forEach(cite=>{const s=evidence.get(cite.chunk_id);details.append(action(`${s.source} · 查看原文`,()=>openSource(answer.snapshot_id,s.source,s.start_line,s.end_line)),node("p",cite.quote,"quote"));});root.append(details);});
    root.append(node("p",`本地检索 ${r.search_trace.length} 次，针对缺口补查 ${r.followup_queries.length} 个问题。未搜索外网；实施方案仅供核对，不会执行配置或命令。`,"hint"));
  }
  answer.answer.claims.forEach(claim=>{
    const item=node("div",undefined,"claim");if(claim.section)item.append(node("h3",`${claim.section} · ${claim.kind==="recommendation" ? "建议" : "文档事实"}`));if(answer.answer_mode !== "extractive")item.append(node("p",claim.text));
    claim.citations.forEach(c=>{const source=evidence.get(c.chunk_id),quote=node("div",undefined,"citation"),link=action(`${source.source} · 第 ${source.start_line}–${source.end_line} 行 ↗`,()=>openSource(answer.snapshot_id,source.source,source.start_line,source.end_line));link.className="source";quote.append(link,node("p",c.quote,answer.answer_mode === "extractive" ? "quote expanded-quote" : "quote"));item.append(quote);});root.append(item);
  });
  const resources=node("div",undefined,"resource-row");resources.append(node("span",`用时 ${(answer.latency_ms/1000).toFixed(1)} 秒`),node("span",`参考 ${answer.evidence.length} 段原文`),node("span",answer.answer_mode === "extractive" ? "无模型调用费用" : "使用了模型服务 · 用量见运行详情"));root.append(resources);
  const actions=node("div",undefined,"action-row");actions.append(action("复制回答",async()=>{await navigator.clipboard.writeText(answerText(answer));toast("已复制回答及来源；分享前请检查是否含私有资料。");}),action("下载回答（TXT）",()=>saveBlob("scitrace-answer.txt",new Blob(["\uFEFF",answerText(answer)],{type:"text/plain;charset=utf-8"}))),action("核对来源",()=>checkSources(answer)));root.append(actions);
  if(answer.team){const t=answer.team;root.append(node("p",`协作核对：${t.review?.approved && t.final_decision?.approved && answer.status === "success" ? "内容审查与发布检查已通过" : "本次未完成全部发布检查"}。关键结论仍请核对原文。`,"hint"));}
  const technical=disclosure("运行详情与高级导出");
  if(answer.team?.output_policy?.role_max_output_tokens){const caps=answer.team.output_policy.role_max_output_tokens;technical.append(node("p",`单次响应输出上限：整理答案 ${caps.writer_agent} Token、独立核对 ${caps.auditor_agent} Token。这不是实际消耗或新增总预算；真实用量以提供方回执为准。`,"hint"));}
  if(answer.quote_bindings?.length)technical.append(node("p",`${answer.quote_bindings.length} 处引文通过唯一原文位置恢复了原始标点或空白。原始 Writer 交接与定位回执保留；结论未由程序改写，内容仍须独立核对。`,"hint"));
  if(answer.error)technical.append(node("p",answer.error,"error-note"));
  if(!answer.gate.ok)technical.append(node("p",answer.gate.errors.map(e=>e.message).join("；"),"error-note"));
  const usage=answer.usage;technical.append(metricBar([["模型请求",usage.model_calls ?? "未报告"],["Token 用量",usage.total_tokens ?? "未报告"],["已观察 Token",usage.observed_total_tokens ?? usage.total_tokens ?? "未报告"]]),node("p",`${methods[answer.config.method]} / K${answer.config.top_k} · ${answer.snapshot_id} · ${answer.id}`,"hint"));
  renderFeedback(technical,answer);
  if(answer.team){
    const team=answer.team;technical.append(node("h2","协作角色与用量"),table(["Agent / 职责","请求次数","Token","模型耗时"],(team.roles||[]).map(r=>[teamRoles[r.role]||r.name,r.model_calls,r.total_tokens ?? "未报告",r.seconds == null ? "未报告" : `${r.seconds.toFixed(2)} s`])));
    const parallel=team.parallel||{};technical.append(node("p",`${team.backend==="parallel_readers_v1"?"并行查证":"Evidence / Analyst"} 任务重叠 ${(parallel.task_overlap_ms||0).toFixed(0)} ms · 实际模型请求重叠：${parallel.model_calls_actually_overlapped ? "已观察到" : "本次未观察到"}${parallel.peak_parallel_specialist_requests!=null ? ` · 专员请求并行峰值 ${parallel.peak_parallel_specialist_requests}` : ""}。`,"hint"));
    const intervals=Object.entries(parallel.task_intervals||{});if(intervals.length)technical.append(table(["任务","开始","完成"],intervals.map(([s,t])=>[teamStages[s]||s,`${((t.started_ms||0)/1000).toFixed(2)} s`,t.completed_ms == null ? "未完成" : `${(t.completed_ms/1000).toFixed(2)} s`])));
    if(team.review?.findings?.length)technical.append(node("p",team.review.findings.join("；"),"error-note"));
    technical.append(action("查看完整协作记录",()=>showDetails("协作运行记录",team)));
  }
  const advancedActions=node("div",undefined,"action-row");advancedActions.append(action("导出问答 JSON",()=>download(`${answer.id}.json`,answer)),action("导出证据关系 JSON",async()=>download(`${answer.id}-graph.json`,await api(`graph/${answer.id}`))),action("复制本机记录链接",async()=>{await navigator.clipboard.writeText(location.href);toast("已复制，仅适用于运行同一工作区的本机，不是公开分享链接。");}));technical.append(advancedActions);
  answer.evidence.forEach(c=>{
    const ranking=Number.isFinite(c.score) ? `检索分数 ${c.score.toFixed(6)} · BM25 ${Number.isFinite(c.bm25_score) ? c.bm25_score.toFixed(3) : "未提供"} · LSA ${Number.isFinite(c.dense_score) ? c.dense_score.toFixed(3) : "未提供"}` : "整体概览覆盖选材 · 未使用检索分数";
    technical.append(disclosure(`${c.source} · 第 ${c.start_line}–${c.end_line} 行`,node("pre",`${ranking}\n\n${c.text}`)));
  });root.append(technical,node("p","有出处有助于核对，不代表结论一定正确。分享回答或备份前，请检查其中是否包含私有资料。","hint"));
}
$("cases").onchange = async event => {
  try {const file = event.target.files[0]; if (!file) {state.cases = null; return;} if (file.size > 5_000_000) throw new Error("题集最大 5 MB。"); const rows = (await file.text()).replace(/^\uFEFF/, "").split(/\r?\n/).filter(s => s.trim()).map(line => JSON.parse(line)); if (!rows.length || rows.length > 300) throw new Error("题集需包含 1–300 个问题。"); state.cases = rows; $("case-label").textContent = `${file.name} · ${rows.length} 题`;} catch (e) {state.cases = null; event.target.value = ""; $("case-label").textContent = "示例文档专用题集"; toast(`题集读取失败：${e.message}`);}
};
$("eval-form").onsubmit = event => {event.preventDefault(); run($("start-eval"), async () => {
  const request = {snapshot_id: requireSnapshot(), config: config("eval")}; if (state.cases) request.cases = state.cases;
  const job = await api("evaluations", request); $("job-progress").hidden = false;
  const start = Date.now();
  for (;;) {
    const progress = await api(`jobs/${job.job_id}`); $("job-label").textContent = `${statusNames[progress.status]||progress.status} · ${progress.completed || 0} / ${progress.total || "待定"}`; $("job-progress").querySelector("progress").value = progress.total ? 100*progress.completed/progress.total : 0;
    if (progress.status === "completed") {await refreshEvaluations(); toast("评测完成，可在实验记录查看详情或比较。"); break;}
    if (["failed", "interrupted", "cancelled"].includes(progress.status)) throw new Error(progress.error || "任务已取消");
    if (Date.now()-start > 180000) throw new Error(`任务仍在运行：${job.job_id}。稍后刷新实验记录。`);
    await new Promise(resolve => setTimeout(resolve, 500));
  }
});};
async function refreshEvaluations() {
  const previousBaseline = $("baseline").value, previousCandidate = $("candidate").value;
  state.evaluations = await api("evaluations"); const items = state.evaluations;
  $("evaluation-list").replaceChildren(); $("baseline").replaceChildren(); $("candidate").replaceChildren();
  if (!items.length) {$("evaluation-list").append(node("p", "还没有完成的评测。", "muted")); return;}
  items.forEach(r => {const text = `${methods[r.config.method]} K${r.config.top_k} · ${short(r.id)} · ${short(r.snapshot_id)}`; $("baseline").append(new Option(text, r.id)); $("candidate").append(new Option(text, r.id));});
  if (items.some(r => r.id === previousBaseline)) $("baseline").value = previousBaseline;
  else if (items.length > 1) $("baseline").value = items[1].id;
  if (items.some(r => r.id === previousCandidate)) $("candidate").value = previousCandidate;
  const rows = items.map(r => {
    const actions = node("div", undefined, "action-row"); actions.append(action("详情", async () => showDetails(`实验 ${short(r.id)}`, await api(`records/${r.id}`))), action("JSON ↓", async () => download(`${r.id}.json`, await api(`records/${r.id}`))));
    return [`${methods[r.config.method]} / K${r.config.top_k}`, short(r.snapshot_id), r.metrics.queries, pct(r.metrics.reference_coverage), pct(r.metrics.hit), (r.metrics.reciprocal_rank ?? 0).toFixed(3), (r.metrics.ndcg ?? 0).toFixed(3), `${r.metrics.p95_latency_ms.toFixed(0)} ms`, actions];
  });
  $("evaluation-list").append(table(["配置", "快照", "题数", "证据覆盖", "Hit@K", "MRR@K", "nDCG@K", "P95", "记录"], rows));
}
$("refresh-evals").onclick = () => run($("refresh-evals"), refreshEvaluations);
$("compare-form").onsubmit = event => {event.preventDefault(); run($("compare"), async () => {
  if (!$("baseline").value || !$("candidate").value) throw new Error("请先完成两次评测。");
  if ($("baseline").value === $("candidate").value) throw new Error("请选择两条不同实验记录。");
  const c = await api("compare", {baseline_id: $("baseline").value, candidate_id: $("candidate").value}); const root = $("comparison"); root.replaceChildren(metricBar([["平均覆盖率变化", `${(c.mean_coverage_difference*100).toFixed(1)} pp`], ["改善 / 持平 / 退化", `${c.wins} / ${c.ties} / ${c.losses}`], ["新漏检 / 补回", `${c.newly_missed} / ${c.rescued}`]]));
  root.append(node("p", `95% 配对区间：[${(c.ci95[0]*100).toFixed(1)}, ${(c.ci95[1]*100).toFixed(1)}] pp · ${c.bootstrap_samples} 次 bootstrap · ${c.same_snapshot ? "相同" : "不同"}文档快照。`, "hint"));
  if (c.regressions.length) root.append(table(["退化题目", "基线覆盖", "候选覆盖"], c.regressions.map(r => [r.question, pct(r.baseline_coverage), pct(r.candidate_coverage)]))); else root.append(node("p", "本次比较没有发现参考证据覆盖率下降的问题。", "muted"));
  root.append(action("导出完整比较 JSON", () => download(`${c.id}.json`, c)), node("p", "区间仅反映当前题集的问题抽样不确定性。检索指标不等同于生成答案质量。", "hint"));
});};
async function init(){
  try{
    const status=await api("status");state.modelReady=status.model.configured;state.teamReady=status.team?.available;
    $("app-version").textContent=`v${status.version}`;
    $("model-status").textContent=status.model.configured ? status.model.model+" · 按需计费" : "查找原文可用 · 无模型费用";
    for(const option of $("answer-mode").options){
      option.disabled=option.value!=="extractive" && (!state.modelReady || (option.value==="team"&&!state.teamReady));
    }
    $("answer-mode").value=state.modelReady?"auto":"extractive";
    state.teamTimeout=(status.team?.limits?.timeout_seconds||600)+30;updateModeHint();
    syncAcademic();
    const id=new URLSearchParams(location.hash.slice(1)).get("answer");
    await initResearchWorkspace();if(id)await openAnswer(id);
  }catch(e){$("model-status").textContent="暂时无法连接服务";toast("暂时无法连接本机服务。请检查启动窗口是否仍在运行，再刷新页面。");}
}

async function openAnswer(id) {
  const answer = await api(`records/${encodeURIComponent(id)}`);
  if (!id.startsWith("answer_")) throw new Error("需要问答记录 ID");
  const project=answer.project_id||"";
  if($("research-project").value!==project&&[...$("research-project").options].some(o=>o.value===project)){
    $("research-project").value=project;await chooseProject();
  }
  if(answer.task_type==="evidence_matrix"){showMatrix(answer);return;}
  if(answer.task_type==="article_review"){
    await refreshManuscripts();loadManuscript(await api(`manuscripts/${answer.manuscript_id}`));
    $("article-reference").value=answer.snapshot_id||"";showArticleReview(answer);
    $("article-review-result").scrollIntoView({behavior:"smooth",block:"start"});return;
  }
  await loadSnapshots(answer.snapshot_id); $("question").value = answer.question;
  $("qa-method").value = answer.config.method; $("qa-k").value = answer.config.top_k; $("qa-weight").value = answer.config.bm25_weight;
  switchPage("qa"); showAnswer(answer); $("answer-result").scrollIntoView({behavior:"smooth", block:"start"});
}
async function openSource(snapshot, source, start=1, end=null) {
  state.source = {snapshot, source, highlightStart:start, highlightEnd:end || 0};
  await showSourcePage(Math.max(1, start-5)); $("source-dialog").showModal();
}
async function showSourcePage(start) {
  const source = state.source;
  const data = await api(`snapshots/${source.snapshot}/document?${new URLSearchParams({source:source.source, start, end:start+199})}`);
  state.sourcePage = data; $("source-title").textContent = data.source;
  $("source-meta").textContent = `${snapshotLabel(data.snapshot_id)} · 第 ${data.start}–${data.end} 行，共 ${data.total_lines} 行`;
  if(data.origin){
    const locations=(data.locations||[]).map(l=>l.kind==="page"?`PDF 第 ${l.number} 页` : l.kind==="table_row"?`Word 表 ${l.table} 第 ${l.number} 行`:`Word 段落 ${l.number}`).join("；");
    $("source-meta").append(document.createTextNode(` · ${data.origin.filename} · ${locations} · 仅提取文本，需核对原文件 `),
      action("下载原文件",()=>window.open(`/api/fulltext/${data.origin.fulltext_id}/original`,"_blank","noopener")));
  }
  $("source-version").textContent = `文档版本 SHA-256：${data.version} · ${data.snapshot_id}`; $("source-lines").replaceChildren();
  data.lines.forEach(line => {const row = node("div", undefined, "source-line"+(line.number >= source.highlightStart && line.number <= source.highlightEnd ? " highlight" : "")); row.append(node("span", line.number, "line-number"), node("span", line.text || " ")); $("source-lines").append(row);});
  $("source-prev").disabled = data.start === 1; $("source-next").disabled = data.end >= data.total_lines;
}
$("close-source").onclick = () => $("source-dialog").close();
async function changeSourcePage(start) {
  $("source-prev").disabled = true; $("source-next").disabled = true;
  try {await showSourcePage(start);} catch (e) {toast(e.message || String(e));}
  finally {
    const page = state.sourcePage;
    $("source-prev").disabled = !page || page.start === 1;
    $("source-next").disabled = !page || page.end >= page.total_lines;
  }
}
$("source-prev").onclick = () => changeSourcePage(Math.max(1,state.sourcePage.start-200));
$("source-next").onclick = () => changeSourcePage(state.sourcePage.end+1);
$("version-form").onsubmit = event => {event.preventDefault(); run($("version-compare"), async () => {
  const result = await api(`snapshot-diff?${new URLSearchParams({baseline:$("version-base").value,candidate:$("version-candidate").value})}`);
  const labels = {added:"新增", removed:"移除", modified:"修改", unchanged:"未变"};
  $("version-diff").replaceChildren(metricBar(Object.entries(result.summary).map(([k,v]) => [labels[k],v])), table(["文档","变化"],result.documents.map(d => [d.source,labels[d.change]])));
});};
async function refreshJobs() {
  const jobs = await api("jobs");
  if (!jobs.length) {$("task-list").replaceChildren(node("p","暂时没有后台任务。协作解答或检索评测开始后，会在这里显示。","muted"));return;}
  $("task-list").replaceChildren(table(["任务","状态","进度","操作"],jobs.map(job => {
    const actions = node("div",undefined,"action-row");
    if (["queued","running","cancelling"].includes(job.status)) actions.append(action("取消任务",async () => {await api(`jobs/${job.id}/cancel`,{}); await refreshJobs();}));
    if (job.result_id) actions.append(action("查看结果",() => job.result_id.startsWith("answer_") ? openAnswer(job.result_id) : api(`records/${job.result_id}`).then(r => showDetails("评测结果",r))));
    actions.append(action("详情",async () => showDetails("后台任务",await api(`jobs/${job.id}`))));
    return [job.kind === "team" ? job.question : "离线检索评测", statusNames[job.status]||job.status, `${job.completed||0}/${job.total||"—"} ${teamStages[job.stage]||""}`,actions];
  })));
}
async function refreshHistory() {
  await refreshJobs();
  const params = new URLSearchParams({q:$("history-query").value, mode:$("history-mode").value, status:$("history-status").value, limit:20, offset:state.historyOffset});
  const result = await api(`answers?${params}`); state.historyTotal = result.total;
  $("history-count").textContent = `${result.total} 条记录 · 第 ${Math.floor(state.historyOffset/20)+1} 页`;
  $("history-prev").disabled = state.historyOffset === 0; $("history-next").disabled = state.historyOffset+20 >= result.total;
  if (!result.items.length) {$("history-list").replaceChildren(node("p","没有符合条件的记录。问答和评测生成的摘录均保留在工作区。","muted"));return;}
  $("history-list").replaceChildren(table(["问题","时间","回答方式 / 结果","模型用量","操作"],result.items.map(answer => [node("div",answer.question,"history-question"),dateText(answer.created),`${modeNames[answer.answer_mode]} · ${statusNames[answer.status]||answer.status}`,answer.answer_mode === "extractive" ? "无模型费用" : `${answer.usage?.total_tokens ?? "未报告"} Token`,action("打开记录 ↗",()=>openAnswer(answer.id))])));
}
$("refresh-history").onclick = () => run($("refresh-history"),refreshHistory);
$("history-form").onsubmit = event => {event.preventDefault();state.historyOffset=0;run($("history-search"),refreshHistory);};
$("history-prev").onclick = () => {state.historyOffset=Math.max(0,state.historyOffset-20);refreshHistory().catch(e=>toast(e.message));};
$("history-next").onclick = () => {state.historyOffset+=20;refreshHistory().catch(e=>toast(e.message));};
async function refreshSystem() {
  const s = await api("status"); state.diagnostics = s;
  const rows = [["应用版本",s.version],["模型",s.model.configured ? `${s.model.model} · 已填写配置（尚未探测账户）` : "未配置；原文摘录和离线评测可用"],["运行框架",s.team.available ? "LangChain / LangGraph 已安装；真实模型调用待运行确认" : "依赖未安装；首次运行 start.ps1 -Setup"],["文档快照",s.workspace.snapshots],["问答 / 评测",`${s.workspace.records.answer||0} / ${s.workspace.records.evaluation||0}`],["Team 请求 / 时限",`${s.team.limits.max_calls} 次尝试 / ${s.team.limits.timeout_seconds} 秒`],["数据位置","启动脚本默认：应用目录/.scitrace-langchain（仅本机）"],["支持格式","MD / TXT；研究项目入口另支持 PDF 文本层 / DOCX"]];
  rows.splice(6, 0, ["Team 调度", "单一LangGraph Team · scheduled 依赖图 · 完成事件自动流转"], ["角色请求上限", `Leader ${s.team.limits.leader_calls ?? 32} 次 / 每位专员 ${s.team.limits.specialist_calls ?? 10} 次；仍受全局上限约束`]);
  $("user-status").textContent = s.model.configured ? `查找原文已可用，模型配置已填写，可尝试简明回答。${s.team.available ? "协作解答入口也已准备。" : "协作解答需由维护人员准备运行环境。"} 模型账户权限尚未探测，使用模型可能计费，选择回答方式时可查看说明。` : "查找原文已可用，无需模型账户。需要自动整理答案时，请按完整说明书中的步骤配置模型。"; $("system-status").replaceChildren(table(["项目","状态"],rows));
  $("role-guide").replaceChildren(table(["角色","负责的工作"],[["Research Leader","创建受限任务依赖图、接收完成事件、作最终发布决定"],["Evidence Agent","筛选证据、标注覆盖、提出缺口补查并重评"],["Retrieval Analyst","复杂任务拆解子问题，解释实测检索结果及局限"],["Writer Agent","写带引用的答案或分节报告，区分事实与建议，保留缺口并修订一次"],["Auditor Agent","独立排查潜在冲突，再检查报告支持关系、条件、单位和遗漏"]]));
}
$("refresh-system").onclick = () => run($("refresh-system"),refreshSystem);
$("export-diagnostics").onclick = () => run($("export-diagnostics"),async () => {await refreshSystem();download("scitrace-langchain-status.json",state.diagnostics);});
$("download-backup").onclick = () => run($("download-backup"),async()=>{
  $("backup-status").textContent="正在准备备份，请稍候…";
  try {const response=await fetch("/api/backup",{method:"POST",headers:{"Content-Type":"application/json"},body:"{}"});if(!response.ok){let error;try{error=await response.json();}catch{}throw new Error(error?.detail||"备份未能完成，请稍后重试。");}
    const blob=await response.blob();saveBlob("scitrace-langchain-backup.sqlite3",blob);$("backup-status").textContent=`已准备备份（${Math.ceil(blob.size/1024)} KB），请确认浏览器已下载。包含文档和历史，不包含模型密钥。`;
  }catch(e){$("backup-status").textContent="备份未完成，当前文档和记录仍保留。";throw e;}
});
window.addEventListener("hashchange",() => {const id = new URLSearchParams(location.hash.slice(1)).get("answer");if(id && id !== state.answer?.id) openAnswer(id).catch(e=>toast(e.message));});
setInterval(() => {if(state.page === "history" && document.visibilityState === "visible") refreshJobs().catch(()=>{});},4000);
document.addEventListener("DOMContentLoaded",init,{once:true});

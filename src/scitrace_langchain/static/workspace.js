"use strict";
const workspace={project:null,details:null,referenceChoices:[],matrixJob:null,matrixBusy:false,switching:false};
const selectedProject=()=>workspace.project?.id||null;
const cellStatus={extracted:"有来源的提取",not_found:"提供片段中未找到",conflict:"存在待核查冲突"};

async function initResearchWorkspace(){
  const [projects,fields]=await Promise.all([api("projects"),api("matrix/fields")]);
  $("research-project").replaceChildren(new Option("全部文档 · 未选择项目",""));
  projects.forEach(p=>$("research-project").append(new Option(p.title,p.id)));
  $("matrix-fields").value=fields.map(f=>`${f.label} | ${f.question}`).join("\n");
  const previous=localStorage.getItem("scitrace-project");
  if(projects.some(p=>p.id===previous))$("research-project").value=previous;
  await chooseProject();
}
async function referenceOptions(){
  const project=selectedProject();
  if(project){const detail=await api(`projects/${project}`);if(project===selectedProject())workspace.details=detail;}
  return await api("snapshots"+(project?`?${new URLSearchParams({project_id:project})}`:""));
}
async function chooseProject(){
  if(workspace.switching||state.asking||state.uploading||academic.reviewing||workspace.matrixBusy||academic.fulltextBusy||academic.paperSearching)throw new Error("请等待当前导入、解答、审校、矩阵、检索或全文获取任务完成再切换项目。");
  const ident=$("research-project").value;
  workspace.switching=true;syncResearchControls();
  try{
  workspace.project=ident ? await api(`projects/${ident}`) : null;workspace.details=workspace.project;
  localStorage.setItem("scitrace-project",ident);
  $("project-note").textContent=workspace.project ? `主题：${workspace.project.topic} · 文档列表仅显示本项目` : "显示全部可用文档；新上传不归属项目。";
  if(workspace.project)$("paper-topic").value=workspace.project.topic;
  $("matrix-result").replaceChildren();$("article-review-result").replaceChildren();
  await refreshProject();await loadSnapshots();resetAnswerForSnapshot();await refreshManuscripts();await refreshMatrixReferences();await refreshPapers();
  $("paper-results").replaceChildren(node("p","输入主题查询，或打开当前范围的历史检索记录。","hint"));
  }finally{workspace.switching=false;syncWorkspace();}
}
async function refreshProject(){
  const root=$("project-references"),history=$("project-history");root.replaceChildren();history.replaceChildren();workspace.referenceChoices=[];
  if(!selectedProject()){root.append(node("p","先创建或选择一个研究项目。"));refreshAttachOptions();return;}
  const ident=selectedProject(),p=await api(`projects/${ident}`);if(ident!==selectedProject())return;workspace.details=p;
  p.references.forEach(r=>{
    const label=node("label"),box=node("input");box.type="checkbox";box.checked=true;
    label.append(box,document.createTextNode(" "+r.sources.map(s=>s.split("/").pop()).join("、")));
    root.append(label);workspace.referenceChoices.push([r.snapshot_id,box]);
  });
  if(!p.references.length)root.append(node("p","还没有项目参考资料。可导入全文，或把历史参考版本加入项目。","hint"));
  const rows=[];
  for(const m of p.members.slice(-30).reverse()){
    if(m.target_kind==="snapshot")continue;
    rows.push([m.target_kind,action("打开记录",async()=>{
      const r=await api(`records/${m.target_id}`);
      if(m.target_kind==="manuscript"){loadManuscript(r);switchPage("manuscripts");}
      else if(r.task_type==="evidence_matrix"||m.target_kind==="matrix_revision")showMatrix(r);
      else if(m.target_kind==="answer")await openAnswer(r.id);
      else if(m.target_kind==="paper_search"){showPaperSearch(r);switchPage("papers");}
      else showDetails("项目资料记录",r);
    })]);
  }
  history.append(rows.length ? table(["类型","操作"],rows) : node("p","还没有项目记录。","muted"));
  refreshAttachOptions();
}
$("research-project").onchange=()=>chooseProject().catch(e=>{$("research-project").value=selectedProject()||"";toast(e.message);});
$("manage-projects").onclick=()=>switchPage("projects");
$("refresh-project").onclick=()=>run($("refresh-project"),()=>reloadLibrary(state.snapshot));
$("project-form").onsubmit=e=>{e.preventDefault();run($("create-project"),async()=>{
  const p=await api("projects",{title:$("project-title").value,topic:$("project-topic").value});
  $("research-project").append(new Option(p.title,p.id));$("research-project").value=p.id;await chooseProject();
});};
$("attach-reference").onclick=()=>run($("attach-reference"),async()=>{
  if(!selectedProject())throw new Error("请先选择项目。");
  const target=$("attach-snapshot").value;if(!target)throw new Error("请选择要加入的已有文档版本。");
  await api(`projects/${selectedProject()}/attach`,{target_id:target,target_kind:"snapshot"});
  await reloadLibrary(target);resetAnswerForSnapshot();toast("已将所选版本加入当前项目；其他项目的关联保留。");
});
$("use-project-references").onclick=()=>run($("use-project-references"),async()=>{
  if(!selectedProject())throw new Error("请先选择项目。");
  const snapshot_ids=workspace.referenceChoices.filter(([,c])=>c.checked).map(([id])=>id);
  const r=await api(`projects/${selectedProject()}/references`,{snapshot_ids});
  await loadSnapshots(r.snapshot_id);await refreshProject();await refreshManuscripts();await refreshMatrixReferences();
  $("article-reference").value=r.snapshot_id;$("matrix-reference").value=r.snapshot_id;
  toast("项目历史参考资料已合并为新版本，可直接用于审校或矩阵。");
});
async function uploadFulltext(file,asReference){
  if(!file||file.size>8000000||! /\.(pdf|docx)$/i.test(file.name))throw new Error("请选择不超过 8 MB 的 PDF/DOCX 文件。");
  const bytes=new Uint8Array(await file.arrayBuffer());let binary="";
  for(let i=0;i<bytes.length;i+=32768)binary+=String.fromCharCode(...bytes.subarray(i,i+32768));
  return await api("fulltext",{filename:file.name,content_base64:btoa(binary),project_id:selectedProject(),as_reference:asReference});
}
$("fulltext-form").onsubmit=e=>{e.preventDefault();run($("import-fulltext"),async()=>{
  const asRef=$("fulltext-purpose").value==="reference";
  const r=await uploadFulltext($("fulltext-file").files[0],asRef),root=$("fulltext-result");
  root.replaceChildren(node("p","提取结果已保存；请核对阅读顺序和未解析范围。"),...r.warnings.map(w=>node("p",w,"hint")),
    node("p",`共 ${r.locations.length} 个定位单元；未提取文本的单元 ${r.locations.filter(l=>["empty","no_extractable_text"].includes(l.status)).length} 个。`));
  root.append(action("查看提取正文与位置",()=>openSource(r.snapshot_id,r.source)),
    action("下载原文件核对",()=>window.open(`/api/fulltext/${r.fulltext_id}/original`,"_blank","noopener")));
  await loadSnapshots(r.snapshot_id);await refreshProject();await refreshManuscripts();await refreshMatrixReferences();
  if(asRef){$("article-reference").value=r.snapshot_id;$("matrix-reference").value=r.snapshot_id;}
  else {const article=await api(`fulltext/${r.fulltext_id}/manuscript`,{});loadManuscript(article);await refreshManuscripts();switchPage("manuscripts");}
});};

async function refreshMatrixReferences(){
  const project=selectedProject(),refs=await referenceOptions(),previous=$("matrix-reference").value;
  if(project!==selectedProject())return;
  $("matrix-reference").replaceChildren(new Option("请选择 1–6 份文献组成的参考版本",""));
  refs.forEach(r=>$("matrix-reference").append(new Option(`${r.documents} 份 · ${dateText(r.created)}`,r.id)));
  if(refs.some(r=>r.id===previous))$("matrix-reference").value=previous;
  else if(refs.length)$("matrix-reference").value=refs[0].id;
  syncResearchControls();
}
function syncResearchControls(){
  $("start-matrix").disabled=workspace.matrixBusy||!state.modelReady||!state.teamReady;
  $("cancel-matrix").hidden=!workspace.matrixJob;
  $("research-project").disabled=workspace.switching||state.libraryLoading||state.uploading||workspace.matrixBusy||academic.reviewing||academic.fulltextBusy||academic.paperSearching||state.asking;
  $("attach-reference").disabled=!selectedProject()||workspace.switching||state.libraryLoading||state.uploading;
  $("attach-snapshot").disabled=$("attach-reference").disabled;
  $("delete-project").disabled=!selectedProject()||workspace.switching||state.libraryLoading||state.uploading||workspace.matrixBusy||academic.reviewing||academic.fulltextBusy||academic.paperSearching||state.asking;
  $("create-project").disabled=workspace.switching||state.libraryLoading||state.uploading||workspace.matrixBusy||academic.reviewing||academic.fulltextBusy||academic.paperSearching||state.asking;
  ["matrix-reference","matrix-question","matrix-fields"].forEach(id=>$(id).disabled=workspace.matrixBusy);
}

let projectDeletionTarget=null;
$("delete-project").onclick=()=>{
  if(!workspace.project)return;
  projectDeletionTarget={id:workspace.project.id,title:workspace.project.title};
  $("project-delete-note").textContent=`将删除项目“${projectDeletionTarget.title}”。`;
  $("project-delete-title").value="";$("project-delete-error").textContent="";
  $("project-delete-dialog").showModal();
};
$("project-delete-cancel").onclick=()=>$("project-delete-dialog").close();
$("project-delete-form").onsubmit=async e=>{
  e.preventDefault();if(!projectDeletionTarget)return;
  const button=$("project-delete-confirm");button.disabled=true;
  try{
    await api(`projects/${projectDeletionTarget.id}/delete`,{confirm_title:$("project-delete-title").value});
    $("project-delete-dialog").close();localStorage.removeItem("scitrace-project");
    await initResearchWorkspace();toast("项目已删除。文档与历史成果保留，可从我的文档或历史记录查看。");
  }catch(error){$("project-delete-error").textContent=error.message;}
  finally{button.disabled=false;}
};
$("cancel-matrix").onclick=()=>run($("cancel-matrix"),async()=>{if(workspace.matrixJob)await api(`jobs/${workspace.matrixJob}/cancel`,{});});
$("matrix-form").onsubmit=e=>{e.preventDefault();if(workspace.matrixBusy)return;run($("start-matrix"),async()=>{
  workspace.matrixBusy=true;syncResearchControls();
  try{
    const fields=$("matrix-fields").value.split(/\r?\n/).filter(s=>s.trim()).map((line,i)=>{
      const parts=line.split("|");if(parts.length<2)throw new Error("字段格式应为 名称 | 具体问题");
      return {id:`f${i+1}`,label:parts[0].trim(),question:parts.slice(1).join("|").trim()};
    });
    const request=await api("ask",{mode:"team",task_type:"evidence_matrix",project_id:selectedProject(),
      snapshot_id:$("matrix-reference").value,question:$("matrix-question").value,matrix_fields:fields,config:config("qa"),planning_mode:planningMode()});
    workspace.matrixJob=request.job_id;syncResearchControls();const start=Date.now();
    while(true){
      const job=await api(`jobs/${workspace.matrixJob}`);$("matrix-progress").textContent=`${statusNames[job.status]} · ${teamStages[job.stage]||"安排提取"} · ${job.completed||0} 步完成`;
      if(job.result_id&&["completed","cancelled"].includes(job.status)){showMatrix(await api(`records/${job.result_id}`));break;}
      if(["failed","interrupted","cancelled"].includes(job.status))throw new Error(job.error||"提取未完成");
      if(Date.now()-start>(state.teamTimeout||630)*1000)throw new Error("任务仍在后台运行，请到历史记录查看，不必重复提交。");
      await new Promise(r=>setTimeout(r,900));
    }
  }finally{workspace.matrixBusy=false;workspace.matrixJob=null;syncResearchControls();}
}).finally(syncResearchControls);};
function showMatrix(record){
  switchPage("matrix");state.answer=record;
  if(record.id.startsWith("answer_"))history.replaceState(null,"",`#answer=${encodeURIComponent(record.id)}`);
  const root=$("matrix-result");root.replaceChildren(node("h2","文献证据矩阵"));
  const process=disclosure("协作过程与运行详情");renderFeedback(process,record);
  process.append(action("查看完整运行记录",()=>showDetails("矩阵运行记录",record)));
  if(record.status!=="success"||!record.matrix){root.append(node("p",record.error||"提取未通过审核，未发布矩阵。","error-note"),process);return;}
  if(record.team?.is_simulated)root.append(node("p","显式模型替身测试，不能作为真实模型提取质量。","notice"));
  if(record.review_origin)root.append(node("p","这是人工修订版本，未重新调用模型审核。","notice"));
  root.append(node("p",record.matrix.summary),node("p","每格仅基于所提供片段；未找到不代表整篇文献未报告。点击来源核对原文。","hint"));
  const evidence=new Map(record.evidence.map(c=>[c.id,c])),wrap=node("div",undefined,"table-wrap");
  wrap.append(table(["文献",...record.matrix_fields.map(f=>f.label)],record.matrix.rows.map(row=>[row.source,...row.cells.map(cell=>{
    const box=node("div");box.append(node("p",cellStatus[cell.status],"hint"),node("p",cell.value||"—"));
    cell.citations.forEach(q=>{const c=evidence.get(q.chunk_id);box.append(node("blockquote",q.quote),action("查看原文与定位",()=>openSource(record.snapshot_id,c.source,c.start_line,c.end_line)));});
    const editor=disclosure("人工修订此项"),status=node("select");
    Object.entries(cellStatus).forEach(([k,v])=>status.append(new Option(v,k)));status.value=cell.status;
    const text=node("textarea"),reason=node("input");text.value=cell.value;text.rows=3;reason.placeholder="修订理由";
    editor.append(node("label","状态"),status,node("label","修订文本"),text);const quoteInputs=[];
    for(let i=0;i<3;i++){
      const select=node("select"),quote=node("textarea");select.append(new Option("不使用此条引文",""));
      record.evidence.filter(c=>c.source===row.source).forEach(c=>select.append(new Option(`第 ${c.start_line}–${c.end_line} 行 · ${c.heading||"正文"}`,c.id)));
      select.value=cell.citations[i]?.chunk_id||"";quote.value=cell.citations[i]?.quote||"";quote.rows=2;
      editor.append(node("label",`证据 ${i+1}（最多三条）`),select,quote);quoteInputs.push([select,quote]);
    }
    editor.append(node("label","修订理由"),reason,action("保存为新的人工修订版本",async()=>{
      const citations=status.value==="not_found"?[]:quoteInputs.filter(([s])=>s.value).map(([s,q])=>({chunk_id:s.value,quote:q.value}));
      const revision=await api(`matrix/${record.id}/revise`,{comment:reason.value,edits:[{source:row.source,field_id:cell.field_id,status:status.value,value:status.value==="not_found"?"":text.value,citations}]});
      showMatrix(revision);toast("人工修订已保存为新版本，旧矩阵仍保留。");
    }));box.append(editor);return box;
  })])));root.append(wrap);
  root.append(action("下载矩阵 CSV",async()=>{
    const r=await fetch(`/api/matrix/${record.id}/csv`);if(!r.ok)throw new Error("导出失败");saveBlob("evidence-matrix.csv",await r.blob());
  }),action("导出完整矩阵记录",()=>download(`${record.id}.json`,record)));
  if(record.id.startsWith("answer_"))root.append(action("回放来源与门禁",()=>checkSources(record)));
  root.append(process);
}
document.querySelector('[data-page="projects"]').addEventListener("click",()=>refreshProject().catch(e=>toast(e.message)));
document.querySelector('[data-page="matrix"]').addEventListener("click",()=>refreshMatrixReferences().catch(e=>toast(e.message)));

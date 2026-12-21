"use strict";
const feedbackNames={supported:"有引文支持，仍需核对",partial:"仅部分支持",not_found:"提供片段中未找到"};
Object.assign(teamStages,{docs_initial_evidence:"回应 Analyst 补证",docs_writer_evidence:"回应 Writer 补证",docs_writer_update:"Writer 根据补证更新",docs_audit_evidence:"回应 Auditor 补证",docs_discuss_analyst:"Analyst 核对争议",docs_discuss_auditor:"Auditor 核对争议"});
function feedbackText(record){
  const f=record.feedback;if(!f)return "";
  const lines=["定向提问与补证（仅本次本地资料）"];
  f.requests.forEach(r=>{
    const a=f.responses.find(x=>x.request_id===r.id);
    const quarantined=f.response_checks?.[r.id]?.status==="unverified";
    lines.push(`${teamRoles[r.from_role]||r.from_role} → Evidence：${r.question}`,
      quarantined ? "补证未通过内容核对，已隔离，未用于答案；该问题仍待核实。" : a ? `${feedbackNames[a.status]}：${a.answer}` : "本次未完成答复，不能作为已补齐依据。");
    if(!quarantined)(a?.citations||[]).forEach(c=>lines.push(`证据 ${c.chunk_id}：${c.quote}`));
    if(quarantined)lines.push(`未解决：${r.question}`);
    (a?.unresolved||[]).forEach(q=>lines.push(`未解决：${q}`));
  });
  f.discussions.forEach(d=>{
    lines.push(`限定讨论：${d.question}`,`状态：${d.status==="tentative_agreement"?"暂时一致，需核对":d.status==="deferred_budget"?"因轮数限制未开展，保留争议":"尚有未解决项"}`);
    d.positions.forEach((p,i)=>{lines.push(`立场 ${i+1}：${p.claim}`);p.citations.forEach(c=>lines.push(`证据 ${c.chunk_id}：${c.quote}`));});
    Object.entries(d.replies).forEach(([role,r])=>lines.push(`${teamStages[role]||role}：${r.position}`));
    d.unresolved.forEach(q=>lines.push(`未解决：${q}`));
  });
  return lines.length>1?lines.join("\n"):"";
}
function renderFeedback(root,record){
  const plan=record.leader_plan?.proposal;
  if(plan){
    const box=disclosure(`Leader 任务计划 · ${plan.enabled_roles.length} 个执行角色`);
    box.append(node("p",plan.reason),node("p",`预算：最多 ${plan.budget.max_calls} 次请求 / ${plan.budget.max_tokens} 已观察 Token；在途回执可能超出观察门限。`,"hint"));
    if(!record.planning_gate?.ok)box.append(node("p","计划执行记录未通过完整核对。","notice"));
    box.append(table(["任务","执行者","前置任务","本次目标"],plan.tasks.map(t=>[teamStages[t.task_id]||t.task_id,teamRoles[t.assignee]||t.assignee,t.depends_on.map(k=>teamStages[k]||k).join("、")||"无",t.objective])));
    box.append(node("p","五个专业模板仍注册在 Team 中；本表表示本次获准执行任务的角色。","hint"));root.append(box);
  }
  const choice=record.encoder?.retrieval_decision;
  if(choice?.requested_method==="auto")root.append(node("p",`自动检索：${methods[choice.method]||choice.method} · BM25 融合权重 ${choice.bm25_weight}。${choice.reason}。这是启发式选择，不代表检索准确率。`,"hint"));
  const f=record.feedback;if(!f||(!f.requests.length&&!f.discussions.length))return;
  const d=disclosure(`按需提问与补证 · ${f.requests.length} 个请求 / ${f.discussions.filter(x=>!x.deferred).length} 轮讨论`);
  if(!record.feedback_gate?.ok)d.append(node("p","此交流记录尚未通过完整来源核对，请勿作为已核实结论。","notice"));
  if(record.feedback_gate?.unverified_request_ids?.length)d.append(node("p","部分补证未通过内容核对，已隔离保存。流程记录通过检查不代表这些补证内容获得确认。","notice"));
  const byid=new Map((record.evidence||[]).map(c=>[c.id,c]));
  function citations(box,items){items.forEach(q=>{
    const c=byid.get(q.chunk_id);box.append(node("blockquote",q.quote));
    if(c)box.append(action(`${c.source} · 查看原文`,()=>openSource(record.snapshot_id,c.source,c.start_line,c.end_line)));
  });}
  f.requests.forEach(r=>{
    const a=f.responses.find(x=>x.request_id===r.id),box=node("div",undefined,"claim");
    const quarantined=f.response_checks?.[r.id]?.status==="unverified";
    box.append(node("h3",`${teamRoles[r.from_role]||r.from_role} → Evidence`),node("p",r.question));
    box.append(node("p",quarantined?"补证未通过内容核对，已隔离，未用于答案；该问题仍待核实。":a?`${feedbackNames[a.status]}：${a.answer}`:"未完成答复，保留缺口。","hint"));
    if(!quarantined)citations(box,a?.citations||[]);
    if(quarantined)box.append(node("p",`未解决：${r.question}`,"notice"));
    (a?.unresolved||[]).forEach(q=>box.append(node("p",`未解决：${q}`,"notice")));
    const scope=disclosure("查询范围");scope.append(node("p",`查询：${r.query}`),node("p",r.sources.length?r.sources.join("；"):"本次选定参考版本；未搜索外网。"));box.append(scope);d.append(box);
  });
  f.discussions.forEach(item=>{
    const box=disclosure(`方法或条件争议：${item.question}`);
    box.append(node("p",item.status==="tentative_agreement"?"两位角色暂时一致；这不是事实证明或投票结论。":item.status==="deferred_budget"?"已达到一轮讨论上限，此争议保留待核实。":"本轮仍有未解决项；没有强行达成一致。","notice"));
    item.positions.forEach((p,i)=>{box.append(node("h3",`立场 ${i+1}`),node("p",p.claim));citations(box,p.citations);});
    Object.entries(item.replies).forEach(([task,r])=>{box.append(node("h3",teamStages[task]||task),node("p",r.position));citations(box,r.citations);});
    item.unresolved.forEach(q=>box.append(node("p",`未解决：${q}`,"notice")));d.append(box);
  });
  const unresolved=f.responses.some(a=>f.response_checks?.[a.request_id]?.status==="unverified"||a.status!=="supported"||a.unresolved.length)||f.discussions.some(d=>d.status!=="tentative_agreement");
  if(unresolved)d.append(node("p","本次补证或讨论仍有待核实项，不要将审核通过理解为所有研究条件已确认。","notice"));
  root.append(d);
}
for(const prefix of ["qa","eval"]){
  const select=$(`${prefix}-method`),weight=$(`${prefix}-weight`);
  const sync=()=>{weight.disabled=select.value!=="hybrid";};
  select.addEventListener("change",sync);sync();
}
$("use-review-project").onclick=()=>run($("use-review-project"),async()=>{
  if(!selectedProject())throw new Error("请先在顶部选择研究项目；也可直接选择已有文档版本。");
  const detail=await api(`projects/${selectedProject()}`);
  if(!detail.references.length)throw new Error("当前项目没有参考资料，请先加入文档或论文。");
  const snapshot_ids=detail.references.map(r=>r.snapshot_id);
  if(snapshot_ids.length>20)throw new Error("项目参考版本超过 20 个，请到研究项目页勾选需要的版本后合并。");
  const merged=await api(`projects/${selectedProject()}/references`,{snapshot_ids});
  await loadSnapshots(merged.snapshot_id);await refreshManuscripts();$("article-reference").value=merged.snapshot_id;
  toast("已合并项目参考资料并选作审校依据；原稿不会作为自己的独立证据。");
});

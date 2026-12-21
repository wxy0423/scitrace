"use strict";
const academic = {search:null,manuscript:null,job:null,reviewing:false,fulltextBusy:false,paperSearching:false,paperJob:null};
const issueNames={language:"表达",consistency:"内部一致性",citation:"引用",factual:"事实支持",generalization:"结论泛化"};
const verificationNames={internal:"文章内部检查",supported:"有独立证据支持",contradicted:"与所引证据矛盾",insufficient:"证据不足，待核实"};
const discoveryStages={docs_plan:'安排检索任务',docs_scope:'联想主题与英文术语',docs_challenge:'审核查询计划',
  docs_scope_revise:'修订查询计划',docs_scope_recheck:'复核查询计划',docs_evidence:'请求并执行实际检索',
  docs_answer:'逐篇整理筛选依据',docs_review:'独立核对筛选依据',docs_revise:'修订筛选依据',docs_rereview:'复核修订',docs_finalize:'发布核对'};

function paperRequest(){
  const year=id=>$(id).value ? Number($(id).value) : null;
  return {topic:$("paper-topic").value.trim(),year_from:year("paper-year-from"),year_to:year("paper-year-to"),
    venues:$("paper-venues").value.split(/[,，]/).map(s=>s.trim()).filter(Boolean),limit:Number($("paper-limit").value),sort:$("paper-sort").value,
    project_id:selectedProject(),match_mode:$("paper-match").value,publication_scope:$("paper-publication").value,
    venue_match:$("paper-venue-match").value,min_citations:Number($("paper-min-citations").value),require_abstract:$("paper-abstract").value==="1",
    quality_filter:$("paper-quality").value,quality_year:year("paper-quality-year"),quality_category:$("paper-quality-category").value.trim(),
    discovery_mode:$("paper-discovery-mode").value};
}
function renderPaperPlan(root,result){
  const plan=result.query_plan;if(!plan)return;
  root.append(node("p",`主题关系：${plan.match_mode==="all"?"全部同时满足（AND）":"任一满足（OR）"} · ${plan.groups.map(g=>g.label).join(" + ")}`,"hint"));
  const detail=disclosure("查看实际关键词与扩展范围");
  detail.append(table(["主题","匹配词或别名"],plan.groups.map(g=>[g.label,g.aliases.join("；")])));
  detail.append(node("p",plan.scope,"hint"),node("p",`计划 Crossref 查询：${plan.queries.join(" / ")}`,"hint"));root.append(detail);
  if(plan.related_directions?.length){const related=disclosure('Agent 联想方向（扩展阅读，不替代原主题）');
    plan.related_directions.forEach(d=>related.append(node('p',`${d.label}：${d.reason}`),node('p',d.query,'hint')));root.append(related);}
  (plan.ambiguities||[]).forEach(s=>root.append(node('p',`主题歧义：${s}`,'notice')));
  if(result.scholar_url){
    const link=node("a","在 Google Scholar 搜索这些主题 ↗","secondary");link.href=result.scholar_url;link.target="_blank";link.rel="noopener noreferrer";
    root.append(link,node("p","打开外部 Google Scholar 搜索，只携带组合主题与年份。不会自动导回结果；引用门槛、摘要和渠道筛选需自行核对。","hint"));
  }
}
$("plan-papers").onclick=()=>run($("plan-papers"),async()=>{
  const result=await api("papers/plan",paperRequest()),root=$("paper-plan");root.replaceChildren();renderPaperPlan(root,result);
});
$("papers-form").addEventListener("input",()=>$("paper-plan").replaceChildren());


function paperFulltextControl(search,paper){
  const root=node('div',undefined,'claim'),status=node('div',selectedProject()?'按本篇 DOI 查找开放 PDF，成功后加入当前项目；不调用模型。':'先选择研究项目，并在该项目内检索论文。','hint');
  const button=action('查找开放获取全文 → 下载 PDF → 导入项目',async()=>{
    const project=selectedProject();
    if(!project)throw new Error('请先在顶部选择研究项目，并在该项目内检索论文。');
    if(academic.fulltextBusy)throw new Error('已有全文获取正在执行，请等待结束。');
    academic.fulltextBusy=true;syncResearchControls();
    status.replaceChildren(document.createTextNode('正在查找开放获取版本、下载并解析 PDF……不调用模型。'));
    try{
      const base=(workspace.details?.references||[]).some(r=>r.snapshot_id===state.snapshot)?state.snapshot:null;
      const result=await api(`papers/${search.id}/fulltext`,{paper_id:paper.id,project_id:project,base_snapshot_id:base});
      status.replaceChildren(node('span',result.message));
      if(result.status==='imported'){
        const a=result.acquisition||{};
        status.append(node('p',`${result.reused?'复用已保存文件，未重新下载。':'已保存原始 PDF。'}来源：${a.oa_asserted_by||result.provider||'未报告'} · 版本：${a.version||'未报告'} · 许可证：${a.license||'未报告'}。开放获取标记不等于已核实 PDF 内容与题名完全一致。`,'hint'));
        (result.warnings||[]).forEach(w=>status.append(node('p',w,'hint')));
        if(result.merge_warning)status.append(node('p',`全文已导入，但未合并当前版本：${result.merge_warning}`,'notice'));
        status.append(action('下载原始 PDF',()=>window.open(`/api/fulltext/${result.fulltext_id}/original`,'_blank','noopener')),
          action('核对提取正文',()=>openSource(result.fulltext_snapshot_id||result.snapshot_id,result.source)),
          action('查看获取记录',()=>showDetails('开放全文获取记录',result)));
        if(selectedProject()===project){
          await loadSnapshots(result.snapshot_id);await refreshProject();await refreshManuscripts();await refreshMatrixReferences();
          $('article-reference').value=result.snapshot_id;$('matrix-reference').value=result.snapshot_id;
          resetAnswerForSnapshot();toast('全文已加入当前项目并选为参考版本，可用于问答和审校。');
        }
      }else{
        status.append(node('p','本次未导入全文，原有元数据和历史记录保留。','hint'));
        (result.landing_pages||[]).forEach(url=>{const a=node('a','打开开放获取页面');a.href=url;a.target='_blank';a.rel='noopener noreferrer';status.append(a);});
        status.append(action('查看获取记录',()=>showDetails('开放全文获取记录',result)));
      }
    }catch(error){status.replaceChildren(node('span',error.message||'获取失败，请查看来源或手动导入 PDF。'));throw error;}
    finally{academic.fulltextBusy=false;syncResearchControls();}
  });
  button.disabled=!selectedProject();root.append(button,status);return root;
}

function showPaperSearch(result){
  academic.search=result;const root=$("paper-results");root.replaceChildren(node("h2",`原主题候选 ${result.papers.length} 篇${result.related_papers?.length?` · 联想扩展 ${result.related_papers.length} 篇`:''}`),
    node("p",`主题：${result.topic} · ${dateText(result.retrieved_at)} · Crossref 元数据回执已保存。阅读范围和引用次数都不等于论文质量。`,"hint"));
  renderPaperPlan(root,result);
  root.append(node('p',`当前硬筛选：${result.filters?.year_from||'不限起年'}—${result.filters?.year_to||'不限止年'} · 渠道等级 ${result.filters?.quality_filter||'all'} · 最低被引 ${result.filters?.min_citations||0}。Agent 不会自动放宽这些条件。`,'hint'));
  if(!result.papers.length){root.append(node('p',(result.matched_count>0?
    `本次有 ${result.matched_count} 篇原主题候选通过规则筛选，但 Agent 未保留本批展示候选；请查看排除或不确定的理由。`:
    `本次取得 ${result.candidate_count||0} 个去重记录，但没有原主题论文通过全部筛选。`)+` 此结果不表示领域没有论文。`,'notice'));
    if(result.screening_summary){root.append(table(['首个排除原因','记录数'],Object.entries(result.screening_summary.first_rejection_counts)));}
    if(result.filters?.quality_filter&&result.filters.quality_filter!=='all')root.append(node('p','当前启用了渠道等级硬筛选。可自行改为 CCF A/B/C、SCIE 或不限制后重新检索；本次没有自动改条件。','hint'));
  }
  if(result.team){const d=disclosure('LangGraph 五 Agent 检索与筛选记录');d.append(node('p',`模型请求 ${result.model_calls??'未报告'} 次 · Token ${result.usage?.total_tokens??'未报告'}`));
    d.append(table(['角色','实际请求'],(result.team.roles||[]).map(r=>[teamRoles[r.role]||r.role,r.model_calls])));
    d.append(action('查看完整检索协作记录',()=>showDetails('文献检索 Team',result.team)));root.append(d);}
  (result.agent_limitations||[]).forEach(s=>root.append(node('p',s,'hint')));
  if(result.request_count)root.append(node("p",`实际请求 ${result.request_count} 次，取得 ${result.candidate_count} 个 DOI 去重候选；${result.matched_count??result.papers.length} 篇通过条件，展示其中 ${result.papers.length} 篇。有限候选中的筛选不保证查全。`,"hint"));
  const choices=[];
  const displayed=[...result.papers,...(result.related_papers||[])];
  displayed.forEach((p,index)=>{
    if(index===result.papers.length&&result.related_papers?.length)root.append(node('h2',`Agent 联想扩展阅读 · ${result.related_papers.length} 篇`),node('p','以下论文只匹配相邻方向，没有同时满足全部原主题；默认不勾选。它们仍须通过相同的年份、渠道和被引条件。','notice'));
    const item=node("div",undefined,"claim"),label=node("label"),check=node("input");check.type="checkbox";check.checked=p.relation!=='related';
    label.append(check,document.createTextNode("  "+p.title));item.append(label,node("p",`${p.authors.join("; ")} · ${p.year??"年份缺失"} · ${p.venue||"发表渠道缺失"}`,"hint"));
    const link=node("a",p.doi);link.href=p.url;link.target="_blank";link.rel="noopener noreferrer";item.append(link,
      node("p",`类型：${p.publication_type} · 引用次数：${p.citation_count??"未报告"} · 检索时阅读范围：${p.reading_scope==="abstract" ? "获取到摘要，未阅读全文" : "仅元数据，未获取摘要或全文"}`,"hint"),
      node("p","目录匹配只描述渠道；单篇论文质量、同行评审和撤稿状态仍需核查。","hint"));
    if(p.quality_signals?.length){
      const d=disclosure("查看渠道等级、版本与来源");
      p.quality_signals.forEach(s=>{
        d.append(node("p",`${s.scheme} ${s.rank} · ${s.year} · ${s.category} · ${s.status==="conflicting_catalogs"?"目录冲突，不用于等级筛选":venueProvenance(s.provenance)}`,"hint"));
        const a=node("a",s.edition);a.href=s.source_url;a.target="_blank";a.rel="noopener noreferrer";d.append(a,node("p",`核对日期 ${s.checked_at} · ${s.match_basis} · 目录 SHA-256 ${s.catalog_sha256}`,"hint"));
      });item.append(d);
    }else item.append(node("p","渠道等级：本地目录未覆盖或名称未匹配，未据此判断其质量。","hint"));
    if(p.quality_check_id)item.append(action("查看已保存的渠道比对",async()=>showVenueCheck(await api(`venues/checks/${p.quality_check_id}`),item)));
    if(p.concept_matches)item.append(node("p",`主题匹配依据：${p.concept_matches.filter(m=>m.matched).map(m=>`${m.concept}（${m.hits.map(h=>`${h.field==="title"?"标题":"摘要"}：${h.term}`).join("、")}）`).join("；")}`,"hint"));
    if(p.selection_reasons)item.append(node("p",p.selection_reasons.join("；"),"hint"));
    if(p.agent_screening){const d=disclosure('Agent 筛选依据与原文');d.append(node('p',p.agent_screening.reason));
      p.agent_screening.citations.forEach(q=>d.append(node('p',q.field==='title'?'题名依据':'摘要依据','hint'),node('blockquote',q.quote)));item.append(d);}
    if(p.abstract){const detail=disclosure("查看来源提供的摘要");detail.append(node("p",p.abstract));item.append(detail);}
    item.append(paperFulltextControl(result,p));
    root.append(item);choices.push([p.id,check]);
  });
  const target=node("select");target.append(new Option("建立新的文档参考库",""));
  const allowed=selectedProject()?new Set((workspace.details?.references||[]).map(r=>r.snapshot_id)):null;
  state.snapshots.filter(s=>!allowed||allowed.has(s.id)).forEach(s=>target.append(new Option(`追加到 ${snapshotLabel(s.id)}`,s.id)));
  if([...target.options].some(o=>o.value===state.snapshot))target.value=state.snapshot;
  const targetLabel=node("label","保存到我的文档");targetLabel.append(target);root.append(targetLabel);
  const actions=node("div",undefined,"action-row");
  actions.append(action("按当前目录重新比对这些论文",async()=>{
    const latest=await api(`papers/${result.id}/recompare`,{}),section=disclosure("新的渠道比对（原检索结果保留）");
    latest.checks.forEach(check=>showVenueCheck(check,section));root.append(section);section.open=true;
  }),action("选中文献加入我的文档",async()=>{
    const selected_ids=choices.filter(([,c])=>c.checked).map(([id])=>id);
    if(!selected_ids.length)throw new Error("请至少选择一篇论文。");
    const collection=await api(`papers/${result.id}/collection`,{selected_ids,project_id:selectedProject(),base_snapshot_id:target.value||null});
    await reloadLibrary(collection.snapshot_id);
    $("article-reference").value=collection.snapshot_id;
    toast("已加入我的文档并选中新版本，可用于问答、调研或审校。保存的是来源提供的元数据/摘要，全文需另行导入。");
  }),action("导出 BibTeX",async()=>{
    const response=await fetch(`/api/papers/${result.id}/bibtex`);if(!response.ok)throw new Error("导出失败。");
    saveBlob("scitrace-references.bib",await response.blob());
  }),action("导出检索 JSON",()=>download(`${result.id}.json`,result)),action("使用当前参考库调研",()=>{
    $("answer-mode").value="team";$("team-task").value="research";$("question").value=`请基于当前参考资料调研“${result.topic}”，区分论文元数据、摘要支持的结论与缺失全文的限制，保留不同观点。`;
    updateModeHint();switchPage("qa");toast("请先确认顶部已选择所需参考库，再提交调研。");
  }));root.append(actions);
  if(result.excluded.length){const d=disclosure(`查看 ${result.excluded.length} 条过滤记录`);result.excluded.forEach(p=>d.append(node("p",`${p.doi}：${p.reason}`)));root.append(d);}
  if(result.diagnostic_candidates?.length){const d=disclosure('相关但未通过硬筛选的记录（不可选入本次结果）');
    result.diagnostic_candidates.forEach(p=>d.append(node('p',`${p.title} · ${p.venue} · ${p.reason}`)));root.append(d);}
  if(result.agent_exclusions?.length){const d=disclosure('Agent 排除或不确定的候选');result.agent_exclusions.forEach(a=>d.append(node('p',`${a.paper_id}：${a.decision} · ${a.reason}`)));root.append(d);}
}

async function refreshPapers(){
  let records=await api("papers");
  if(selectedProject()){
    const detail=await api(`projects/${selectedProject()}`),ids=new Set(detail.members.filter(m=>m.target_kind==="paper_search").map(m=>m.target_id));
    records=records.filter(r=>ids.has(r.id));
  }
  $("paper-history").replaceChildren(records.length ? table(["主题","数量","操作"],records.map(r=>[r.topic,
    `直接 ${r.papers.length} / 扩展 ${r.related_papers?.length||0}`,action("打开",()=>showPaperSearch(r))])):node("p","当前范围还没有检索记录。","muted"));
}
function showPaperDiscoveryFailure(result){
  const root=$('paper-results'),stage=result.failed_stage||result.team?.failure?.task_id;
  root.replaceChildren(node('h2','本次论文筛选审核未完成'));
  if(result.candidate_counts){const c=result.candidate_counts;
    root.append(node('p',`已经获取 ${c.direct} 篇原主题候选、${c.related} 篇相关方向候选；以下筛选或审核未通过，因此尚未发布，也不能勾选入库。`,'notice'));
  }else if(result.unreviewed_search_id)root.append(node('p','候选检索已有返回，但后续筛选或审核未通过。这不表示没有搜到论文。','notice'));
  else root.append(node('p','尚无已确认的候选返回，请查看下方失败阶段。','hint'));
  if(stage)root.append(node('p',`停止阶段：${discoveryStages[stage]||teamStages[stage]||stage}`,'hint'));
  const errors=result.candidate_screening_gate?.errors||[];
  errors.forEach(error=>root.append(node('p',error.code==='quote_mismatch'?
    (error.found_in_field?`引文不匹配：${error.paper_id} 的原文来自${error.found_in_field==='title'?'标题':'摘要'}，却被标记为${error.labelled_field==='title'?'标题':'摘要'}。`:`引文不匹配：${error.paper_id} 的引用未在对应字段中找到。`):
    `筛选检查：${error.code}${error.paper_id?' · '+error.paper_id:''}`,'error-note')));
  root.append(node('p',result.error||'筛选结果未通过发布核对，原记录保留。','error-note'),
    node('p','格式合格但引文、数字或独立审核不通过时，允许一次限定修订；仍不通过则停止，不自动重跑或放宽筛选。','hint'),
    action('查看协作记录',()=>showDetails('文献检索未完成记录',result)));
}
$("papers-form").onsubmit=e=>{e.preventDefault();run($("search-papers"),async()=>{
  academic.paperSearching=true;syncResearchControls();
  try{
    let result=await api("papers/search",paperRequest());
    if(result.job_id){
      academic.paperJob=result.job_id;$('cancel-paper-search').hidden=false;
      for(;;){const job=await api(`jobs/${result.job_id}`);
        $('paper-search-progress').textContent=`Agent 联想检索：${discoveryStages[job.stage]||teamStages[job.stage]||job.stage||job.status} · 已完成 ${job.completed||0} 步。`;
        if(['completed','cancelled','failed','interrupted'].includes(job.status)){
          if(!job.result_id)throw new Error(job.error||'本次检索未完成，已有轨迹保留。');
          result=await api(`records/${job.result_id}`);break;
        }
        await new Promise(resolve=>setTimeout(resolve,900));
      }
    }
    if(result.status==='failed'||result.status==='cancelled'){
      showPaperDiscoveryFailure(result);
    }else{showPaperSearch(result);await refreshPapers();}
  }finally{academic.paperSearching=false;academic.paperJob=null;$('cancel-paper-search').hidden=true;$('paper-search-progress').textContent='';syncResearchControls();}
});};
$('cancel-paper-search').onclick=()=>run($('cancel-paper-search'),async()=>{if(academic.paperJob)await api(`jobs/${academic.paperJob}/cancel`,{});});
$('paper-discovery-mode').onchange=()=>{
  $('paper-discovery-note').textContent=$('paper-discovery-mode').value==='team'?
    'LangGraph 五 Agent 联想术语、执行检索并核对筛选依据；会将主题、筛选条件和公开元数据发送给模型服务，多次请求会产生费用。不发送项目文档和原稿。':
    '基础检索采用本地规则扩展，不调用模型；同样保留查询与过滤原因。';
};
$("refresh-papers").onclick=()=>run($("refresh-papers"),refreshPapers);
$("doi-form").onsubmit=e=>{e.preventDefault();run($("verify-doi"),async()=>{
  const r=await api("papers/verify",{doi:$("doi-input").value.trim()});
  $("doi-result").textContent=r.found ? `找到元数据：${r.paper.title}。这不代表该论文支持文章中的具体主张。` : "该 DOI 未在 Crossref 返回记录；可能属于其他注册机构或信息有误，不能仅据此判定伪造。";
});};

async function refreshManuscripts(){
  const project=selectedProject();
  let [articles,snapshots]=await Promise.all([api("manuscripts"),referenceOptions()]);
  if(project!==selectedProject())return;
  if(selectedProject()){
    const ids=new Set(workspace.details.members.filter(m=>m.target_kind==="manuscript").map(m=>m.target_id));
    articles=articles.filter(a=>ids.has(a.id));
  }
  const previous=$("article-reference").value;$("article-reference").replaceChildren(new Option("不使用外部参考，仅表达与内部检查",""));
  snapshots.forEach(s=>$("article-reference").append(new Option(`${dateText(s.created)} · ${s.documents} 份参考文档`,s.id)));
  if(snapshots.some(s=>s.id===previous))$("article-reference").value=previous;
  else if(selectedProject()&&snapshots.length===1)$("article-reference").value=snapshots[0].id;
  $("manuscript-history").replaceChildren(articles.length ? table(["标题","操作"],articles.map(a=>[a.title,action("载入此版本",async()=>loadManuscript(await api(`manuscripts/${a.id}`)))])):node("p","尚未保存文章。","muted"));
  syncAcademic();
}
function syncAcademic(){
  const teamChoice=$('paper-discovery-mode').querySelector('option[value="team"]');teamChoice.disabled=!state.modelReady||!state.teamReady;
  if(teamChoice.disabled)$('paper-discovery-mode').value='basic';$('paper-discovery-mode').onchange();
  $("review-manuscript").disabled=academic.reviewing || !state.modelReady || !state.teamReady;
  ["manuscript-title","manuscript-text","manuscript-file","article-reference","review-goal","save-manuscript","load-academic-demo","use-review-project"].forEach(id=>$(id).disabled=academic.reviewing);
  $("cancel-review").hidden=!academic.job;
  if(typeof syncResearchControls==="function")syncResearchControls();
}
$("load-academic-demo").onclick=()=>run($("load-academic-demo"),async()=>{
  const demo=await api("academic/demo",{});loadManuscript(demo.manuscript);
  if(selectedProject()){
    await api(`projects/${selectedProject()}/attach`,{target_id:demo.snapshot_id,target_kind:"snapshot"});
    await api(`projects/${selectedProject()}/attach`,{target_id:demo.manuscript.id,target_kind:"manuscript"});
  }
  await loadSnapshots(demo.snapshot_id);await refreshManuscripts();$("article-reference").value=demo.snapshot_id;
  toast("已载入含预设错误的跌倒检测测试稿；这是软件测试素材，不是真实实验结果。");
});
$("cancel-review").onclick=()=>run($("cancel-review"),async()=>{
  if(academic.job){await api(`jobs/${academic.job}/cancel`,{});$("manuscript-status").textContent="已请求停止。已发送的模型请求仍可能计费。";}
});
function loadManuscript(article){academic.manuscript=article;$("manuscript-title").value=article.title;$("manuscript-text").value=article.text;$("manuscript-status").textContent="已载入保存版本；原稿仍保留。";}
async function saveManuscript(){
  const title=$("manuscript-title").value.trim(),text=$("manuscript-text").value;
  if(!academic.manuscript || academic.manuscript.title!==title || academic.manuscript.text!==text || academic.manuscript.project_id!==selectedProject())academic.manuscript=await api("manuscripts",{title,text,project_id:selectedProject()});
  $("manuscript-status").textContent="原稿已保存。尚未自动修改文章。";return academic.manuscript;
}
$("manuscript-file").onchange=async e=>{try{
  const input=e.target.files[0];
  if(input&&/\.(pdf|docx)$/i.test(input.name)){
    const full=await uploadFulltext(input,false),article=await api(`fulltext/${full.fulltext_id}/manuscript`,{});
    loadManuscript(article);$("manuscript-status").textContent=`已载入提取文本；${full.warnings.join("；")}`;
    await refreshManuscripts();toast("已保留原文件并载入提取文本；请先核对解析警告和阅读顺序。");return;
  }
  const f=e.target.files[0];if(!f)return;if(f.size>200000 || !/\.(md|txt)$/i.test(f.name))throw new Error("首版仅支持小于 200 KB 的 UTF-8 Markdown/TXT。");
  const text=new TextDecoder("utf-8",{fatal:true}).decode(await f.arrayBuffer()).replace(/^\uFEFF/,"");
  if(text.length>30000)throw new Error("文章超过 30000 字符，请分节载入。");
  $("manuscript-title").value=f.name;$("manuscript-text").value=text;academic.manuscript=null;
}catch(err){toast(err.message);}};
$("save-manuscript").onclick=()=>run($("save-manuscript"),async()=>{
  const a=await saveManuscript(),checks=await api(`manuscripts/${a.id}/checks`);
  $("manuscript-checks").replaceChildren(node("p",checks.issues.length ? "以下是本地规则提示，尚未经过独立审核：" : "规则未发现预设问题；不代表文章正确。","hint"),
    ...checks.issues.map(i=>node("p",`${i.paragraph_id} · ${i.quote}：${i.reason}`)));await refreshManuscripts();
});
$("refresh-manuscripts").onclick=()=>run($("refresh-manuscripts"),refreshManuscripts);
$("manuscript-form").onsubmit=e=>{e.preventDefault();if(academic.reviewing)return;run($("review-manuscript"),async()=>{
  academic.reviewing=true;syncAcademic();
  try{
  const article=await saveManuscript();
  let result=await api("ask",{snapshot_id:$("article-reference").value,question:$("review-goal").value.trim()||"审校此文章。",mode:"team",task_type:"article_review",manuscript_id:article.id,project_id:selectedProject(),config:config("qa"),planning_mode:planningMode()});
  const start=Date.now();
  academic.job=result.job_id||null;syncAcademic();
  while(result.job_id){
    const job=await api(`jobs/${result.job_id}`);$("manuscript-status").textContent=`文章审校：${teamStages[job.stage]||statusNames[job.status]} · 已完成 ${job.completed||0} 步`;
    if(job.result_id && ["completed","cancelled"].includes(job.status)){result=await api(`records/${job.result_id}`);break;}
    if(["failed","interrupted","cancelled"].includes(job.status))throw new Error(job.error||"任务未完成。");
    if(Date.now()-start>(state.teamTimeout||630)*1000)throw new Error("任务仍在后台处理，请到历史记录查看，不必重复提交。");
    await new Promise(r=>setTimeout(r,900));
  }
  showArticleReview(result);
  }finally{academic.job=null;academic.reviewing=false;syncAcademic();}
}).finally(syncAcademic);};

function articleReviewText(record){
  const r=record.article_review,lines=["SciTrace · 文章审校建议",`问题：${record.question}`,`状态：${statusNames[record.status]}`,""];
  if(record.status!=="success" || !r)return [...lines,record.error||"审校未通过审核，没有发布修改建议。"].join("\n");
  lines.push(r.summary,"未发现问题不代表文章或实验已被证明正确。","");
  r.issues.forEach(i=>{lines.push(`${i.id} · ${issueNames[i.category]} · ${verificationNames[i.evidence_status]}`,`位置：${i.paragraph_id}`,`原文：${i.quote}`,`理由：${i.reason}`,`建议：${i.replacement||"先核实依据，不自动改写。"}`);i.citations.forEach(c=>lines.push(`来源片段：${c.chunk_id}`,`原文证据：${c.quote}`));lines.push("");});
  if(feedbackText(record))lines.push("",feedbackText(record));
  lines.push(`Token：${record.usage.total_tokens??"未报告"}`,"以上为辅助审校建议，采纳前请核对原文与证据。");return lines.join("\n");
}
function showArticleReview(record){
  state.answer=record;history.replaceState(null,"",`#answer=${encodeURIComponent(record.id)}`);switchPage("manuscripts");
  const root=$("article-review-result");root.replaceChildren(node("h2","文章审校建议"));
  const process=disclosure("协作过程与运行详情");renderFeedback(process,record);
  process.append(action("查看完整运行记录",()=>showDetails("文章审校运行记录",record)));
  if(record.status!=="success" || !record.article_review){root.append(node("p",record.error||"审校未完成全部检查，没有发布修改建议。","error-note"),process);return;}
  if(record.team?.is_simulated)root.append(node("p","显式测试替身记录，不代表真实模型审校结果。","notice"));
  const r=record.article_review;root.append(node("p",r.summary),node("p","原稿保持不变。以下建议可能有误，未发现问题也不代表文章正确。","hint"));
  const selected=[],evidence=new Map(record.evidence.map(c=>[c.id,c]));
  r.issues.forEach(i=>{
    const card=node("div",undefined,"claim");card.append(node("h3",`${i.id} · ${issueNames[i.category]} · ${verificationNames[i.evidence_status]}`),node("p",`位置：${i.paragraph_id}`),node("blockquote",i.quote),node("p",i.reason),node("p",`建议：${i.replacement||"先核实数据或证据，不自动修改。"}`));
    card.append(action("查看原稿段落",async()=>{
      const original=await api(`manuscripts/${record.manuscript_id}`),paragraph=original.paragraphs.find(p=>p.id===i.paragraph_id);
      if(!paragraph)throw new Error("原稿段落未找到，请核对记录。");
      showText(`原稿 ${i.paragraph_id} · 第 ${paragraph.start_line}–${paragraph.end_line} 行`,paragraph.text);
    }));
    i.citations.forEach(c=>{const source=evidence.get(c.chunk_id);card.append(action(`${source.source} · 查看来源`,()=>openSource(record.snapshot_id,source.source,source.start_line,source.end_line)),node("p",c.quote,"quote"));});
    if(i.replacement){const label=node("label"),box=node("input");box.type="checkbox";label.append(box,document.createTextNode(" 我确认采纳此项修改"));card.append(label);selected.push([i.id,box]);}root.append(card);
  });
  root.append(node("p",`模型请求 ${record.usage.model_calls??"未报告"} 次 · ${record.usage.total_tokens??"未报告"} Token · 用时 ${(record.latency_ms/1000).toFixed(1)} 秒`,"hint"));
  const actions=node("div",undefined,"action-row");actions.append(action("下载审校报告",()=>saveBlob("scitrace-review.txt",new Blob(["\uFEFF",articleReviewText(record)],{type:"text/plain;charset=utf-8"}))),
    action("查看角色与完整记录",()=>showDetails("文章审校运行记录",record)),action("核对来源与记录",()=>checkSources(record)),
    action("导出证据图",async()=>download("scitrace-review-graph.json",await api(`graph/${record.id}`))),action("采纳选中项，生成新版本",async()=>{
      const ids=selected.filter(([,c])=>c.checked).map(([id])=>id);if(!ids.length)throw new Error("请先逐项确认需要采纳的修改。");
      const revision=await api(`reviews/${record.id}/apply`,{issue_ids:ids});
      loadManuscript(revision);await refreshManuscripts();showText("新版本已保存，原稿仍保留",revision.text);
      saveBlob("scitrace-revised.md",new Blob([revision.text],{type:"text/markdown;charset=utf-8"}));
    }));root.append(actions,process);
}
document.querySelector('[data-page="papers"]').addEventListener("click",()=>refreshPapers().catch(e=>toast(e.message)));
document.querySelector('[data-page="manuscripts"]').addEventListener("click",()=>refreshManuscripts().catch(e=>toast(e.message)));

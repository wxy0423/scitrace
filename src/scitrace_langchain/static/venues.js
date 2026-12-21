"use strict";
let venueOffset=0;
const venueStatuses={matched:"明确匹配",unmatched:"本地未匹配（不代表未收录）",ambiguous:"名称存在歧义，未赋等级",identifier_name_conflict:"ISSN 与名称冲突，未赋等级",unsupported_publication_type:"此论文类型不继承渠道等级",conference_subtrack_not_verified:"会议子轨类型尚未核实，不继承主会等级",matched_venue_no_rating_for_filters:"找到渠道，但指定年份/学科无评价"};
function venueProvenance(value){return ({official_catalog_university_mirror:"CCF 官方目录，国科大公开附件",official_page_checked_partial_snapshot:"官方分类页局部快照",user_supplied_not_independently_verified:"用户提供，未独立核验"})[value]||value;}
function venueLink(label,url){const a=node("a",label);a.href=url;a.target="_blank";a.rel="noopener noreferrer";return a;}
function venueSourceFields(value){
  const root=disclosure(`查看原始指标与标识符提示 · ${value.category||value.venue}`);
  if(value.source_record)root.append(table(["原始字段","来源值"],Object.entries(value.source_record)));
  (value.identifier_warnings||[]).forEach(w=>root.append(node("p",`${w.field} ${w.value}：校验异常，原值仅供核对，未作为本次导入的匹配标识。`,"hint")));
  return root;
}
function showVenueCheck(check,root){
  const detail=disclosure(`${check.paper?.title||check.paper?.venue||"渠道比对"}：${venueStatuses[check.status]||check.status}`);
  detail.append(node("p",`比对记录 ${check.id} · ${dateText(check.created)}。保留比对时的目录版本；后续更新不改写本记录。`,"hint"));
  if(check.signals.length)detail.append(table(["体系","等级","指标/目录年","发布年","类别","来源状态"],check.signals.map(s=>[s.scheme,s.rank,s.year,s.release_year??"未提供",s.category||"未提供",`${s.status==="conflicting_catalogs"?"目录冲突；":""}${venueProvenance(s.provenance)}`])));
  else detail.append(node("p",venueStatuses[check.status]||"没有可赋予的等级。","hint"));
  check.signals.forEach(s=>detail.append(venueLink(`${s.edition} · ${s.source_locator||"来源"}`,s.source_url)));
  check.signals.filter(s=>s.source_record||s.identifier_warnings?.length).forEach(s=>detail.append(venueSourceFields(s)));
  detail.append(action("导出比对 JSON",()=>download(`${check.id}.json`,check)));root.append(detail);
}
function showVenueItem(v){
  const d=disclosure(`${v.name} · ${v.kind==="journal"?"期刊":"会议"}${v.acronym?" / "+v.acronym:""}`);
  const identifiers=[...new Set(v.identifiers.map(i=>i.value))];
  d.append(node("p",`ISSN / eISSN：${identifiers.length?identifiers.join("；"):"来源未提供"} · 出版者：${v.publisher||"来源未提供"}`,"hint"));
  if(v.official_url)d.append(venueLink("期刊 / 会议官网 ↗",v.official_url));
  else d.append(node("p","期刊 / 会议官网：来源未提供；下面的 DBLP 等书目链接不冒充官网。","hint"));
  if(v.bibliography_url)d.append(venueLink("目录提供的书目链接 ↗",v.bibliography_url));
  d.append(table(["体系","等级","指标/目录年","发布年","学科","版本 / 来源"],v.ratings.map(r=>[r.scheme,r.rank,r.year,r.release_year??"未提供",r.category,venueLink(`${r.edition} · ${r.source_locator||"来源"}`,r.source_url)])));
  v.ratings.filter(r=>r.source_record||r.identifier_warnings?.length).forEach(r=>d.append(venueSourceFields(r)));
  d.append(node("p",[...new Set(v.ratings.map(r=>venueProvenance(r.provenance)))].join("；"),"hint"),action("导出此渠道记录",()=>download(`${v.id}.json`,v)));
  return d;
}
async function refreshVenueStats(){
  const s=await api("venues/stats");
  $("venue-stats").replaceChildren(node("p",`${s.counts.venues} 个渠道 · ${s.counts.venue_ratings} 条评价 · ${s.counts.venue_papers} 个论文元数据版本 · ${s.counts.venue_checks} 条比对。工作区数据库约 ${(s.storage.workspace_db_bytes/1000000).toFixed(2)} MB（含文档与历史）。`),
    table(["体系","目录/指标年","等级","评价条数","渠道数"],s.coverage.map(c=>[c.scheme,c.year,c.rank,c.records,c.venues])),
    node("p",s.pending_schemes.length?`待导入：${s.pending_schemes.join("、")}。缺少数据时不推断其收录或分区。`:"当前已有 SCIE/JCR 数据，需核对来源、年份和覆盖。","hint"));
  const root=$("quality-catalog-status");root.replaceChildren();
  s.catalogs.forEach(c=>{
    const row=node("div",undefined,"claim");row.append(node("p",`${c.title} · ${c.entry_count} 条 · ${c.active?"启用":"停用"} · ${venueProvenance(c.provenance)}`),
      action("导出目录 JSON",async()=>download(`${c.id}.json`,await api(`papers/catalogs/${c.id}`))),
      action(c.active?"停用此目录":"启用此目录",async()=>{await api(`papers/catalogs/${c.id}/state`,{active:!c.active});await refreshVenueStats();}));
    const d=disclosure("版本、来源与哈希");d.append(node("p",`SHA-256：${c.sha256}`,"hint"));
    if(c.metadata.source_url)d.append(venueLink("目录发布来源 ↗",c.metadata.source_url));
    if(c.metadata.mirror_page)d.append(venueLink("公开附件提供机构 ↗",c.metadata.mirror_page));
    if(c.metadata.identity_warnings?.length){
      const identities=disclosure(`${c.metadata.identity_warnings.length} 处同名异号，已保留独立身份`);
      c.metadata.identity_warnings.forEach(w=>identities.append(node("p",`${w.venue} · 本目录 ISSN：${w.incoming_issns.join(" / ")}。未与其他来源强行合并，名称查询需结合 ISSN 消歧。`,"hint")));
      d.append(identities);
    }
    d.append(node("p",c.metadata.scope||"用户导入内容，来源未由系统独立认证。","hint"));row.append(d);root.append(row);
  });
}
async function browseVenues(){
  const params=new URLSearchParams({query:$("venue-query").value.trim(),kind:$("venue-kind").value,scheme:$("venue-scheme").value,rank:$("venue-rank").value.trim(),limit:20,offset:venueOffset});
  if($("venue-year").value)params.set("year",$("venue-year").value);
  const result=await api(`venues?${params}`),root=$("venue-results");
  root.replaceChildren(node("p",`匹配 ${result.total} 个渠道，本页 ${result.items.length} 个。`));
  result.items.forEach(v=>root.append(showVenueItem(v)));
  const pager=node("div",undefined,"action-row");
  if(venueOffset>0)pager.append(action("上一页",async()=>{venueOffset=Math.max(0,venueOffset-20);await browseVenues();}));
  if(venueOffset+20<result.total)pager.append(action("下一页",async()=>{venueOffset+=20;await browseVenues();}));root.append(pager);
}
$("open-venue-library").onclick=()=>{switchPage("venues");run($("quality-catalogs"),refreshVenueStats);};
$("quality-catalogs").onclick=()=>run($("quality-catalogs"),refreshVenueStats);
$("venue-browse-form").onsubmit=e=>{e.preventDefault();venueOffset=0;run($("venue-search"),browseVenues);};
$("venue-compare-form").onsubmit=e=>{e.preventDefault();run($("venue-compare"),async()=>{
  const payload={venue:$("venue-match-name").value.trim(),issns:$("venue-match-issns").value.split(/[,，]/).map(s=>s.trim()).filter(Boolean),publication_type:$("venue-match-kind").value,quality_year:$("venue-match-year").value?Number($("venue-match-year").value):null};
  const result=await api("venues/compare",payload),root=$("venue-match-result");root.replaceChildren();showVenueCheck(result,root);root.querySelector("details").open=true;
});};
$("quality-template").onclick=()=>download("venue-catalog-format.json",{title:"格式示例（先替换并核验数据）",defaults:{scheme:"JCR",publication_type:"journal",year:2025,release_year:2026,edition:"REPLACE WITH AUTHORIZED DATA EDITION",source_url:"https://jcr.clarivate.com/",checked_at:new Date().toISOString().slice(0,10)},entries:[{venue:"REPLACE WITH VERIFIED JOURNAL NAME",rank:"Q1",category:"REPLACE WITH EXACT CATEGORY",aliases:[],issns:[],official_url:"",bibliography_url:""}]});
$("quality-csv-template").onclick=()=>saveBlob("venue-catalog.csv",new Blob(["\ufeffvenue,scheme,rank,year,release_year,category,publication_type,issns,aliases,official_url,bibliography_url,publisher,edition,source_url,checked_at\r\n"],{type:"text/csv;charset=utf-8"}));
$("quality-file").onchange=async()=>{
  const input=$("quality-file"),file=input.files[0];if(!file)return;input.disabled=true;
  const defaults={};
  [["scheme","venue-import-scheme"],["publication_type","venue-import-kind"],["edition","venue-import-edition"],["source_url","venue-import-source"],["checked_at","venue-import-date"]].forEach(([key,id])=>{if($(id).value.trim())defaults[key]=$(id).value.trim();});
  [["year","venue-import-year"],["release_year","venue-import-release"]].forEach(([key,id])=>{if($(id).value)defaults[key]=Number($(id).value);});
  try{
    if(file.size>10000000)throw new Error("目录文件最多 10 MB，请拆分后导入。");
    $("venue-import-status").textContent="正在验证并写入；遇到无效行将整批回滚……";
    const result=await api("venues/import-file",{filename:file.name,text:await file.text(),defaults,title:$("venue-import-title").value.trim()});
    $("venue-import-status").textContent=`${result.duplicate?"该目录已存在，本次未重复写入":"已保存"}：${result.entry_count} 条；用户提供，未独立核验。`;
    await refreshVenueStats();
  }catch(error){$("venue-import-status").textContent=error.message;toast(error.message);}finally{input.value="";input.disabled=false;}
};

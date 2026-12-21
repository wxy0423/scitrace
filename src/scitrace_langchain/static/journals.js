"use strict";
// Source bytes are kept in browser memory only; imports store normalized rows.
const journalImport={file:null,inspection:null,preview:null,payload:null,columns:[],busy:false};
$("journal-date").value=new Date().toISOString().slice(0,10);
function invalidateJournalPreview(){
  journalImport.preview=null;journalImport.payload=null;$("journal-commit").disabled=true;
  $("journal-preview-result").replaceChildren();
}
$("journal-import-form").addEventListener("input",invalidateJournalPreview);
$("journal-profile").addEventListener("change",()=>{
  $("journal-source").value=$("journal-profile").value==="jcr"?"https://jcr.clarivate.com/":"https://mjl.clarivate.com/collection-list-downloads";
  $("journal-scie-only").checked=false;$("journal-scie-only").disabled=$("journal-profile").value!=="mjl_scie";
});
$("journal-file").onchange=()=>{
  journalImport.file=null;journalImport.inspection=null;journalImport.columns=[];
  $("journal-columns").replaceChildren();$("journal-sample").replaceChildren();
  $("journal-sheet").replaceChildren(new Option("读取文件后选择",""));invalidateJournalPreview();
};
async function journalFile(){
  const file=$("journal-file").files[0];if(!file)throw new Error("请先选择原始目录文件。");
  if(file.size>8000000)throw new Error("原始文件最多 8 MB，请拆分后导入。");
  if(!journalImport.file){
    const bytes=new Uint8Array(await file.arrayBuffer());let binary="";
    for(let i=0;i<bytes.length;i+=32768)binary+=String.fromCharCode(...bytes.subarray(i,i+32768));
    journalImport.file={filename:file.name,content_base64:btoa(binary)};
  }
  return {...journalImport.file,sheet:$("journal-sheet").value,header_row:Number($("journal-header").value)};
}
function journalBusy(busy){
  journalImport.busy=busy;
  $("journal-import-form").querySelectorAll("input,select,button").forEach(e=>e.disabled=busy);
  if(!busy){$("journal-scie-only").disabled=$("journal-profile").value!=="mjl_scie";$("journal-commit").disabled=!journalImport.preview?.can_import;}
}
$("journal-inspect").onclick=async()=>{
  if(journalImport.busy)return;invalidateJournalPreview();
  journalBusy(true);
  try{
    const payload=await journalFile();
    const r=await api("journal-sources/inspect",payload);journalImport.inspection=r;
    $("journal-header").value=r.header_row;
    if(r.format==="clarivate_jcr_csv"){
      $("journal-profile").value="jcr";$("journal-scie-only").checked=false;
      if(!$("journal-year").value)$("journal-year").value=r.source_year;
      if($("journal-source").value==="https://mjl.clarivate.com/collection-list-downloads")$("journal-source").value="https://jcr.clarivate.com/";
    }
    $("journal-sheet").replaceChildren(...(r.sheets.length?r.sheets.map(s=>new Option(s,s)): [new Option("CSV / TSV 无工作表","")]));
    $("journal-sheet").value=r.sheet;
    const root=$("journal-columns");root.replaceChildren();journalImport.columns=[];
    r.fields.forEach(f=>{
      const label=node("label",f.label),select=node("select");select.setAttribute("aria-label",f.label+"对应列");
      select.append(new Option("不导入此字段",""),...r.headers.map(h=>new Option(h,h)));
      select.value=r.mapping[f.id]||"";label.append(select);root.append(label);journalImport.columns.push([f.id,select]);
    });
    $("journal-sample").replaceChildren(node("p",`${r.row_count} 行数据 · ${r.encoding}。请核对列映射；读取和预览不会写入数据库。`,"hint"),table(r.headers,r.sample.map(r=>r.headers.map(h=>r.values[h]))));
    if(r.source_filter)$("journal-sample").prepend(node("p",`已识别 JCR 原始导出 · 指标年 ${r.source_year} · 表头第 ${r.header_row} 行；筛选说明与尾注不作为期刊数据。`,"hint"));
    if(!$("journal-title").value)$("journal-title").value=payload.filename.replace(/\.[^.]+$/,"").slice(0,150);
  }catch(error){toast(error.message);}finally{journalBusy(false);}
};
$("journal-sheet").onchange=()=>{journalImport.inspection=null;invalidateJournalPreview();$("journal-columns").replaceChildren();journalImport.columns=[];};
$("journal-header").onchange=()=>{journalImport.inspection=null;invalidateJournalPreview();$("journal-columns").replaceChildren();journalImport.columns=[];};
$("journal-import-form").onsubmit=async e=>{
  e.preventDefault();if(journalImport.busy)return;invalidateJournalPreview();
  try{
    if(!journalImport.inspection)throw new Error("请先读取列名；修改工作表或表头行后需要重新读取。");
    const mapping=Object.fromEntries(journalImport.columns.filter(([,s])=>s.value).map(([k,s])=>[k,s.value]));
    const defaults={edition:$("journal-edition").value.trim(),source_url:$("journal-source").value.trim(),checked_at:$("journal-date").value};
    if($("journal-year").value)defaults.year=Number($("journal-year").value);
    if($("journal-release").value)defaults.release_year=Number($("journal-release").value);
    const payload={...await journalFile(),profile:$("journal-profile").value,mapping,defaults,title:$("journal-title").value.trim(),scie_only:$("journal-scie-only").checked};
    journalBusy(true);const r=await api("journal-sources/preview",payload);
    journalImport.preview=r;journalImport.payload=payload;
    const root=$("journal-preview-result");root.replaceChildren(node("p",`共 ${r.total_rows} 行：可导入 ${r.valid_rows} 行，展开为 ${r.rating_count} 条学科评价；错误 ${r.error_count} 行，非 SCIE 排除 ${r.excluded_count} 行。`),node("p",r.scope,"hint"));
    if(r.sample.length)root.append(table(["期刊","ISSN","体系","等级","年份","学科"],r.sample.map(v=>[v.venue,v.issns.join(" / "),v.scheme,v.rank,v.year,v.category])));
    r.errors.forEach(v=>root.append(node("p",`第 ${v.line} 行：${v.error}`,"error-note")));
    (r.warnings||[]).forEach(v=>root.append(node("p",`第 ${v.line} 行：${v.field} ${v.value} 校验异常，原值保留，未作为本次目录的匹配标识。`,"hint")));
    if(r.excluded.length){const d=disclosure("查看被排除的索引记录");r.excluded.forEach(v=>d.append(node("p",`第 ${v.line} 行：${v.venue} · ${v.reason}`)));root.append(d);}
    if(!r.can_import)root.append(node("p","请修正后重新预览；不会跳过错误行后部分入库。","hint"));
  }catch(error){toast(error.message);}finally{journalBusy(false);}
};

const jcrBatch={payload:null,preview:null,busy:false};
$("jcr-batch-date").value=new Date().toISOString().slice(0,10);
function invalidateJcrBatch(){jcrBatch.payload=null;jcrBatch.preview=null;$("jcr-batch-commit").disabled=true;$("jcr-batch-result").replaceChildren();}
$("jcr-batch-form").addEventListener("input",invalidateJcrBatch);
$("jcr-batch-files").addEventListener("change",invalidateJcrBatch);
function jcrBatchBusy(value){
  jcrBatch.busy=value;$("jcr-batch-form").querySelectorAll("input,button").forEach(e=>e.disabled=value);
  if(!value)$("jcr-batch-commit").disabled=!jcrBatch.preview?.can_import;
}
$("jcr-batch-form").onsubmit=async e=>{
  e.preventDefault();if(jcrBatch.busy)return;invalidateJcrBatch();jcrBatchBusy(true);
  try{
    const selected=[...$("jcr-batch-files").files];
    if(!selected.length||selected.length>50||selected.reduce((n,f)=>n+f.size,0)>8000000)throw new Error("请选择 1–50 份原始 CSV，合计最多 8 MB。");
    const files=[];
    for(const file of selected){
      if(!/\.csv$/i.test(file.name))throw new Error("批量入口仅支持 JCR 原始 CSV。");
      const bytes=new Uint8Array(await file.arrayBuffer());let binary="";
      for(let i=0;i<bytes.length;i+=32768)binary+=String.fromCharCode(...bytes.subarray(i,i+32768));
      files.push({filename:file.name,content_base64:btoa(binary)});
    }
    const payload={files,title:$("jcr-batch-title").value.trim(),defaults:{edition:$("jcr-batch-edition").value.trim(),source_url:$("jcr-batch-source").value.trim(),checked_at:$("jcr-batch-date").value}};
    const r=await api("journal-sources/batch-preview",payload);jcrBatch.payload=payload;jcrBatch.preview=r;
    const root=$("jcr-batch-result");root.replaceChildren(node("p",`${r.file_count} 份文件 · 指标年 ${r.receipt.source_year} · ${r.rating_count} 条学科记录；错误 ${r.error_count}、冲突 ${r.conflict_count}、标识符提示 ${r.warning_count}。`));
    const details=disclosure("查看每份文件、来源与格式处理");
    details.append(table(["文件","指标年","表头行","清除尾注","文件 SHA-256"],r.receipt.files.map(f=>[f.filename,f.source_year,f.header_row,f.normalization?.footer_records||0,f.file_sha256])));root.append(details);
    r.errors.forEach(v=>root.append(node("p",`${v.file} 第 ${v.line} 行：${v.error}`,"error-note")));
    r.conflicts.forEach(v=>root.append(node("p",`${v.venue} / ${v.category}：分区或身份存在冲突，整批不导入。`,"error-note")));
    r.warnings.forEach(v=>root.append(node("p",`${v.file} 第 ${v.line} 行：${v.field} ${v.value} 校验异常，原始字段保留，未作为本次导入的匹配标识。`,"hint")));
    if(r.duplicate_observations)root.append(node("p",`${r.duplicate_observations} 条同刊同学科重复观察保留来源，不取最佳分区。`,"hint"));
    if(!r.can_import)root.append(node("p","请修正问题后重新预览。本次尚未入库。","hint"));
  }catch(error){toast(error.message);}finally{jcrBatchBusy(false);}
};
$("jcr-batch-commit").onclick=async()=>{
  if(jcrBatch.busy||!jcrBatch.preview?.can_import)return;jcrBatchBusy(true);
  try{
    const result=await api("journal-sources/batch-import",{...jcrBatch.payload,preview_sha256:jcrBatch.preview.preview_sha256});
    jcrBatch.preview=null;$("jcr-batch-result").replaceChildren(node("p",`${result.duplicate?"相同目录已存在，未重复写入":"整批导入成功"}：${result.entry_count} 条评价。${result.metadata?.identity_warnings?.length||0} 处同名异号保留独立身份，请展开目录来源核对。旧论文可按当前目录重新比对。`));
    await refreshVenueStats();venueOffset=0;await browseVenues();
  }catch(error){toast(error.message);}finally{jcrBatchBusy(false);}
};
$("journal-commit").onclick=async()=>{
  if(journalImport.busy||!journalImport.preview?.can_import)return;
  const payload={...journalImport.payload,preview_sha256:journalImport.preview.preview_sha256};
  journalBusy(true);
  try{
    const r=await api("journal-sources/import",payload);journalImport.preview=null;
    $("journal-preview-result").replaceChildren(node("p",`${r.duplicate?"目录已存在，无重复写入":"导入成功"}：${r.entry_count} 条评价。${r.metadata?.identity_warnings?.length||0} 处同名异号保留独立身份，请在目录来源中核对。旧论文结果请点击“按当前目录重新比对这些论文”。`));
    await refreshVenueStats();venueOffset=0;await browseVenues();
  }catch(error){toast(error.message);}finally{journalBusy(false);}
};

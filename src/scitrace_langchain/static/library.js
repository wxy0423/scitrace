"use strict";
// Project scope is explicit. Never select a version from another project as a fallback.
async function reloadLibrary(preferred){
  await refreshProject();await loadSnapshots(preferred);
  await refreshManuscripts();await refreshMatrixReferences();
}
function refreshAttachOptions(){
  const select=$("attach-snapshot"),previous=select.value;
  const attached=new Set((workspace.details?.references||[]).map(r=>r.snapshot_id));
  const items=state.allSnapshots.filter(s=>!s.deleted&&!attached.has(s.id));
  select.replaceChildren(new Option(items.length?"选择要加入的已有文档版本":"没有尚未加入的可用版本",""));
  items.forEach(s=>select.append(new Option(snapshotLabel(s.id),s.id)));
  if(items.some(s=>s.id===previous))select.value=previous;
}
function renderDeletedSnapshots(){
  const ids=selectedProject()?new Set((workspace.details?.members||[]).filter(m=>m.target_kind==="snapshot").map(m=>m.target_id)):null;
  const items=state.allSnapshots.filter(s=>s.deleted&&(!ids||ids.has(s.id))),root=$("deleted-version-list");
  root.replaceChildren(items.length?table(["已删除版本","操作"],items.map(s=>[snapshotLabel(s.id),action("恢复版本",async()=>{
    await api(`snapshots/${s.id}/restore`,{});await reloadLibrary(s.id);resetAnswerForSnapshot();
    toast("版本已恢复，原有项目关联也恢复可用。");
  })])):node("p","当前范围没有已删除版本。","muted"));
}
let snapshotDeletionTarget=null;
$("manage-versions").onclick=()=>{switchPage("knowledge");$("version-management").scrollIntoView({behavior:"smooth",block:"start"});};
$("refresh-versions").onclick=()=>run($("refresh-versions"),()=>reloadLibrary(state.snapshot));
$("delete-snapshot").onclick=()=>run($("delete-snapshot"),async()=>{
  const ident=requireSnapshot(),preview=await api(`snapshots/${ident}/deletion-preview`);
  snapshotDeletionTarget=ident;$("snapshot-delete-ack").checked=false;$("snapshot-delete-error").textContent="";
  $("snapshot-delete-note").textContent=`将删除 ${snapshotLabel(ident)}。包含 ${preview.documents} 份文档，关联 ${preview.projects.length} 个项目。`;
  $("snapshot-delete-projects").textContent=preview.projects.length?`受影响项目：${preview.projects.map(p=>p.title).join("、")}。该版本将从这些项目的可用列表一并移除。`:"此版本尚未关联项目。";
  $("snapshot-delete-history").textContent=`保留 ${preview.historical_answers} 条历史回答、${preview.historical_evaluations} 条评测的原文与回放。${preview.scope}。`;
  $("snapshot-delete-confirm").disabled=!preview.can_delete;
  if(preview.busy_jobs)$("snapshot-delete-error").textContent=`仍有 ${preview.busy_jobs} 个排队或执行中的任务，请停止并等待结束后重新打开此窗口。`;
  $("snapshot-delete-dialog").showModal();
});
$("snapshot-delete-cancel").onclick=()=>$("snapshot-delete-dialog").close();
$("snapshot-delete-form").onsubmit=async event=>{
  event.preventDefault();if(!snapshotDeletionTarget)return;
  if(!$("snapshot-delete-ack").checked){$("snapshot-delete-error").textContent="请先确认已了解删除范围。";return;}
  const button=$("snapshot-delete-confirm");button.disabled=true;
  try{
    await api(`snapshots/${snapshotDeletionTarget}/delete`,{confirm_id:snapshotDeletionTarget});
    $("snapshot-delete-dialog").close();snapshotDeletionTarget=null;
    await reloadLibrary();resetAnswerForSnapshot();
    toast("文档版本已从可用列表删除；历史来源保留，可在“已删除版本”恢复。");
  }catch(error){$("snapshot-delete-error").textContent=error.message;}
  finally{button.disabled=false;syncWorkspace();}
};

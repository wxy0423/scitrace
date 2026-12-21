// Exercise the actual browser handlers with an in-memory DOM and API fixture.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict'),path=require('node:path');
const root=path.join(__dirname,'../src/scitrace_langchain/static');
class El{
  constructor(tag='div',text=''){this.tag=tag;this.textContent=String(text);this.children=[];this._value=null;this.classList={add(){},remove(){},toggle(){}};this.checked=false;this.hidden=false;this.disabled=false;}
  append(...items){this.children.push(...items);}
  replaceChildren(...items){this.children=items;this.textContent='';this._value=null;}
  get options(){return this.children.filter(c=>c.tag==='option');}
  get value(){if(this.tag==='select')return this._value===null?(this.options[0]?.value||''):(this.options.some(o=>o.value===this._value)?this._value:'');return this._value||'';}
  set value(v){this._value=String(v);}
  addEventListener(){} focus(){} scrollIntoView(){} click(){return this.onclick?.();}
  querySelector(){return new El();} querySelectorAll(){return [];}
  showModal(){this.open=true;}close(){this.open=false;}
  allText(){return [this.textContent,...this.children.map(c=>c.allText?.()||'')].join(' ');}
  descendants(){return [this,...this.children.flatMap(c=>c.descendants?.()||[])];}
}
const html=fs.readFileSync(path.join(root,'index.html'),'utf8'),elements=new Map();
for(const m of html.matchAll(/<([a-z0-9]+)[^>]*\bid="([^"]+)"[^>]*>/g))elements.set(m[2],new El(m[1]));
const get=id=>{assert(elements.has(id),'Missing HTML element '+id);return elements.get(id);};
function Option(text,value){const e=new El('option',text);e.value=value;return e;}
const storage=new Map(),calls=[],versions=[
  {id:'snapshot_a',version_number:1,documents:1,source:'a.md',deleted:false},
  {id:'snapshot_b',version_number:2,documents:1,source:'b.md',deleted:false},
  {id:'snapshot_old',version_number:3,documents:1,source:'older-a.md',deleted:false}];
const projects={A:{id:'A',title:'项目 A',topic:'fall',ids:['snapshot_a','snapshot_old']},B:{id:'B',title:'项目 B',topic:'fusion',ids:['snapshot_b']},C:{id:'C',title:'空项目',topic:'empty',ids:[]}};
const detail=id=>({...projects[id],members:projects[id].ids.map(target_id=>({target_id,target_kind:'snapshot'})),references:projects[id].ids.filter(id=>!versions.find(s=>s.id===id).deleted).map(snapshot_id=>({snapshot_id,sources:[versions.find(s=>s.id===snapshot_id).source]}))});
let delayed=null;
async function apiMock(url,body){
  calls.push({url,body});const [p,q]=url.split('?'),params=new URLSearchParams(q||'');
  if(url===delayed?.url){const d=delayed;delayed=null;await d.promise;}
  if(p==='snapshots')return versions.filter(s=>(params.get('include_deleted')==='true'||!s.deleted)&&(!params.get('project_id')||projects[params.get('project_id')].ids.includes(s.id))).slice().reverse();
  if(p==='papers'||p==='manuscripts')return [];
  if(p.startsWith('projects/')){
    const [,id,action]=p.split('/');
    if(action==='attach'){projects[id].ids.push(body.target_id);return {};}
    return detail(id);
  }
  if(p==='import'){
    const id='snapshot_uploaded';versions.push({id,version_number:4,documents:1,source:body.documents[0].source,deleted:false});
    if(body.project_id)projects[body.project_id].ids.push(id);return {snapshot_id:id};
  }
  if(p.startsWith('snapshots/')){
    const [,id,action]=p.split('/'),s=versions.find(s=>s.id===id);assert(s);
    if(action==='deletion-preview')return {snapshot_id:id,documents:1,projects:Object.values(projects).filter(p=>p.ids.includes(id)),historical_answers:2,historical_evaluations:1,can_delete:true,busy_jobs:0,scope:'保留历史'};
    if(action==='delete'){assert.equal(body.confirm_id,id);s.deleted=true;return {status:'deleted'};}
    if(action==='restore'){s.deleted=false;return {status:'active'};}
    return {id,documents:[{source:s.source,version:'hash',lines:2}],chunks:1};
  }
  throw new Error('Unexpected API '+url);
}
const context=vm.createContext({console,Node:El,Option,URLSearchParams,TextDecoder,Uint8Array,Blob,
  setTimeout(){return 1;},clearTimeout(){},setInterval(){},
  document:{getElementById:get,createElement:tag=>new El(tag),createTextNode:t=>new El('text',t),querySelector:()=>new El(),querySelectorAll:()=>[],addEventListener(){}},
  localStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},
  window:{addEventListener(){}},history:{replaceState(){}},location:{pathname:'/',search:''},apiMock});
for(const f of ['app.js','academic.js','workspace.js','library.js'])vm.runInContext(fs.readFileSync(path.join(root,f),'utf8'),context,{filename:f});
vm.runInContext('api=apiMock;',context);
const evalJs=code=>vm.runInContext(code,context);
get('research-project').append(new Option('全部',''),...Object.values(projects).map(p=>new Option(p.title,p.id)));
get('answer-mode').append(new Option('原文','extractive'));get('paper-discovery-mode').append(new Option('基础','basic'));
async function choose(id){get('research-project').value=id;await evalJs('chooseProject()');}
(async()=>{
  await choose('A');assert.equal(evalJs('state.snapshot'),'snapshot_old');
  assert.equal(get('snapshot').options.length,2);assert(get('document-list').allText().includes('older-a.md'));assert(!get('document-list').allText().includes('b.md'));
  await choose('B');assert.equal(evalJs('state.snapshot'),'snapshot_b');assert.equal(get('version-base').options.length,1);
  assert.deepEqual(get('article-reference').options.map(o=>o.value),['','snapshot_b']);assert.deepEqual(get('matrix-reference').options.map(o=>o.value),['','snapshot_b']);
  await choose('C');assert.equal(evalJs('state.snapshot'),'');assert.equal(get('snapshot-stats').children.length,0);assert.equal(get('version-base').options.length,0);assert(!get('document-list').allText().includes('b.md'));assert(get('ask').disabled);
  await choose('A');assert.equal(evalJs('state.snapshot'),'snapshot_old');
  get('attach-snapshot').value='snapshot_b';await get('attach-reference').click();assert.equal(evalJs('state.snapshot'),'snapshot_b');assert(projects.A.ids.includes('snapshot_b'));
  get('import-mode').value='new';const bytes=new TextEncoder().encode('Imported fixture body.');
  await get('documents').onchange({target:{files:[{name:'upload.md',size:bytes.length,arrayBuffer:async()=>bytes.buffer}],value:'fake'}});
  assert.equal(calls.find(c=>c.url==='import').body.project_id,'A');assert.equal(evalJs('state.snapshot'),'snapshot_uploaded');
  await get('delete-snapshot').click();assert(get('snapshot-delete-dialog').open);assert(get('snapshot-delete-history').allText().includes('2'));
  await get('snapshot-delete-form').onsubmit({preventDefault(){}});assert(!versions.find(s=>s.id==='snapshot_uploaded').deleted);
  get('snapshot-delete-ack').checked=true;await get('snapshot-delete-form').onsubmit({preventDefault(){}});
  assert(versions.find(s=>s.id==='snapshot_uploaded').deleted);assert(!get('snapshot').options.some(o=>o.value==='snapshot_uploaded'));assert(get('deleted-version-list').allText().includes('恢复版本'));
  const restore=get('deleted-version-list').descendants().find(e=>e.textContent==='恢复版本');await restore.click();assert.equal(evalJs('state.snapshot'),'snapshot_uploaded');
  // A stale response must not overwrite a subsequent project selection.
  let release;delayed={url:'snapshots?project_id=A',promise:new Promise(r=>release=r)};
  const earlier=evalJs('loadSnapshots()');evalJs('workspace.project={id:"B",title:"项目 B"};workspace.details=null;');
  const latest=evalJs('loadSnapshots()');await latest;release();await earlier;
  assert.equal(evalJs('state.snapshot'),'snapshot_b');assert.deepEqual(get('snapshot').options.map(o=>o.value),['snapshot_b']);
  process.stdout.write('8 library UI scenarios passed: project scope, scoped references, empty state, remembered selection, explicit reuse, scoped upload, delete/restore, stale response.\n');
})().catch(e=>{process.stderr.write(e.stack+'\n');process.exit(1);});

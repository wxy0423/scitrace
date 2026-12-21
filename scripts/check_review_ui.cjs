// Run the actual review rendering/adoption handlers against a small DOM.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(require('node:path').join(__dirname,'../src/scitrace_langchain/static/academic.js'),'utf8');
const functions=source.slice(source.indexOf('function articleReviewText('),source.indexOf('document.querySelector(\'[data-page="papers"]\')'));
class El{
  constructor(tag,text){this.tag=tag;this.text=text===undefined?'':String(text);this.children=[];this.checked=false;}
  append(...items){this.children.push(...items);}
  replaceChildren(...items){this.children=items;this.text='';}
  descendants(){return [this,...this.children.flatMap(c=>c.descendants())];}
  allText(){return [this.text,...this.children.map(c=>c.allText())].join(' ');}
}
function render(record){
  const root=new El('div'),calls=[],loaded=[],shown=[],downloads=[];
  const context=vm.createContext({state:{},history:{replaceState(){}},switchPage(){},
    node:(tag,text)=>new El(tag,text),document:{createTextNode:t=>new El('text',t)},$:(id)=>root,
    disclosure:s=>new El('details',s),renderFeedback(){},feedbackText:()=>'',
    action:(s,f)=>Object.assign(new El('button',s),{click:f}),showDetails(){},
    issueNames:{language:'表达',consistency:'内部一致性'},verificationNames:{internal:'内部检查'},statusNames:{success:'成功',blocked:'未发布'},
    api:async(path,body)=>{calls.push({path,body});return {id:'manuscript_new',text:'We detect falls. TP=80, FN=20, Recall=99%.'};},
    loadManuscript:r=>loaded.push(r),refreshManuscripts:async()=>{},showText:(...a)=>shown.push(a),
    saveBlob:(...a)=>downloads.push(a),Blob,checkSources(){},download(){},openSource(){}});
  vm.runInContext(functions+'\nvar render=showArticleReview;var exportText=articleReviewText;',context);
  context.render(record);return {root,calls,loaded,shown,downloads,exportText:context.exportText};
}
const record={id:'answer_review',status:'success',task_type:'article_review',question:'Check the test manuscript',
  manuscript_id:'manuscript_original',evidence:[],usage:{model_calls:10,total_tokens:30000},latency_ms:1000,
  article_review:{summary:'Detected a repeated word and an unresolved metric conflict.',issues:[
    {id:'i1',category:'language',evidence_status:'internal',paragraph_id:'p0001',quote:'detect detect',reason:'Repeated word',replacement:'detect',citations:[]},
    {id:'i2',category:'consistency',evidence_status:'internal',paragraph_id:'p0002',quote:'Recall=99%',reason:'Verify denominator',replacement:'',citations:[]}]}};
(async()=>{
  let ui=render(record);
  assert(ui.root.allText().includes('Recall=99%'));
  assert(ui.root.allText().includes('先核实数据或证据，不自动修改'));
  const boxes=ui.root.descendants().filter(e=>e.type==='checkbox');assert.equal(boxes.length,1);assert(!boxes[0].checked);
  const apply=ui.root.descendants().find(e=>e.text==='采纳选中项，生成新版本');
  await assert.rejects(apply.click(),/逐项确认/);assert.equal(ui.calls.length,0);
  boxes[0].checked=true;await apply.click();
  assert.equal(ui.calls[0].path,'reviews/answer_review/apply');assert.deepEqual(Array.from(ui.calls[0].body.issue_ids),['i1']);
  assert.equal(ui.loaded[0].id,'manuscript_new');assert.equal(ui.downloads[0][0],'scitrace-revised.md');
  assert.equal(record.article_review.issues[0].quote,'detect detect');
  const exported=ui.exportText(record);assert(exported.includes('先核实依据，不自动改写'));assert(exported.includes('30000'));
  ui=render({...record,status:'blocked',error:'来源核对失败'});
  assert(ui.root.allText().includes('来源核对失败'));
  assert(!ui.root.allText().includes('detect detect'));assert(!ui.root.descendants().some(e=>e.type==='checkbox'));
  assert(!ui.exportText({...record,status:'blocked',error:'来源核对失败'}).includes('detect detect'));
  process.stdout.write('4 review UI scenarios passed: render, explicit adoption, export, blocked result.\n');
})().catch(e=>{process.stderr.write(e.stack+'\n');process.exit(1);});

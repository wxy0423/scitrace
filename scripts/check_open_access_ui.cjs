// Run the actual new button handler against a tiny DOM; no browser or network.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(require('node:path').join(__dirname,'../src/scitrace_langchain/static/academic.js'),'utf8');
const handler=source.slice(source.indexOf('function paperFulltextControl('),source.indexOf('function showPaperSearch('));
class El{
  constructor(tag,text){this.tag=tag;this.text=text===undefined?'':String(text);this.children=[];this.disabled=false;this.value='';}
  append(...items){this.children.push(...items);}
  replaceChildren(...items){this.text='';this.children=items;}
  allText(){return [this.text,...this.children.map(c=>c.allText())].join(' ');}
}
async function scenario(result,{project='project_one',fail=false}={}){
  const calls=[],selected=[],elements=new Map(),academic={fulltextBusy:false};
  const context=vm.createContext({academic,state:{snapshot:'snapshot_base'},workspace:{details:{references:[{snapshot_id:'snapshot_base'}]}},
    node:(tag,text)=>new El(tag,text),document:{createTextNode:t=>new El('text',t)},
    action:(label,fn)=>Object.assign(new El('button',label),{click:fn}),selectedProject:()=>project,
    $:id=>{if(!elements.has(id))elements.set(id,new El('input'));return elements.get(id);},
    api:async(path,body)=>{calls.push({path,body});if(fail)throw new Error('offline failure');return result;},
    syncResearchControls(){},loadSnapshots:async id=>selected.push(id),refreshProject:async()=>{},
    refreshManuscripts:async()=>{},refreshMatrixReferences:async()=>{},resetAnswerForSnapshot(){},toast(){},
    showDetails(){},openSource(){},window:{open(){}},
  });
  vm.runInContext(handler+'\nvar root=paperFulltextControl({id:"paper_search_one"},{id:"paper_one"});',context);
  const root=context.root,button=root.children[0];
  if(!project){assert(button.disabled);return;}
  if(fail){await assert.rejects(button.click(),/offline failure/);assert(!academic.fulltextBusy);return;}
  await button.click();
  assert.equal(calls[0].path,'papers/paper_search_one/fulltext');
  assert.equal(calls[0].body.project_id,project);assert.equal(calls[0].body.base_snapshot_id,'snapshot_base');
  assert(!academic.fulltextBusy);
  if(result.status==='imported'){
    assert.deepEqual(selected,['snapshot_full']);assert(root.allText().includes('下载原始 PDF'));
    assert.equal(elements.get('article-reference').value,'snapshot_full');
    assert.equal(elements.get('matrix-reference').value,'snapshot_full');
    if(result.acquisition?.oa_asserted_by)assert(root.allText().includes(result.acquisition.oa_asserted_by));
  }else{assert.equal(selected.length,0);assert(root.allText().includes('本次未导入全文'));}
}
(async()=>{
  await scenario({}, {project:null});
  await scenario({status:'imported',message:'Saved',snapshot_id:'snapshot_full',source:'fulltext/study.md',
    fulltext_id:'fulltext_one',acquisition:{version:'acceptedVersion',license:'cc-by'},warnings:['Check reading order']});
  await scenario({status:'landing_page_only',message:'No PDF',landing_pages:['https://papers.example/article']});
  await scenario({}, {fail:true});
  await scenario({status:'imported',message:'Saved from PMC',snapshot_id:'snapshot_full',source:'fulltext/study.md',
    fulltext_id:'fulltext_cloud',acquisition:{oa_asserted_by:'PMC Open Access Cloud',version:'publishedVersion',license:'CC BY'},
    warnings:['PDF 文本层含 24 个不可打印控制字符，已替换为 �，请核对原始 PDF。']});
  process.stdout.write('5 open-access button scenarios passed (no external requests).\n');
})().catch(e=>{process.stderr.write(e.stack+'\n');process.exit(1);});

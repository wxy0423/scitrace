// Exercise actual render functions; no provider requests or browser globals.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(require('node:path').join(__dirname,'../src/scitrace_langchain/static/academic.js'),'utf8');
const functions=source.slice(source.indexOf('function renderPaperPlan('),source.indexOf('$("plan-papers").onclick'))+
  source.slice(source.indexOf('function showPaperSearch('),source.indexOf('async function refreshPapers('))+
  source.slice(source.indexOf('function showPaperDiscoveryFailure('),source.indexOf('$("papers-form").onsubmit'));
class El{
  constructor(tag,text){this.tag=tag;this.text=text===undefined?'':String(text);this.children=[];this.value='';}
  append(...items){this.children.push(...items);}
  replaceChildren(...items){this.children=items;this.text='';}
  get options(){return this.children.filter(c=>c.tag==='option');}
  descendants(){return [this,...this.children.flatMap(c=>c.descendants())];}
  allText(){return [this.text,...this.children.map(c=>c.allText())].join(' ');}
}
function render(record){
  const root=new El('div');
  const context=vm.createContext({academic:{},state:{snapshots:[]},workspace:{},teamRoles:{},
    node:(tag,text)=>new El(tag,text),document:{createTextNode:t=>new El('text',t)},
    $:()=>root,dateText:s=>s,disclosure:s=>new El('details',s),
    table:(headers,rows)=>new El('table',JSON.stringify([headers,rows])),
    action:(s,f)=>Object.assign(new El('button',s),{click:f}),selectedProject:()=>null,
    Option:function(label,value){return Object.assign(new El('option',label),{value});},
    discoveryStages:{docs_review:'核对筛选理由'},teamStages:{},
    paperFulltextControl:()=>new El('div','全文按钮'),showDetails(){}});
  vm.runInContext(functions+'\nvar render=showPaperSearch;var failure=showPaperDiscoveryFailure;',context);
  if(record.status==='failed')context.failure(record);else context.render(record);return root;
}
const base={id:'paper_search_test',topic:'跌倒检测 深度学习',retrieved_at:'2026-10-20',papers:[],related_papers:[],
  filters:{quality_filter:'all',min_citations:0},excluded:[],candidate_count:10,request_count:2,matched_count:0};
const paper=(id,relation)=>({id,relation,title:'A returned paper title',authors:[],year:2025,doi:'10.1234/'+id,
  url:'https://doi.org/10.1234/'+id,venue:'Example Journal',publication_type:'journal-article',reading_scope:'metadata_only',
  agent_screening:{reason:'标题支持候选相关性，未核实全文。',citations:[{field:'title',quote:'A returned paper title'}]}});
let root=render({...base,papers:[paper('one','direct')],related_papers:[paper('two','related')],matched_count:1,
  team:{roles:[]},usage:{total_tokens:1234},model_calls:10});
const checks=root.descendants().filter(e=>e.type==='checkbox');
assert.equal(checks.length,2);assert(checks[0].checked);assert(!checks[1].checked);
assert(root.allText().includes('Agent 联想扩展阅读'));assert(root.allText().includes('标题支持候选相关性'));
assert(root.allText().includes('1234'));
root=render({...base,filters:{quality_filter:'ccf_a',min_citations:20},
  screening_summary:{first_rejection_counts:{'引用次数未达到门槛或来源未提供次数':10}},
  diagnostic_candidates:[{title:'Filtered item',venue:'Example Journal',reason:'未达到被引门槛',selectable:false}]});
assert.equal(root.descendants().filter(e=>e.type==='checkbox').length,0);
assert(root.allText().includes('ccf_a'));assert(root.allText().includes('Filtered item'));
assert(root.allText().includes('不表示领域没有论文'));
root=render({...base,matched_count:3,agent_exclusions:[{paper_id:'one',decision:'uncertain',reason:'证据不足'}]});
assert(root.allText().includes('3 篇原主题候选通过规则筛选'));assert(root.allText().includes('证据不足'));
assert(!root.allText().includes('没有原主题论文通过全部筛选'));
root=render({...base,papers:[{...paper('legacy',undefined),agent_screening:undefined}]});
assert(root.descendants().some(e=>e.type==='checkbox'&&e.checked));
root=render({status:'failed',unreviewed_search_id:'raw_fixture',failed_stage:'docs_review',candidate_counts:{direct:10,related:6},
  candidate_screening_gate:{errors:[{code:'quote_mismatch',paper_id:'paper_fixture',found_in_field:'title',labelled_field:'abstract'}]}});
assert(root.allText().includes('已经获取 10 篇原主题候选、6 篇相关方向候选'));
assert(root.allText().includes('原文来自标题，却被标记为摘要'));assert(root.allText().includes('核对筛选理由'));
assert(!root.descendants().some(e=>e.type==='checkbox'));
root=render({status:'failed',unreviewed_search_id:'legacy_raw'});
assert(root.allText().includes('这不表示没有搜到论文'));
process.stdout.write('6 paper discovery render scenarios passed (no external requests).\n');

// Offline QA renderer and shared feedback view; no browser or requests.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const source = fs.readFileSync(path.join(__dirname, '../src/scitrace_langchain/static/app.js'), 'utf8');
const overview = source.slice(source.indexOf('function overviewNotice('), source.indexOf('function answerText('));
const start = source.indexOf('function showAnswer(');
const renderer = source.slice(start, source.indexOf('\n$("cases")', start));
const feedback = fs.readFileSync(path.join(__dirname, '../src/scitrace_langchain/static/feedback.js'), 'utf8');
const feedbackRenderer = feedback.slice(0, feedback.indexOf('for(const prefix'));
if (!process.argv.slice(2).length) throw new Error('Pass one or more saved answer JSON files.');
for (const filename of process.argv.slice(2)) {
  const record = JSON.parse(fs.readFileSync(filename, 'utf8'));
  const displayed = [];
  const element = () => ({append() {}, replaceChildren() {}, classList: {remove() {}}});
  const context = vm.createContext({
    state: {}, history: {replaceState() {}}, $: element,
    node: (tag, text) => { if (typeof text === 'string') displayed.push(text); return element(); },
    action: element, disclosure: element, table: element, metricBar: element,
    readableFailure: () => '', snapshotLabel: () => 'offline fixture',
    modeNames: {}, statusNames: {}, methods: {}, teamRoles: {}, teamStages: {}, taskNames: {},
    record,
  });
  const isQA = !record.task_type || record.task_type === 'qa';
  vm.runInContext(feedbackRenderer + '\n' + overview + '\n' + renderer + '\n' +
    (isQA ? 'showAnswer(record);' : 'renderFeedback(node("section"),record);'), context);
  const scope = record.encoder?.document_scope;
  if (isQA && scope) {
    assert(displayed.some(t => t.includes(`候选覆盖 ${scope.covered_documents}/${scope.total_documents}`)));
    assert(displayed.some(t => t.includes('整体概览覆盖选材')));
  }
  if (isQA && record.quote_bindings?.length) assert(displayed.some(t => t.includes('原始 Writer 交接与定位回执保留')));
  if (isQA && record.team?.output_policy) assert(displayed.some(t => t.includes('单次响应输出上限')));
  for (const [id, assessment] of Object.entries(record.feedback?.response_checks || {})) {
    if (assessment.status !== 'unverified') continue;
    const response = record.feedback.responses.find(a => a.request_id === id);
    assert(response, 'Quarantine requires the immutable raw response.');
    assert(!displayed.includes(response.answer), 'Unverified answer must not be rendered as evidence.');
    const txt = vm.runInContext('feedbackText(record)', context);
    assert(!txt.includes(response.answer), 'Ordinary TXT must omit the raw unverified answer.');
    assert(txt.includes('补证未通过内容核对，已隔离，未用于答案'));
    assert(displayed.some(t => t.includes('补证未通过内容核对，已隔离，未用于答案')));
  }
  process.stdout.write(JSON.stringify({record: path.basename(filename), answer_rendered: isQA,
    feedback_rendered: true, overview: isQA && !!scope}) + '\n');
}

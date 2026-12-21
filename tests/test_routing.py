"""No external model, private data or production state used here."""
import time
import pytest
from fastapi.testclient import TestClient
from scitrace_langchain.api import create_app
from scitrace_langchain.model import ModelSettings, ProviderFailure
from scitrace_langchain.routing import route
from scitrace_langchain.service import Service
from scitrace_langchain.store import Store
from scitrace_langchain.team_bridge import LangGraphBridge

@pytest.mark.parametrize("text,mode,kind",[
    ("哪个日志文件汇总所有组件日志？","model","qa"),
    ("论文甲的研究样本有多少？","model","qa"),
    ("How does conflict resolution work?","model","qa"),
    ("普通会话的 cron_id 是什么，使用什么方法获取？","agent","qa"),
    ("比较全量和增量更新的区别","agent","qa"),
    ("日志文件多大？保留多少个归档？","agent","qa"),
    ("比较两篇论文的实验协议和局限性","team","qa"),
    ("Compare the two studies and explain why their results differ.","team","qa"),
    ("研究结果有冲突，请说明原因","team","qa"),
    ("总结所有文档","team","qa"),
    ("制定跨平台部署方案并说明回退条件","team","implementation"),
    ("哪些结论有证据？请交叉核验。","team","qa"),
])
def test_policy(text,mode,kind):
    d=route(text)
    assert (d['mode'],d['task_type'],d['router_model_calls'])==(mode,kind,0)
    assert route(text,'evidence_matrix')['task_type']=='evidence_matrix'
    assert route(text,'article_review')['task_type']=='article_review'

def test_provider_default(monkeypatch):
    for k in ['API_KEY','DEEPSEEK_API_KEY','API_BASE','MODEL_NAME']:monkeypatch.delenv(k,raising=False)
    monkeypatch.setenv('DEEPSEEK_API_KEY','fixture-only')
    cfg=ModelSettings.from_env()
    assert cfg.api_base=='https://api.deepseek.com' and cfg.model=='deepseek-v4-flash'
    assert cfg.public()['configured'] and 'fixture-only' not in str(cfg.public())
    monkeypatch.setenv('API_BASE','https://custom.invalid')
    assert not ModelSettings.from_env().api_key

class Policy:
    settings=ModelSettings(api_key="fake-test-no-provider")
    def __init__(self,action=None,fail=False):
        self.action=action
        self.calls=[]
        self.fail=fail
    def generate(self,query,evidence,*,allow_search=False):
        self.calls.append(allow_search)
        usage=dict(model_calls=1,input_tokens=7,output_tokens=3,total_tokens=10,model_seconds=0)
        if allow_search and self.action:
            return self.action,usage
        if self.fail:raise ProviderFailure('test error',{'model_calls':1,'total_tokens':None})
        c=evidence[-1]
        return {"abstain":False,"claims":[{"text":c['text'],"citations":[{"chunk_id":c['id'],"quote":c["text"]}]}]},usage

def docs(s):
    return s.store.ingest([{'source':'a.md','text':'Alpha only supports a local setting.'},
                            {'source':'b.md','text':'Beta has a different configuration.'}])['snapshot_id']

def test_single_agent_new_evidence_and_replay(tmp_path):
    model=Policy(dict(action="search",query="Beta"))
    s=Service(Store(tmp_path),model=model)
    r=s.ask(docs(s),"Alpha？还要什么？",mode="auto")
    assert r["answer_mode"]=="agent" and model.calls==[True,False]
    assert r["routing"]["cited_sources"]==["b.md"]
    assert r["tool_trace"][0]["added_ids"] and r["usage"]["total_tokens"]==20
    assert s.replay(r["id"])["matches_saved_gate"]

def test_agent_keeps_partial_cost(tmp_path):
    model=Policy(dict(action="search",query="Alpha"),fail=True)
    s=Service(Store(tmp_path),model=model)
    r=s.ask(docs(s),"Alpha",mode="agent")
    assert r["tool_trace"][0]["duplicate"] and r["status"]=="provider_error"
    assert r["usage"]["total_tokens"] is None and r["usage"]["observed_total_tokens"]==10
    assert r['answer']['abstain']

@pytest.mark.parametrize("bad",[dict(action='delete',query='Alpha'),dict(action='search',query=' '),dict(action='search',query='x'*241)])
def test_reject_tool(tmp_path,bad):
    m=Policy(bad)
    s=Service(Store(tmp_path),model=m)
    r=s.ask(docs(s),"Alpha",mode="agent")
    assert r['status']=='provider_error' and r['usage']['total_tokens']==10 and m.calls==[True]

class Offline:
    def run(self,*a,**kw):
        return LangGraphBridge(ModelSettings()).run(*a,**kw,scripted=True)

def test_api_preview_default_and_manual_override(tmp_path):
    m=Policy()
    with TestClient(create_app(tmp_path,model=m)) as client:
        assert client.post('/api/route',json={'question':'比较两篇研究'}).json()['mode']=='team'
        assert not m.calls
        snap=client.post('/api/demo',json={}).json()['snapshot_id']
        payload=dict(snapshot_id=snap,question='哪个日志文件汇总所有组件日志？')
        r=client.post('/api/ask',json=payload).json()
        assert r['answer_mode']=='model' and r['routing']['mode']=='model'
        r=client.post('/api/ask',json=dict(payload,mode='extractive')).json()
        assert r['answer_mode']=='extractive' and 'routing' not in r and m.calls==[False]
        assert client.post('/api/ask',json=dict(payload,mode='auto',project_id='unknown')).status_code in (400,404)

def test_background_research_and_saved_receipt(tmp_path):
    m=Policy()
    with TestClient(create_app(tmp_path,model=m,team=Offline())) as client:
        snap=client.post('/api/demo',json={}).json()['snapshot_id']
        job=client.post('/api/ask',json={'snapshot_id':snap,'question':'生成调研报告，比较两份文档的 logging configuration'}).json()
        assert job['routing']['task_type']=='research'
        for _ in range(700):
            row=client.get('/api/jobs/'+job['job_id']).json()
            if row['status'] not in ('running','queued'):break
            time.sleep(.05)
        assert row['status']=='completed',row.get('error')
        ans=client.get('/api/records/'+row['result_id']).json()
        assert ans['team']['is_simulated'] and ans['status']=='success',ans.get('error')
        assert len(ans['routing']['roles_called'])==5 and ans['routing']['total_facets']==1
        assert ans['task_type']=='research' and not m.calls
        assert client.post('/api/replay/'+ans['id'],json={}).json()['matches_saved_gate']

class PanelPolicy(Policy):
    def __init__(self,fault=''):
        super().__init__()
        self.fault=fault
    def complete_json(self,system,data):
        if 'files' in data:
            obj={'searches':[{'source':f,'query':'setting','focus':'check '+f} for f in ('a.md','b.md')]}
        elif 'focus' in data:
            obj={'lines':([9999] if self.fault=='bad_line' else [r['id'] for r in data['lines']][:6]),'finding':'settings'}
        elif 'readers' in data:
            obj={'abstain':False,'claims':[{'text':c['text'],'lines':[c['id']]} for c in data['lines'][:2]]}
        else:
            ok=self.fault!='reject'
            obj={'approved':ok,'findings':[] if ok else ['missing evidence']}
        return obj,dict(input_tokens=8,output_tokens=2,total_tokens=10,model_seconds=0.02)

def panel_docs(s):
    return s.store.ingest([{'source':name+'.md','text':'\n'.join(name+' setting identifier '+str(i) for i in range(6))}
                           for name in ('a','b')])['snapshot_id']

def test_panel_persistence_more_than_nine_lines(tmp_path):
    s=Service(Store(tmp_path),model=PanelPolicy())
    d=s.ask(panel_docs(s),"比较两份文档的设置")
    assert d["status"]=="success" and d['usage']['total_tokens']==50
    assert d['team']['backend']=='parallel_readers_v1'
    assert len(d['team']['quote_index'])==12 and '10' in d['team']['quote_index']
    assert d['routing']['reader_count']==2
    assert s.store.get(d['id'])==d
    assert s.replay(d['id'])['matches_saved_gate']
    assert len([n for n in s.export_graph(d["id"])['nodes'] if n['kind']=='agent_role'])==5

@pytest.mark.parametrize("fault,expected",[('bad_line','team_error'),('reject','blocked')])
def test_panel_refuses_bad_evidence_and_failed_review(tmp_path,fault,expected):
    s=Service(Store(tmp_path),model=PanelPolicy(fault))
    d=s.ask(panel_docs(s),"比较两份文档的设置")
    assert d['status']==expected and not d['routing']['published']
    assert d['answer']['abstain'] and not d['answer']['claims']
    assert d['usage']['model_calls']<=7 and s.replay(d['id'])['matches_saved_gate']

def test_panel_budget_and_cancellation(tmp_path,monkeypatch):
    import threading
    s=Service(Store(tmp_path),model=PanelPolicy('reject'))
    snap=panel_docs(s)
    event=threading.Event()
    event.set()
    r=s.ask(snap,"比较两份文档的设置",cancel_event=event)
    assert r['status']=='cancelled' and r['usage']['model_calls']==0
    monkeypatch.setenv('SCITRACE_TEAM_MAX_CALLS','5')
    r=s.ask(snap,"比较两份文档的设置")
    assert r['status']=='team_error' and r['usage']['model_calls']==5 and r['answer']['abstain']

"""Opt-in DeepSeek evaluation. No private documents, no key in argv or on disk."""
import argparse, getpass, hashlib, json, os, sys, time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from scitrace_langchain.store import Store
from scitrace_langchain.model import ModelSettings, CompatibleModel
from scitrace_langchain.service import Service
from scitrace_langchain.retrieval import RetrievalConfig
from scitrace_langchain.routing import route

# Small artificial reports to test disagreement, version handling and missing evidence.
REPORTS=[
    {"source":"A.md","text":"# 研究甲 Orion\n固定版本为 Orion v1，使用随机窗口划分，训练与测试可能来自同一个人。主要终点为准确率，结果为 96%。研究甲没有报告跨被试召回率。"},
    {"source":"B.md","text":"# 研究乙 Orion\n使用 Orion v2，按被试划分训练集与测试集，主要终点为召回率，结果为 82%。研究乙没有报告准确率，也未与旧版在相同测试集上比较。"},
    {"source":"C.md","text":"# 研究丙 复核声明\n研究丙仅复核研究甲，确认其准确率来自随机划分。没有开展新的独立实验，未提供逐被试预测，无法由此换算跨被试召回率。"}]
POLICIES=[
    {"source":"guide.md","text":"# 客户端手册\n客户端进行离线模式的首次同步时默认超时为 30 秒。手册说明仅适用于 1.0 版。"},
    {"source":"release.md","text":"# 客户端更新记录\n从 2.0 版开始，离线模式首次同步默认超时改为 60 秒，仅针对新建配置。"},
    {"source":"migration.md","text":"# 客户端升级说明\n从 1.0 升级到 2.0 时，已存在的配置继续使用原有超时值，不会自动覆盖。升级前用户可以自行修改超时值。"}]
CASES=[
    ("F","demo","哪个日志文件汇总所有组件日志？",["full.log"]),
    ("M","demo","普通会话的 cron_id 是什么，使用什么方法获取？",["空串","project.get_sessions"]),
    ("T1","demo","比较日志和 MCP 两份文档的生效条件。修改日志配置是否需要重启服务？列出重新加载所有 MCP 服务的命令，区分重载和整机重启，分别给出原文依据。",["日志需要重启服务","/mcp reload","区分重载服务和重启机器，原文未证明后者必要"]),
    ("T2","studies","比较三篇研究的划分方式、指标和结果，判断研究甲与研究乙能否直接排名，核查研究丙是否提供独立验证。逐项注明来源和不可推断的内容。",["甲随机窗口准确率96%","乙按被试召回率82%","指标与划分不同不能直接排名","丙仅复核，没有独立实验"]),
    ("T3","versions","三份文档关于离线首次同步超时的结论是否矛盾？比较旧版、新建配置与升级保留配置，说明能否确定每个升级用户的具体秒数。请逐项引用。",["旧版默认30秒","2.0新建60秒","升级保留原值","不能推出所有升级用户的具体秒数"])]
# Fresh cross-document questions, plus a simple/multi-condition control set.
# Each list of IDs points to reference passages from the public SciTrace demo.
NEW=[
 ("X1","对照两份文档核对定时任务。默认按哪个时区运行？按 cron_id 查询历史调用什么接口？这些会话计入项目的 session_count 吗？",[34,3,5]),
 ("X2","核对任务排查所需的两份文档。列出所有子任务摘要和查看单个子任务详情分别用什么工具？权限相关的日志在哪个文件？",[15,16,26]),
 ("X3","根据两份文档解释定时任务的执行超时与 MCP 请求超时。普通模式和团队模式的默认执行超时分别是多少？MCP 请求超时由哪个字段控制？",[36,42]),
 ("X4","结合两份文档回答本地检索问题。内置记忆默认用哪种检索方法？什么环境变量配置嵌入服务地址？Skills 界面的哪个标签负责构建本地检索索引？",[20,21,12]),
 ("X5","Compare the commands across three documents. How do I switch to Team mode, list configured MCP servers with their status, and follow the aggregate log live? Cite each source.",[45,40,30]),
 ("X6","Use the relevant documents to distinguish credentials and transport. Does anonymous use of SkillNet require a token? What credential is required for ClawHub, and which MCP transport is recommended for remote HTTP servers?",[8,9,39]),
 ("X7","Check two documents before setting up automation. Which weekday number means Sunday in a cron expression? Which expression runs every fifteen minutes? What limits per sweep and per session apply to Dreaming?",[32,33,24]),
 ("X8","Cross-check the documents for a local tool setup. Which MCP transport starts a subprocess? What is the minimum definition file in a skill folder? Which command switches to Code mode?",[38,7,44]),
 ("S1","哪个文件记录权限相关的日志？",[55]),
 ("S2","Which setting chooses the memory engine?",[19]),
 ("S3","怎样查询某个定时任务的全部会话历史？",[50]),
 ("S4","What is the default wake offset for a scheduled task?",[35]),
 ("M1","一个日志文件最大多少字节？最多保留多少个归档文件？",[56,57]),
 ("M2","Which tool lists subtask summaries and which one retrieves full details?",[15,16])]
# Disjoint prompts for the second run. X1-X6 were exposed during development.
NEW.extend([
 ("Y1","团队管理员要确认计划和会话的边界。对照两份文档，解释创建待办列表对旧列表有什么影响，如何追加子任务，以及会话历史保存在什么文件。",[13,14,4]),
 ("Y2","上线前交叉核验三份文档。通用 MCP 服务的配置项路径是什么？如何切换到 Agent 模式？记忆引擎由哪个配置字段选择？",[37,43,19]),
 ("Y3","从两份文档分别找出打开团队模式的斜杠命令、定时任务允许的超时范围，以及团队模式的默认执行超时。给出依据。",[45,36]),
 ("Y4","根据两份文档为运维同事列出日志轮转阈值、归档保留数量，以及定时任务默认唤醒偏移秒数。保留单位。",[27,35]),
 ("Y5","Using the relevant documents, what tool appends subtasks instead of overwriting a list, what file holds the session conversation history, and which file aggregates all component logs?",[14,4,25]),
 ("Y6","Consult both documents. What are the five cron fields in order, what is the default timezone, and which command reloads all MCP servers?",[31,34,41])])
def write(path,value):
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding="utf8")
    tmp.replace(path)

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--out",required=True,type=Path)
    ap.add_argument("--live",action="store_true",help="Make billable requests to api.deepseek.com")
    ap.add_argument("--split",choices=["dev","new","all"],default="dev")
    ap.add_argument("--cases",nargs="+",choices=[r[0] for r in CASES+NEW])
    ap.add_argument("--max-total",type=int,default=250000,help="Stop dispatching after this many observed tokens")
    args=ap.parse_args()
    dest=args.out.resolve()
    dest.mkdir(parents=True,exist_ok=False)
    os.environ.update(LANGSMITH_TRACING="false",LANGCHAIN_TRACING_V2="false",
        SCITRACE_TEAM_MAX_CALLS="32",SCITRACE_TEAM_MAX_TOKENS="175000",SCITRACE_TEAM_TIMEOUT_SECONDS="540",SCITRACE_TEAM_STAGE_SECONDS="150")
    key=""
    if args.live:
        key=os.environ.get("DEEPSEEK_API_KEY") or getpass.getpass("DeepSeek API key (hidden): ").strip()
        if not key: raise SystemExit("No API key")
    settings=ModelSettings(api_key=key,timeout=120)
    service=Service(Store(dest/"db"),model=CompatibleModel(settings))
    ids={"demo":service.demo()["snapshot_id"],"studies":service.store.ingest(REPORTS)["snapshot_id"],
         "versions":service.store.ingest(POLICIES)["snapshot_id"]}
    config=RetrievalConfig(method="bm25",top_k=5)
    plan=[]
    gold=service.demo_cases()
    if args.split in {"dev","all"}:
        plan.extend(dict(split="dev",id=k,snapshot=ids[s],question=q,required=need,route=route(q)) for k,s,q,need in CASES)
    if args.split in {"new","all"}:
        plan.extend(dict(split="new",id=k,snapshot=ids["demo"],question=q,references=refs,
                        required=[gold[i-1]["references"] for i in refs],route=route(q)) for k,q,refs in NEW)
    if args.cases:plan=[r for r in plan if r['id'] in args.cases]
    if not plan:raise SystemExit("Requested cases are not in this split")
    for case in plan:
        k=case["id"]
        case["cohort"]=("new_cross_source" if k.startswith("Y") or k in ("X7","X8")
                        else "regression" if k.startswith("X") else "cost_controls" if case["split"]=="new" else "dev")
    write(dest/"protocol.json",dict(cases=plan,settings=settings.public(),config=config.to_dict(),
        sources={"studies":REPORTS,"versions":POLICIES,"demo":"SciTrace demo snapshot"},
        rubric="First submission per system. Require successful release, correct and fully supported facts, report coverage and missing evidence separately. Do not infer superiority from wording or role counts.",
        live=args.live,source={f.name:hashlib.sha256(f.read_bytes()).hexdigest() for f in (Path(__file__).resolve().parents[1]/'src/scitrace_langchain').glob('*.py')}))
    if not args.live:return
    from scitrace_langchain.panel import run as panel_run
    consumed=0
    for index,c in enumerate(plan):
        if c['split']=="dev":
            modes=["auto"]
        elif c["id"].startswith(("X","Y")):
            modes=["agent","auto"]
        else:
            modes=["auto","panel"]
        if index%2:modes.reverse()
        for mode in modes:
            if consumed>=args.max_total:raise SystemExit("Observed run budget reached")
            print(c["id"],mode,c["route"]["mode"],"running",flush=True)
            start=time.perf_counter()
            if mode=="panel":
                decision={**c["route"],"mode":"team","requested_mode":"panel_control","strategy":"parallel_readers","reason":"固定多 Agent 对照"}
                r=panel_run(service,c["snapshot"],c["question"],config,decision,None,None,None)
            else:
                r=service.ask(c["snapshot"],c["question"],config,mode=mode)
            consumed+=r["usage"].get("total_tokens") or r["usage"].get("observed_total_tokens") or 0
            r["wall_seconds"]=round(time.perf_counter()-start,3)
            try:
                r["replay_verified"]=service.replay(r["id"])["matches_saved_gate"]
            except ValueError as exc:
                r["replay_verified"]=False
                r["replay_error"]=str(exc)
            if key in json.dumps(r,ensure_ascii=False):
                raise SystemExit("Unexpected credential in receipt")
            write(dest/(c["id"]+"-"+mode+".json"),r)
            print(c["id"],mode,r["status"],r["usage"].get("total_tokens"),r.get("error"),flush=True)
            if r["status"]=="provider_error" or r["usage"].get("total_tokens") is None:
                raise SystemExit("Provider failure or incomplete receipt. No further requests.")
if __name__=="__main__":main()

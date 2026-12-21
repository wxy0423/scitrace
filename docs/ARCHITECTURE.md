# SciTrace LangChain 系统架构 · 0.1.0

![系统框架](architecture.svg)

网页仍使用 FastAPI 与静态 JavaScript，业务层复用项目、文档、检索、文献、全文导入、审校和证据矩阵模块。单模型路径通过 LangChain 调用 ChatDeepSeek/ChatOpenAI。协作路径由 team_bridge.py 在同一独立虚拟环境中启动 team_worker.py。

## 调度与角色

1. Leader 用 create_agent + ToolStrategy 提交结构化计划。
2. planning.py 校验角色白名单、任务槽、必需依赖、环与预算。
3. graph_runtime.py 的 StateGraph 计算就绪批次，通过 Send 启动各专员分支。
4. graph_models.py 为各角色提供当前任务的只读工具和受限上下文。
5. 当前就绪批次全部返回后，commit 串行验证合同与出处，持久化任务完成状态，解锁下一批。
6. Writer 整理，Auditor 独立检查；允许限定补证、一次讨论和一次修订复审。
7. Leader 作最终决定，主服务再次重算来源、引用与内容检查，通过后发布。

这是 LangGraph 的批次同步调度。每个就绪任务内部可有模型/工具循环；没有照搬原 SDK 的持续事件总线和成员生命周期。简单问答可跳过 Analyst，其余业务使用预设槽位组合；不开放任意新建角色或任意代码执行。

## 持久化与资源

- 业务数据库 scitrace.sqlite3：项目、版本、原稿、成果、原始导入文件、审计。
- langgraph_runs/<run-id>/events.jsonl：阶段、工具名称和模型用量事件。
- tasks.sqlite3：每个任务执行者、依赖、起止时间及完成状态。
- checkpoints.sqlite3：AsyncSqliteSaver 保存 StateGraph 状态。

图检查点供本地诊断，本版没有公开续跑或人工图恢复接口。网页回放重新运行确定性门禁，不调用模型。网页备份不含 langgraph_runs。

调用回调在模型请求前检查次数/角色配额，回执后记录实际用量；并发在途请求可能越过已观察 Token 门限。供应商自动重试关闭，缺失用量、截断、预算或合同错误会停止。取消终止独立 worker。

## 业务组件与边界

| 层 | 模块 |
|---|---|
| HTTP / 后台任务 | api.py、jobs.py、service.py |
| 文档 / 项目 | documents.py、store.py、projects.py、fulltext.py |
| 检索 / 评测 | retrieval.py、evaluation.py |
| 模型 / 图 | model.py、graph_models.py、graph_runtime.py、team_bridge.py、team_worker.py |
| 业务流程 | document_flow.py、investigation.py、article_flow.py、matrix_flow.py、paper_discovery.py |
| 约束 / 核对 | planning.py、feedback.py、gate.py、citations.py、qa_context.py |
| 学术数据 | papers.py、open_access.py（含 PMC 云获取逻辑）、venue_quality.py、journal_sources.py |

引用和数字约束继承自产品业务规则。原比赛的 Scientific SEG/Rail 插件、实验运行器和论文提交流水线没有整体移植到 LangChain。新项目无 openJiuwen SDK 运行依赖。

## 验证

见 [VALIDATION.md](VALIDATION.md)。脚本模型和 HTTP 测试响应能够验证真实框架的调度及协议；真实供应商质量、复杂任务稳定性及多 Agent 对单模型的收益需另行评测。

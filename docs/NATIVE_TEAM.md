# LangChain / LangGraph 协作实现

此文件名沿用旧文档入口；当前实现已由 LangChain 和 LangGraph 替换原 SDK Team。

核心入口是 team_bridge.py → team_worker.py → graph_runtime.ResearchGraph。每个角色实际运行 create_agent，使用 ToolStrategy 提交当前业务合同结果。角色可使用受限只读工具：Evidence 的候选原文读取、Analyst 的检索诊断、Writer/Auditor 的当前门禁读取。程序控制任务创建、权限和发表。

五个模板角色的内部标识兼容业务合同：research_leader、literature_ideation_agent、experiment_agent、writer_agent、auditor_agent。网页按 Leader / Evidence / Retrieval Analyst / Writer / Auditor 展示。历史标识不意味着运行原科研实验。

固定模板执行五角色；按需问答仅可省略可选 Analyst。调研、实施、审校、矩阵和协作文献搜集各有任务槽。就绪分支并行、批次后校验，再启动依赖任务。实际请求重叠记录在 team.parallel，不能仅以任务名称推断并行。

离线验收：在项目根运行 `.venv/Scripts/python.exe scripts/smoke_graph.py --output reports/local/team-check --revision --feedback`。此命令显式使用脚本模型，不访问供应商。真实协作通过 start.ps1 -WithTeam 启动后在网页选择。

详见 [架构](ARCHITECTURE.md)、[计划](ADAPTIVE_WORKFLOW.md)、[补证](DIRECTED_FEEDBACK.md) 和 [验证](VALIDATION.md)。

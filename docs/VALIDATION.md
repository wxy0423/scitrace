# 迁移验证 · 0.1.0

当前验收摘要以 reports/migration_acceptance.json 为准。旧 SciTrace Docs 的真实模型验收不能直接当作新框架已通过。

## 已验证

- 完整应用离线测试：325 项通过，零失败。覆盖业务 API、项目/版本删除恢复、导入、论文与渠道数据、开放获取、引用与数字核对、审校、矩阵、后台任务及回放。
- 实际 LangChain create_agent + ToolStrategy 和 LangGraph StateGraph/Send：五角色任务、可选角色、依赖顺序、并行、一次修订复审、三条补证路径和限定讨论。
- SQLite 任务记录与 AsyncSqliteSaver 图检查点落盘；源文档与片段权限隔离。
- 使用真实 ChatDeepSeek 客户端但替换网络传输的 HTTP 协议测试：结构化工具、输出限制、thinking 扩展和用量回调。
- 显式脚本模型六类业务流程的端到端验收，以及主服务再次校验。

测试中的模型和外部目录响应是显式测试数据，不隐瞒为真实供应商调用。模拟 Token 不构成费用统计。没有因本次迁移测试产生付费模型调用。

## 尚未验证

新服务真实模型回答质量和稳定性、多 Agent 对单模型的定量收益、跨电脑全新安装、多用户公网部署、旧 SDK 历史自动迁移、图中断续跑和整套比赛科研实验/论文提交流程。

服务启动、本机页面和依赖检查的实测结果在最终验收报告中逐项记录。引用校验不是科研结论正确性证明。

## 复现

在项目根：

```powershell
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
& '.\.venv\Scripts\python.exe' -m pytest tests -q
& '.\.venv\Scripts\python.exe' scripts/smoke_graph.py --output reports/local/qa-new --revision --feedback
```

保留每次新输出目录；不要将失败记录覆盖为成功。

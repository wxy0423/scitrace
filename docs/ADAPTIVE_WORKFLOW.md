# Leader 按需规划与自动检索

五角色作为白名单模板，Leader 提交启用角色、任务目标、依赖和预算。程序通过 planning.check_plan 检查任务槽、角色权限、必需边、循环、请求次数和 Token 门限后执行。

问答 adaptive 模式可省略 Analyst，Evidence、Writer、Auditor 以及 Leader 必须保留；其他业务保留对应专业槽位。Leader 不能申请任意新工具、任意成员或越过启动预算。固定 template 模式保留五角色。

LangGraph 用 Send 并行当前就绪批次，批次后验证结果，再解锁下一批。动态补证/讨论任务也在允许的槽位和预算内追加。plan_gate 在主服务核对计划和持久化执行记录。

检索的 auto 模式是确定性启发式路由，按问题与语料信号选择 BM25 或混合配置，并保存原因和融合权重。不调用 LLM，不读取评测标准答案；融合权重不等于每个关键词的权重，也没有更优质量保证。

离线验证：

```powershell
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
& '.\.venv\Scripts\python.exe' scripts/smoke_graph.py --lean --output reports/local/lean-check
& '.\.venv\Scripts\python.exe' -m pytest tests/test_adaptive.py tests/test_langgraph_runtime.py -q
```

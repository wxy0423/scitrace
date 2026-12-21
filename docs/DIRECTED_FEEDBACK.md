# 按需提问、补证与讨论

Analyst 可询问实验条件或协议；Writer 可询问具体缺失支持；Auditor 可把支持关系问题交给 Writer，并请求 Evidence 补证。它们提交结构化请求，程序在当前不可变快照中执行限定本地查询，交给 Evidence 答复。

bounded-feedback-v2 限制：全局最多四个补证请求；每阶段一次，每次一个查询；Writer 与 Auditor 补证各一次；回复最多选择三个已接纳片段；最多一轮有两个证据立场的讨论。不会通过这个通道搜索外网、读取其他项目或形成无限聊天。

补证使用当前请求提供的候选白名单。不存在、来源不符、引用或数字无法核对的回复不能自动成为证据；必要时保留缺口或隔离失败回复。讨论保存双方立场、证据、答复和未解决项，共识不替代事实核对。只有来源通过的内容进入后续写作，主服务再次重算。

```powershell
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
& '.\.venv\Scripts\python.exe' scripts/smoke_graph.py --revision --feedback --output reports/local/feedback-check
& '.\.venv\Scripts\python.exe' -m pytest tests/test_feedback.py tests/test_langgraph_runtime.py -q
```

离线模型用于验证路由与隔离，不代表真实检索质量。论文搜集的外部查询另由 paper_discovery.py 管理。

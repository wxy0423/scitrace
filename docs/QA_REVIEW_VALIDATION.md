# 问答与纠错验证

本独立版本的验收范围见 [VALIDATION.md](VALIDATION.md)，正式摘要见 ../reports/migration_acceptance.json。原应用的真实模型结果不自动继承。

离线问答使用公开技术示例，审校使用明显标记的软件测试原稿与独立参考资料。实际运行 LangChain/LangGraph、主服务、来源与数字检查和回放，模型响应为显式测试数据。

```powershell
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
& '.\.venv\Scripts\python.exe' scripts/smoke_graph.py --task-type qa --revision --output reports/local/qa-check
& '.\.venv\Scripts\python.exe' scripts/smoke_graph.py --task-type article_review --output reports/local/review-check
```

真实验收：start.ps1 -WithTeam -Port 8770，使用你有权发送给模型的资料，在网页新建运行。查看是否正式发布、引用范围、角色请求、实际用量及失败原因。

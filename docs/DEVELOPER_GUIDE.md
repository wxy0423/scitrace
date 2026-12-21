# 开发说明 · 独立 LangChain 版

从本项目根目录运行 start.ps1 -Setup。仅使用本地 .venv，不依赖上级仓库或原 SDK。src/scitrace_langchain 是 Python 包；前端静态文件在包内 static；本机 Swagger 接口说明为 /docs。

```powershell
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
& '.\.venv\Scripts\python.exe' -m pytest tests -q
& '.\.venv\Scripts\python.exe' scripts/build_user_manual.py
& '.\.venv\Scripts\python.exe' scripts/build_architecture.py
& '.\.venv\Scripts\python.exe' scripts/demo_regression.py --output reports/local/retrieval-check
& '.\.venv\Scripts\python.exe' scripts/smoke_graph.py --task-type research --output reports/local/research-check
```

Node.js 可选，用于 scripts/check_*_ui.cjs 的前端处理器检查和 node --check 静态语法检查；网页运行本身不需要 Node。没有打包 node_modules。

核心运行边界见 ARCHITECTURE.md。testing_models.py、scripted_discovery.py 是显式测试模型/数据，不作为线上失败回退，HTTP 不提供 scripted 参数。

新增任务时同步业务 flow 合同、planning 白名单、图权限、主服务复核、回放与前端说明；不要仅修改角色提示词。来源外链和导入文件属于不可信数据，不能扩大工具权限。

依赖锁基于 Windows / Python 3.11 的实际环境。跨系统和其他 Python 版本需重新验证；不要声称全部平台已通过。没有公开图续跑接口。

业务备份可在网页操作，或使用 CLI：

```powershell
& '.\.venv\Scripts\python.exe' -m scitrace_langchain --data-dir .scitrace-langchain status
& '.\.venv\Scripts\python.exe' -m scitrace_langchain --data-dir .scitrace-langchain backup --output backup/scitrace.sqlite3
```

源码打包见 scripts/export_release.py；不将私有资料、机构评级导出、密钥、虚拟环境和本地运行日志纳入发布。

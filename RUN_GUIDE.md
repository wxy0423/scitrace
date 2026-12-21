# 运行与迁移说明 · 0.1.0

所有命令都在本文件所在的 `scitrace-langchain` 目录运行。独立包解压后可以直接使用，不依赖上级 JiuwenSwarm 仓库。

## 1. 安装与无模型试用

```powershell
python --version
.\start.ps1 -Setup -Port 8770
```

需要 Python 3.11+。`-Setup` 创建本项目 `.venv`，按 `requirements-lock.txt` 安装依赖并安装应用。首次安装需网络。之后运行：

```powershell
.\start.ps1 -Port 8770
```

打开 http://127.0.0.1:8770。点击“试用示例文档”，先执行“修改日志配置后是否需要重启服务”。“查找原文”不调用模型。保持终端运行；Ctrl+C 停止。

## 2. 单模型与协作解答

```powershell
$env:API_BASE = "https://api.deepseek.com"
$env:MODEL_NAME = "deepseek-v4-flash" # 以账户可用型号为准
.\start.ps1 -WithTeam -Port 8770
```

脚本在 API_KEY 为空时提示隐藏输入。`-WithModel` 也可准备单模型问答；两种方式使用同一套独立环境。脚本不会自动载入 `.env`，`.env.example` 只是配置说明。修改环境变量或 Python 代码后重启服务。

DeepSeek 官方地址使用 `ChatDeepSeek`，其他兼容 Chat Completions 的地址使用 `ChatOpenAI`。服务需支持工具调用和用量报告；协议不兼容、截断、合同错误或缺少用量时会停止，不会假装成功。LangSmith 外部追踪默认关闭。

选中“协作解答”后才运行 Team。论文搜集的“协作搜集”也会调用模型。文档或原稿会按任务范围发送给你配置的模型服务，请自行选择可发送的资料。服务端不自动重试供应商错误、截断或网络失败；交接结果未通过合同时最多做一次可见的修复调用（计入预算与用量），仍不合格即停止且不发布答案。用户再次点击会新建一次运行并产生新的费用。

## 3. 用量限制

启动前可以设置：

```powershell
$env:SCITRACE_TEAM_MAX_CALLS = "64"
$env:SCITRACE_TEAM_MAX_TOKENS = "240000"
$env:SCITRACE_TEAM_TIMEOUT_SECONDS = "600"
$env:SCITRACE_TEAM_STAGE_SECONDS = "120"
.\start.ps1 -WithTeam -Port 8770
```

这些是整个运行的请求次数、已观察 Token、总秒数和单阶段秒数门限。Leader 只能提出不超过门限的预算。并发在途请求可能让最终观察用量超过门限；它不是精确的计费金额上限。缺少供应商用量会显示未报告，不记为零。

## 4. 数据、备份与跨设备

默认数据库及资料位于 `.scitrace-langchain`。可以显式指定新目录：

```powershell
.\start.ps1 -DataDir ".\my-workspace" -Port 8770
```

网页可下载业务数据备份。备份包括文档、问答、原始导入文件、渠道库和审计记录；不包含虚拟环境、密钥以及独立 LangGraph 运行目录。若需要全部图检查点，停止服务后连同整个数据目录一起复制。

新设备复制源码包与所需数据目录，重新运行 `-Setup`，再用 `-DataDir` 指向复制的数据。不要复制旧虚拟环境。新版本不会自动读取原 SciTrace Docs 数据，也未承诺兼容旧 Team 记录；建议使用原服务导出文档，再在新项目导入。

## 5. 离线验证

```powershell
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
& '.\.venv\Scripts\python.exe' -m pytest tests -q
& '.\.venv\Scripts\python.exe' scripts/smoke_graph.py --output reports/local/my-qa-test --revision --feedback
& '.\.venv\Scripts\python.exe' scripts/demo_regression.py --output reports/local/my-retrieval-test
```

`smoke_graph.py` 要求使用新输出目录；使用显式无网络测试模型，不是对真实模型质量的验收。其他 task-type 可选 research、implementation、article_review、evidence_matrix、literature_discovery。

## 6. 常见问题

| 现象 | 处理 |
|---|---|
| 端口占用 | 改成 `-Port 8771`，打开新地址 |
| 模型未配置 | 在启动服务的同一终端填写 API_BASE、MODEL_NAME，用 `-WithTeam` 输入 Key |
| 401 / 404 / 不支持工具 | 核对账户、URL 和型号；不要通过增大预算解决协议错误 |
| 引文或数字检查失败 | 查看原文与失败记录，补充全文或缩小问题；不会强制发布 |
| 论文只有题名和摘要 | 先尝试开放全文按钮；没有合法可用 PDF 时手动上传有权使用的文件 |
| PDF 是扫描件 | 当前没有 OCR；请提供可提取文字的 PDF 或 TXT/MD |
| 重启后页面仍旧 | 浏览器 Ctrl+F5；确认打开的是 8770 新服务 |
| 中文路径下模块找不到 | 使用 start.ps1；其显式设置 src 路径 |

## 7. 源码包

```powershell
& '.\.venv\Scripts\python.exe' scripts/export_release.py --output dist/scitrace-langchain-0.1.0.zip
```

源码包包含应用、依赖锁、说明、示例和测试，不包含你的私有数据、运行记录、虚拟环境或密钥。这个源码包用于开源与复现，不自动生成比赛要求的论文 PDF、Reviewer Token 和 PR 贡献材料。

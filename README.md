# SciTrace · 多智能体科研工作台

本地运行的科研资料助手：管理研究项目和文档，搜集论文与开放全文，生成可核对的回答、证据矩阵和文章审校报告。

**FastAPI · LangChain · LangGraph · SQLite · Python 3.11+**

先试一组可核对的问题。载入示例后，查询“哪个文件记录权限相关的日志？”，再对照两份资料询问“如何列出子任务摘要、查看单项详情、定位权限日志？”。在分流预览中可以看到为什么需要切换到并行查证。查看本地来源与预览不需要模型密钥。

## 按任务复杂度选择 Agent

配置密钥后，网页、命令行和问答 API 默认启用自动分流。默认服务为 DeepSeek，模型为 `deepseek-v4-flash`。单点事实走一次检索生成，多条件问题由单 Agent 决定是否补检。短篇跨文档问答使用并行阅读与独立审稿。综述和实施方案复用 LangGraph 协作流程。模型调用可能计费。无密钥时可选择本地原文检索。

[分流规则、工具边界和复现步骤](docs/动态路由与验收.md)

## 快速开始

使用 Python 3.11 或更高版本，在仓库目录创建独立环境并安装依赖。

```bash
python -m venv .venv
# Linux / macOS
source .venv/bin/activate
python -m pip install -e ".[test]"
scitrace-langchain serve --port 8770
```

Windows PowerShell 也可以直接使用随附的启动脚本。

在本文件所在目录运行：

```powershell
.\start.ps1 -Setup -Port 8770
```

打开 <http://127.0.0.1:8770>，点击“试用示例文档”，即可使用“查找原文”。后续启动用 `.\start.ps1 -Port 8770`。

配置模型并启用协作解答：

```powershell
$env:API_BASE = "https://api.deepseek.com"
$env:MODEL_NAME = "deepseek-v4-flash" # 替换为账户实际可调用的模型
.\start.ps1 -WithTeam -Port 8770
```

使用官方服务且未设置 `API_KEY` 或 `DEEPSEEK_API_KEY` 时，带 `-WithTeam` 启动会提示隐藏输入。密钥只用于当前进程，不写入项目。新电脑可在最后一行加入 `-Setup`。脚本不自动读取 `.env` 文件；环境变量需在启动终端设置。

## 功能

| 功能 | 工作方式 |
|---|---|
| 项目与文档 | 项目筛选；MD/TXT、PDF/DOCX 提取；不可变文档版本；删除/恢复；备份 |
| 文档问答 | 查找原文、单模型回答、五角色协作；逐条引用和数字检查 |
| 研究调研 / 实施分析 | 拆解问题，并行分析资料，整合条件、分歧和未解决项 |
| 论文搜集 | Crossref 元数据检索；可选择模型驱动查询规划、实际检索和筛选理由审计 |
| 开放全文 | OpenAlex 登记的开放 PDF、PMC 官方开放云；验证后导入当前项目 |
| 证据矩阵 | 按用户字段抽取每篇资料的信息；保留未报告项与来源位置 |
| 文章审校 | 检查原稿及独立参考资料；提出有锚点的修改，用户选择后创建新稿 |
| 渠道资料库 | 公开 CCF 快照、SCIE/JCR 授权导出导入、ISSN/名称与年份匹配 |
| 检索评测 | BM25、语料内 LSA、RRF 和确定性自动路由；逐题记录和比较 |

论文元数据、摘要和全文是不同的阅读范围。系统不会把仅有题名的论文当成已经读过全文。SCIE/JCR 商业数据需用户自行导入，源码不包含机构导出数据。

## 长篇调研的协作架构

```mermaid
flowchart TD
  UI[网页 / FastAPI] --> S[业务服务：项目、文档与检索]
  S --> B[独立 LangGraph worker]
  B --> P[Leader 提交任务计划]
  P --> C[程序检查角色、依赖和预算]
  C --> G[StateGraph 调度就绪任务]
  G --> E[Evidence：原文与补证]
  G --> A[Analyst：拆解与条件分析]
  E --> W[Writer：整理回答或报告]
  A --> W
  W --> U[Auditor：独立审查]
  U --> F[Leader 发布决定]
  U -->|限定一次修订| W
  F --> V[主服务重新校验来源与内容]
  V --> R[保存结果、回放与导出]
```

每个角色使用 `create_agent` 和 `ToolStrategy` 提交结构化结果。`StateGraph` 通过 `Send` 执行当前就绪批次中的并行任务，批次完成后校验并解锁下游。任务合同、只读工具、补证范围、讨论轮数和发布检查由程序约束。自适应问答计划可以省略 Analyst，保留独立 Auditor。

SQLite 保存图检查点、任务状态和事件。0.1.0 提供结果回放核对，尚未开放中断任务续跑或人工介入图恢复接口。

## 验证与边界

激活安装过测试依赖的 Python 环境后执行 `python -m pytest -q`。测试采用本地样例和模拟服务。已有的内部任务对照范围有限，不能据此推断对任意研究主题的回答准确率。请核对原文后使用生成的结论。


迁移验收以 [验证说明](docs/VALIDATION.md) 和 `reports/migration_acceptance.json` 为准。离线测试使用显式脚本模型或 HTTP 测试响应，实际执行 LangChain Agent、LangGraph、工具和业务校验，不产生付费模型请求。它验证调用链，不能证明真实模型质量，也不能证明多 Agent 优于单模型。

这是当前文档科研辅助产品的框架迁移。原比赛项目的科研实验执行器、整套 Scientific SEG/Rail 插件、论文生成及比赛提交 ZIP 流水线没有作为独立功能整体迁入。本项目不替代原比赛交付包。

## 文档与开发

- [运行说明](RUN_GUIDE.md)：安装、模型、迁移和故障处理。
- [详细用户说明书](docs/USER_MANUAL.md) / [离线 HTML](docs/USER_MANUAL.html)。网页 `/help` 也可阅读。
- [系统架构](docs/ARCHITECTURE.md) / [框架图](docs/architecture.svg)。
- [开发说明](docs/DEVELOPER_GUIDE.md) / [验证说明](docs/VALIDATION.md)。
- [许可证与来源](NOTICE.md)。

默认数据目录为 `.scitrace-langchain`，默认仅监听本机。此版本面向单用户本地使用，尚未提供公网多租户权限体系。


## Data and license

Apache-2.0 · [License](LICENSE) · [Attribution and sample sources](NOTICE.md)

本仓库不含个人知识库、第三方商业数据库导出或模型密钥。选择外部模型时，问题、检索片段和任务上下文可能发送至所配置的服务。请仅处理有权提交的材料。

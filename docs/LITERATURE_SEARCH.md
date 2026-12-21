> 适用：SciTrace LangChain 0.1.0。本文保留产品业务规则；框架运行、预算与当前验收以 [架构](ARCHITECTURE.md)、[运行说明](../RUN_GUIDE.md) 和 [验证](VALIDATION.md) 为准。

# 组合主题与文献质量筛选

搜集使用真实 Crossref 元数据，新增组合主题检查、最低被引量、渠道目录匹配和 Google Scholar 外部搜索入口。基础模式不调用模型；协作模式提供五角色 Agent 联想检索，详见 [角色、流程和操作说明](LITERATURE_DISCOVERY_TEAM.md)。Agent 模式会产生模型费用，相关方向单列，原始筛选条件保留。

## 跌倒检测＋深度学习

1. 进入“论文搜集”，填写 `跌倒检测 深度学习`，保持“同时满足所有主题（AND）”。无需先建研究项目，也不需要写脚本。
2. 点击“预览条件 / 生成 Google Scholar 链接”，检查两个主题与实际英文检索词。
3. 展开“发表来源与筛选条件”。可设置发表类型、最低被引量和摘要要求。最低被引量 10 只是操作示例，不是质量认证阈值；近两年论文可保留 0，避免排除新成果。
4. 按需选择“本地目录 CCF A / B”等等级。先查看目录覆盖；SCIE/JCR/CAS 数据未提供时，会在网络检索前提示导入。
5. 点击“检索论文”，逐篇核对主题命中位置、DOI、发表渠道、被引量和目录版本。
6. 勾选论文，加入“我的文档”，可新建参考库或追加到已有版本。此操作保存元数据、可得摘要和筛选依据。可另点击逐篇 [开放全文按钮](OPEN_ACCESS_FULLTEXT.md)，自动获取可用开放 PDF 并导入当前项目；付费/拒绝下载/只有网页时保留原状态，可手动导入。

标题/摘要命中 CNN、LSTM 等术语只是候选相关性信号，不足以证明方法确实采用、实验可信或结论可迁移。进一步用 Team 调研、证据矩阵或全文阅读核对。

## 组合主题的实际行为

| 输入/选项 | 实际行为 |
| --- | --- |
| `跌倒检测 深度学习` | 识别两个已知概念，默认同时匹配 |
| `fall detection, deep learning` | 逗号分组，保留英文短语 |
| `跌倒检测, CNN` | 要求 CNN/卷积神经网络，不自动放宽成仅使用 LSTM |
| `跌倒检测, 深度学习, 隐私保护` | 前两个用小型双语词典扩展；未知词保留原文，可能漏掉英文记录，可自行替换成英文分组 |
| 任一主题（OR） | 显式放宽本地匹配；查询仍是有界候选搜索，不保证各分支查全 |

每次最多五个主题。词典不是通用翻译器或模型自主规划器。Crossref 模糊书目相关性不足以保证 AND，因此系统对标题和可得摘要再次检查。缺少摘要、标题没有方法词时可能漏检，不据此判定论文与研究无关。

基础模式最多三个查询变体；Agent 模式最多三个主查询和两个相邻方向查询。每次最多 80 条，分别最多处理 240 / 400 个原始记录。服务端先限制期刊/会议类型，可显式包含预印本，防止书籍占满有限候选窗口。DOI 去重后按跨查询排名合并，再按主题、类型、渠道、年份、被引量、摘要和等级筛选。引用次数/年份排序只针对本次候选，不是数据库全局榜单。结果保留每次请求参数、响应 SHA-256、筛除理由与目录哈希。

## 被引量、CCF、SCI 和分区分别表示什么

| 依据 | 当前能力 | 边界 |
| --- | --- | --- |
| Crossref 被引量 | 最低次数、候选集排序、缺失标记和核对时间 | 不是 Google Scholar 或 Web of Science 的计数，不混用；不是质量认证 |
| CCF A/B/C | 名称、显式别名或 ISSN 匹配，可选 A、A/B、A/B/C | 内置第七版 PDF 的 681 条期刊/会议评价，去重为 677 个渠道；参见 VENUE_DATABASE.md |
| SCI/SCIE | 导入 SCIE 收录目录后筛选 | 收录状态没有 A/B 类；不能用有影响因子或 JCR Q1 推断 SCIE 收录 |
| JCR Q1–Q4 | 导入后可选 Q1 或 Q1/Q2 | 必须有指标年份和学科；不是中科院分区 |
| 中科院分区 CAS | 导入后可选 1 区或 1/2 区 | 与 JCR 分开，学科中请注明大类或小类 |

内置 CCF 记录来自第七版公开 PDF，核对日 2026-10-19；保留目录页码与文件哈希。只使用所选目录版本，不推断每篇论文发表当年的等级。完整最新版以 [CCF 官方目录发布页](https://www.ccf.org.cn/Academic_Evaluation/By_category/)为准。CCF 明确提醒，渠道影响力不能直接等同于单篇论文的影响力。

JCR 为各学科分别给分区，同一期刊可有多个分区，见 [Clarivate 官方说明](https://clarivate.com/academia-government/blog/a-primer-on-ties-in-the-jcr/)。系统不会只挑最好看的分区：未指定类别时，所有匹配类别都需满足所选条件；指定类别时按完整名称匹配。未指定目录年份时，对每个体系/类别使用最新匹配年；指定年份时只使用该年。同年同类出现冲突等级会显示冲突，排除出等级筛选。

预印本不继承声称投稿期刊的等级。会议需完整名称或明确别名匹配，Workshop、Findings、Companion 等不自动继承主会等级。命中渠道仍不证明论文符合 CCF 对 Full/Regular paper 的要求。

**没有匹配不等于未收录，更不等于低质量。** 原因可能是本地目录未覆盖、名称不同、年份不符或书目信息不足。当前没有自动查询完整 SCI/JCR 数据库，没有付费数据库凭据或数据时不猜测等级。

## 导入有权使用的等级目录

“期刊与会议库 → 导入 SCI / JCR / CCF 等目录”提供 JSON 格式与 CSV 表头。示例含占位字段，不能当作真实排名。替换为有权使用、已核对的实际数据，再上传。每份最多 50000 条、10 MB，可分批导入；使用索引数据库，随工作区备份迁移。不要把授权数据库整库内容放入公开源码。

以下只是虚构格式示意，Example Journal 没有实际排名含义：

```json
{
  "title": "实际目录名称和版本",
  "entries": [{
    "scheme": "JCR",
    "venue": "Example Journal",
    "aliases": [],
    "issns": [],
    "publication_type": "journal",
    "rank": "Q1",
    "year": 2025,
    "category": "EXAMPLE CATEGORY",
    "edition": "实际数据版本",
    "source_url": "https://jcr.clarivate.com/",
    "checked_at": "2026-10-19"
  }]
}
```

- scheme：CCF / SCIE / JCR / CAS；rank 分别为 A–C / indexed / Q1–Q4 / 1–4。
- publication_type：journal 或 conference；SCIE/JCR/CAS 只接受 journal。
- JCR/CAS 必填学科，CAS 区分大类/小类。CCF 的 year 是目录/快照年，JCR/CAS 是指标年，不是论文发表年。
- 来源必须为无嵌入凭据的 HTTPS 链接，日期为实际核对日期。保留链接但不访问、不自动认证。
- ISSN 优先；否则按完整名称（忽略大小写、常见标点、空白）或显式别名匹配，不按 IEEE 等出版社前缀或模糊包含关系赋予等级。

用户导入记录始终显示“用户提供，未独立核验”。匹配只是对这些断言的匹配。来源、日期、版本和哈希可在论文详情中展开查看，随文献入库。

本地 API：GET /api/papers/catalogs 查看；POST /api/papers/catalogs 导入上述结构。POST /api/papers/search 新增 match_mode、min_citations、publication_scope、venue_match、require_abstract、quality_filter、quality_year、quality_category。省略新参数保留旧客户端行为；网页默认排除 posted-content 并使用完整渠道名匹配。

## Google Scholar 当前范围

预览在本地生成关键词，外部打开 Google Scholar，携带主题和起止年份。**不抓取、不自动导回谷歌结果，也不应用本地被引量/渠道/分区条件。** 外部查询由用户浏览器发起，预览本身没有模型或外部请求。

[Google Scholar 官方帮助](https://scholar.google.com/intl/en/scholar/help.html)说明不提供批量访问，索引包含学位论文、预印本等多种材料；谷歌收录不等于权威认证。若需要站内自动返回结果，可后续接入 [第三方 SerpApi](https://serpapi.com/google-scholar-api)，需要独立密钥与额度。当前未实现或调用此收费适配器，DeepSeek Key 不能替代它。



## 当前运行与验证

在本项目根目录运行 `start.ps1 -Setup -Port 8770`。协作功能使用 `-WithTeam`。全部功能使用同一独立 `.venv`，不需要原 SDK。当前结果见 [VALIDATION.md](VALIDATION.md)；不将原产品真实验收当作新框架质量证明。

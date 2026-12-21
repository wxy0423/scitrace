> 适用：SciTrace LangChain 0.1.0。本文保留产品业务规则；框架运行、预算与当前验收以 [架构](ARCHITECTURE.md)、[运行说明](../RUN_GUIDE.md) 和 [验证](VALIDATION.md) 为准。

# 期刊与会议评价数据库

数据库已在现有 SciTrace Docs 中实现，页面入口为“期刊与会议库”。数据在本机处理，不调用模型；与论文搜集、历史检索、文档入库和工作区备份联动。

支持原始 MJL/JCR CSV/TSV/XLSX 的字段映射、预览与导入，操作见 [SCI/SCIE、JCR 接入说明](JOURNAL_DATA_CONNECTION.md)。这属于导出文件接入，实际名单由用户提供，不包含全量商业数据库或付费在线 API。

## 当前已经有什么

| 项目 | 当前覆盖 |
| --- | --- |
| CCF 第七版 2026 | 从公开 PDF 提取 681 条评价：期刊 295 条、会议 386 条，涵盖 10 个学科 |
| 去重渠道 | 677 个实体：期刊 291 个、会议 386 个；跨学科重复期刊保留每个学科评价 |
| SCI/SCIE、JCR | 接口、字段、索引、导入与匹配已实现；当前不自带完整名单，页面标为待导入 |
| ISSN/eISSN | 支持存储与索引匹配；CCF 原目录没有提供，因此内置记录不猜测填入 |
| 官方与书目链接 | 保存目录官方来源；期刊/会议官网和 DBLP 等书目地址分别存储。原文没给的官网保持缺失 |
| 论文比对 | 新搜索取得的去重候选，包括被过滤的候选，都会保存元数据版本和渠道比对快照 |

数据来源：[CCF 官方发布页](https://www.ccf.org.cn/Academic_Evaluation/By_category/)；本次机器提取使用[中国科学院大学人工智能学院公开附件](https://ai.ucas.ac.cn/index.php/zh-cn/jxjy/fzpy1/7675-ccf-2026)。PDF 共 72 页，SHA-256 为 `271b630b576bf8a4f802e767f5694caded93680e22b3a19bef7902591c45c1d3`。每条评价保留 PDF 页码、行号、版本、核对日期与来源，样本页面经过可视核对；不等于逐条人工复核了所有名称。

CCF 对会议推荐的适用范围是 Full/Regular paper。系统不会根据渠道名称推断具体论文一定是主会长文；预印本不继承期刊等级，Workshop/Findings/Companion 等不自动继承主会等级。某些目录正式会议名称本身含 Workshop，当前保守规则也会保留为未核实，需人工核对。

## 打开与使用

已有启动终端运行旧版时，按 Ctrl+C 停止后重启，网页 Ctrl+F5：



## 当前运行与验证

在本项目根目录运行 `start.ps1 -Setup -Port 8770`。协作功能使用 `-WithTeam`。全部功能使用同一独立 `.venv`，不需要原 SDK。当前结果见 [VALIDATION.md](VALIDATION.md)；不将原产品真实验收当作新框架质量证明。

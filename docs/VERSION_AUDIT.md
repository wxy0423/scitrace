# 来源与版本说明

当前包 scitrace-langchain 0.1.0，从 SciTrace Docs 0.16.4 产品迁移。新包仅在 apps/scitrace-langchain 开发，原应用源码单独保留。迁移开始时记录的原文件 SHA-256 与最终核对结果见 migration_acceptance.json 的 original_source_verification。

本地详单 reports/local/migration-source.json 不包含用户数据。公开示例文档保持原字节与 demo/manifest.json 哈希一致，作为有出处的检索测试材料。

当前执行链：service → LangGraphBridge → team_worker → ResearchGraph → LangChain create_agent / ToolStrategy。没有原 SDK 的 Runner 调用或内置框架快照。

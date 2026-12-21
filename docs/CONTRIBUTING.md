# 参与开发

先阅读 README、ARCHITECTURE 和 VALIDATION。使用本项目 .venv，所有测试仅操作临时工作目录。新增 Agent 行为时补充能验证业务边界的测试，包含来源错误、预算和未解决项，不通过脚本数据掩盖真实失败。

提交源码前不要包含 .env、API Key、用户全文、机构数据库导出、私人资料库、虚拟环境或 reports/local。商业数据保持本机导入。依赖和公开文档保留 NOTICE 来源。

源码包可用 scripts/export_release.py 生成并验证校验清单。PR 应说明实际行为、验证范围和仍未验证的限制。

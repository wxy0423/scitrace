# 跨文档调研与实施分析 · 0.1.0

在文档问答选择研究调研或实施分析，写明研究目标、比较对象和约束。服务绑定当前资料版本，检索与后续引用不能跨越授权资料范围。

| 角色 | 任务 |
|---|---|
| Leader | 计划目标、角色、依赖和预算，作最终发布决定 |
| Analyst | 拆解子问题、执行条件与检索诊断、方法比较 |
| Evidence | 从程序检索候选中选择原文，处理限定补证 |
| Writer | 综合报告，明确支持、反例、冲突与缺口 |
| Auditor | 对抗检查与独立来源审核 |

LangGraph 按依赖并行当前就绪分支，批次校验后推进。某些分析需要前序拆解，因此不保证所有角色同时请求模型。报告的来源关系不等于推理得到数学证明。

实施分析给出依据现有文档的方案与适用条件，不实际部署、执行代码或开展实验。资料不足时保留未知项，不用外部常识填补。补证与讨论见 [DIRECTED_FEEDBACK.md](DIRECTED_FEEDBACK.md)。

离线验证在项目根运行 `scripts/smoke_graph.py --task-type research --output reports/local/research-new`，解释器用 `.venv/Scripts/python.exe`；实施任务改为 `--task-type implementation`。显式测试模型只证明调用链。

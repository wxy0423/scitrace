"""Build a dependency-free SVG of the implemented LangChain architecture."""
from html import escape
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
def build():
    parts=['<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="1140" viewBox="0 0 1200 1140" role="img" aria-labelledby="title desc">',
    '<title id="title">SciTrace LangChain 系统框架</title><desc id="desc">FastAPI 产品服务连接 LangChain 单模型或 LangGraph 多角色流程，程序检查依赖、权限、预算与来源，结果和检查点本地保存。</desc>',
    '<defs><marker id="arrow" markerWidth="10" markerHeight="10" refX="9" refY="3" orient="auto"><path d="M0,0 L0,6 L9,3 z" fill="#53796f"/></marker></defs>',
    '<style>text{font-family:Segoe UI,Microsoft YaHei,sans-serif;fill:#1c3d36}.title{font-size:29px;font-weight:700}.h{font-size:19px;font-weight:600}.s{font-size:15px}.note{font-size:14px;fill:#4a685e}.card{fill:white;stroke:#bbd0c8;stroke-width:1.5}.edge{stroke:#53796f;stroke-width:2;fill:none;marker-end:url(#arrow)}</style>',
    '<rect width="1200" height="1140" fill="#f1f6f3"/><text x="45" y="54" class="title">SciTrace LangChain · 科研资料辅助系统</text>',
    '<text x="45" y="84" class="note">独立项目 0.1.0 ｜默认 8770 ｜LangChain Agent + LangGraph StateGraph</text>']
    def card(x,y,w,h,title,lines):
        parts.append(f'<rect class="card" x="{x}" y="{y}" width="{w}" height="{h}" rx="12"/>')
        parts.append(f'<text class="h" x="{x+18}" y="{y+30}">{escape(title)}</text>')
        for i,line in enumerate(lines):parts.append(f'<text class="s" x="{x+18}" y="{y+58+i*24}">{escape(line)}</text>')
    def edge(d):parts.append(f'<path class="edge" d="{d}"/>')
    card(45,115,1110,100,'网页 / FastAPI / 后台任务',['项目与版本 · 文档问答 · 调研 · 论文搜集 · 开放全文 · 矩阵 · 审校 · 渠道资料库 · 回放导出'])
    edge('M600 215 V245')
    card(45,245,340,130,'本地业务与检索',['SQLite 项目、资料和审计','BM25 / LSA / RRF / 自动路由','Crossref / OpenAlex / PMC'])
    card(415,245,340,130,'单模型路径',['LangChain ChatDeepSeek / ChatOpenAI','限定检索片段与 JSON 回答','主服务逐条检查来源与数字'])
    card(785,245,370,130,'协作路径：独立 worker',['LangGraph StateGraph + Send','LangChain create_agent / ToolStrategy','同一独立虚拟环境；默认关闭追踪'])
    edge('M970 375 V405 H600 V432')
    card(250,432,700,106,'Leader 计划 → 程序检查 → 就绪任务分发',['五角色模板；只允许预设槽位和工具；检查依赖、环、预算','自适应问答可跳过 Analyst；保留独立 Auditor'])
    edge('M440 538 V566 H300 V585');edge('M760 538 V566 H890 V585')
    card(75,585,450,110,'Evidence · 证据与补查',['选择当前版本原文、回应具体补证','只读候选片段；不任意读文件或上网'])
    card(675,585,450,110,'Analyst · 拆解与条件分析',['检索诊断、方法比较、实验条件和查询计划','与 Evidence 在依赖允许时并行'])
    edge('M300 695 V720 H600 V745');edge('M890 695 V720 H600')
    card(250,745,700,85,'Writer → Auditor → Leader 发布决定',['写作与独立核对；最多一次修订复审；程序逐批次验证结果'])
    edge('M950 782 H1150 V625 H1125')
    parts.append('<text x="970" y="847" class="note">限定补证 / 讨论</text>')
    edge('M600 830 V870')
    card(45,870,1110,110,'主服务再次核对 → 正式结果 / 保留失败与未解决项',['原文哈希 · 引用与数字 · 角色/依赖执行凭据 · 原稿锚点 · 回放与导出','独立任务记录 tasks.sqlite3、事件 events.jsonl、图检查点 checkpoints.sqlite3'])
    parts.append('<text x="45" y="1024" class="note">调度：并行当前就绪批次 → 批次完成后校验 → 解锁下一批。不是原 SDK 的持续事件总线。</text>')
    parts.append('<text x="45" y="1054" class="note">检查点供本地诊断；本版没有公开续跑接口。业务备份不含图运行目录。</text>')
    parts.append('<text x="45" y="1084" class="note">原科研实验执行器、Scientific Rail 插件、论文生成与比赛提交管线保留在原项目。</text></svg>')
    svg='\n'.join(parts)
    for target in ['docs/architecture.svg','src/scitrace_langchain/static/architecture.svg']:(ROOT/target).write_text(svg,encoding='utf-8')
    (ROOT/'docs/architecture.html').write_text('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>SciTrace LangChain 架构</title><body style="margin:0;background:#f1f6f3"><img style="display:block;max-width:1200px;width:100%;margin:auto" src="architecture.svg" alt="SciTrace LangChain 系统框架"></body></html>',encoding='utf-8')
    print('Generated architecture.svg and architecture.html')
if __name__=='__main__':build()

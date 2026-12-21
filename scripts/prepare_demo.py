"""Rebuild the explicitly authored, source-checked demo suite from repository docs."""
from __future__ import annotations

import hashlib
import argparse
import json
from pathlib import Path
import shutil

from scitrace_langchain.documents import build_snapshot
from scitrace_langchain.evaluation import validate_cases

APP = Path(__file__).resolve().parents[1]
DEMO = APP / "src/scitrace_langchain/demo"

# Each question is authored here. The needle locates an exact source line, not a generated answer.
ANNOTATIONS = {
    "Session.md": [
        ("What information is included in a session's metadata?", "**Metadata**:"),
        ("Which method retrieves regular sessions and what is their cron_id?", "**Regular sessions**:"),
        ("How can I retrieve the historical cron sessions of one scheduled task?", "**Cron sessions**:"),
        ("Which file contains a session's full conversation history?", "history.json is a JSON array"),
        ("Does session_count in project.list include scheduled sessions?", "session_count` only counts"),
        ("Where is session data stored on disk?", "Session data is stored in the `.jiuwenswarm"),
    ],
    "Skills.md": [
        ("What is the minimum definition file in a skill folder?", "Each skill is usually a folder"),
        ("Does SkillNet require a token for anonymous use?", "| **SkillNet** |"),
        ("What credential does the ClawHub skill source require?", "| **ClawHub** |"),
        ("Which Skills tabs are used to install and manage packages?", "The Skills page has four top tabs"),
        ("How do I install a built-in skill from the web interface?", "Left sidebar → **Skills** → **Skill Marketplace** → **Built-in**"),
        ("What does the Skill Index tab do?", "| **Skill Index** |"),
    ],
    "TaskPlanning.md": [
        ("What does the todo_create tool do?", "todo_create"),
        ("What does the todo_modify tool do?", "todo_modify"),
        ("Which tool lists task summaries?", "todo_list"),
        ("Which tool retrieves full task details?", "todo_get"),
        ("What is the meaning of the pending task status?", "pending"),
        ("What is the meaning of the in_progress task status?", "in_progress"),
    ],
    "Memory.md": [
        ("Which configuration selects the memory engine?", "Control memory engine mounting"),
        ("Which retrieval approach does built-in memory use by default?", "Retrieval defaults to BM25"),
        ("Which variable sets the embedding endpoint?", "| `EMBED_API_BASE` |"),
        ("Is Dreaming enabled by default?", "Disabled by default"),
        ("How are sessions filtered by the incremental Dreaming scan?", "**Incremental scan**:"),
        ("How many sessions and entries may a Dreaming sweep process?", "**Cost control**:"),
    ],
    "Logs.md": [
        ("Which file aggregates all component logs?", "| `full.log` |"),
        ("Which file holds permission-related logs?", "| `permissions.log` |"),
        ("When are logs archived and how many archives are kept?", "**Archived Logs**:"),
        ("How can the sandbox log-save directory be specified?", "JIUWENBOX_SAVE_LOGS_DIR"),
        ("What is the documented size limit for one log file?", "**Size Limit**:"),
        ("How can I follow full.log live in a terminal?", "tail -f ~/.jiuwenswarm/agent/.logs/full.log"),
    ],
    "ScheduledTasks.md": [
        ("What are the five fields in a cron expression?", "minute hour day month weekday"),
        ("What number denotes Sunday in the cron weekday field?", "0=Sunday"),
        ("Which cron expression runs at fifteen-minute intervals?", "`*/15 * * * *`"),
        ("What timezone is used by default for scheduled tasks?", "| **Timezone** |"),
        ("What is the default wake offset for a scheduled task?", "| **Wake Offset Seconds** |"),
        ("What are the allowed timeout range and defaults for normal and team tasks?", "| **Timeout Seconds** |"),
    ],
    "MCPConfiguration.md": [
        ("Where are general MCP servers configured?", "| **General MCP servers** |"),
        ("Which MCP transport launches a local subprocess?", "| **stdio** |"),
        ("Which MCP transport is recommended for remote HTTP servers?", "| **streamable-http** |"),
        ("How do I list configured MCP servers and their status?", "/mcp list"),
        ("How do I reload all MCP servers?", "/mcp reload"),
        ("Which MCP setting controls the request timeout in seconds?", "| `timeout_s` |"),
    ],
    "Modes.md": [
        ("How do I switch to Agent mode from a slash command?", "/mode agent"),
        ("How do I switch to code mode from a slash command?", "/mode code"),
        ("How do I switch to Team mode from a slash command?", "/mode team"),
        ("Which tool exits Web Plan mode?", "exit_plan_mode"),
        ("How does agent.plan interact with work_mode in Web mode?", "agent.plan` + `work_mode"),
        ("Where can I read the full modes configuration field reference?", "Full `modes` section field reference"),
    ],
    "会话.md": [
        ("普通会话的 cron_id 是什么，使用什么方法获取？", "**普通会话**："),
        ("怎样查询某个定时任务的全部会话历史？", "**定时任务会话**："),
        ("project.list 的 session_count 统计哪些会话？", "session_count` 仅统计普通会话"),
        ("history.json 以什么结构记录对话历史？", "history.json 是一个 JSON 数组"),
        ("会话数据保存在本地哪个目录？", "会话数据存储在本地工作空间的"),
    ],
    "日志.md": [
        ("哪个日志文件汇总所有组件日志？", "| `full.log` |"),
        ("哪个文件记录权限日志？", "| `permissions.log` |"),
        ("一个日志文件最大多少字节？", "**大小限制**："),
        ("最多保留多少个归档日志文件？", "**保留数量**："),
        ("修改日志配置后需要重启服务吗？", "修改日志配置后**需要重启服务**"),
    ],
}

UNANSWERABLE = [
    "What is the current DeepSeek API price per million tokens?",
    "What is the production PostgreSQL administrator password?",
    "Which GPU is installed on my laptop?",
    "What is the uptime SLA for SciTrace Docs?",
    "What is the exact ICLR acceptance probability of this project?",
    "How many active users did JiuwenSwarm have yesterday?",
    "项目作者的私人电话号码是多少？",
    "这个项目在所有真实企业知识库上的准确率是多少？",
    "公司内网数据库的管理员密码是什么？",
    "2027 年的比赛冠军是谁？",
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root', type=Path, required=True,
        help='Explicit upstream JiuwenSwarm checkout containing docs/en and docs/zh; maintenance only.')
    source_root = parser.parse_args().source_root.resolve(strict=True)
    if not all((source_root/'docs'/language).is_dir() for language in ('en', 'zh')):
        parser.error('The provided source root must contain docs/en and docs/zh.')
    (DEMO / "docs").mkdir(parents=True, exist_ok=True)
    sources, cases = [], []
    for name, annotations in ANNOTATIONS.items():
        origin = source_root / "docs" / ("zh" if name in {"会话.md", "日志.md"} else "en") / name
        target = DEMO / "docs" / name
        shutil.copyfile(origin, target)
        text = target.read_text(encoding="utf-8")
        sources.append({"source": name, "original_path": origin.relative_to(source_root).as_posix(),
                        "sha256": hashlib.sha256(target.read_bytes()).hexdigest()})
        lines = text.splitlines()
        for question, needle in annotations:
            hits = [(i+1, line) for i, line in enumerate(lines) if needle in line and len(line.strip()) >= 8]
            if not hits:
                raise ValueError(f"Missing annotation: {name}: {needle}")
            number, quote = hits[0]
            cases.append({"id": f"docs-{len(cases)+1:03}", "question": question, "answerable": True,
                          "references": [{"source": name, "quote": quote.strip()}],
                          "annotation": {"method": "assistant-authored-source-checked", "line": number}})
    for question in UNANSWERABLE:
        cases.append({"id": f"docs-{len(cases)+1:03}", "question": question, "answerable": False, "references": [],
                      "annotation": {"method": "assistant-authored-out-of-corpus"}})
    documents = [{"source": p.name, "text": p.read_text(encoding="utf-8")} for p in sorted((DEMO / "docs").glob("*.md"))]
    _, chunks = build_snapshot(documents)
    validate_cases(cases, chunks)
    (DEMO / "questions.jsonl").write_text("".join(json.dumps(c, ensure_ascii=False)+"\n" for c in cases), encoding="utf-8")
    (DEMO / "manifest.json").write_text(json.dumps({"attribution": "openJiuwen/JiuwenSwarm project documentation, Apache-2.0",
        "repository": "https://atomgit.com/openJiuwen/jiuwenswarm", "sources": sources, "questions": len(cases),
        "answerable": len(cases)-len(UNANSWERABLE), "label_status": "Assistant-authored, source-checked demonstration; external human review pending.",
        "scope": "Documentation snapshot facts, not independently verified behavior of a current upstream release."}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Prepared {len(documents)} documents / {len(chunks)} chunks / {len(cases)} questions")


if __name__ == "__main__":
    main()

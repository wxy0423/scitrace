"""Bounded input for each parallel reader. Ranking never sees answers or evaluation data."""
from collections import Counter
from dataclasses import replace
from math import log
import re

from .retrieval import tokenize


POLICY = "reader-idf-v2"
MAX_CHARS = 5600
MAX_CHUNKS = 5

# Translate query concepts only, retaining verbatim identifiers. These hints
# are never presented as evidence and cannot introduce factual values.
_CONCEPTS = {
    "配置": "configuration", "字段": "field", "参数": "parameter", "默认": "default",
    "时间": "time", "时区": "timezone", "超时": "timeout", "请求": "request",
    "范围": "range", "唤醒": "wake", "偏移": "offset", "执行": "execution",
    "任务": "task", "会话": "session", "历史": "history", "存储": "storage",
    "项目": "project", "文件": "file", "环境": "environment", "路径": "path",
    "接口": "api", "创建": "create", "删除": "delete", "追加": "append",
    "列表": "list", "子任务": "subtask", "权限": "permission", "查询": "query",
    "限制": "limit", "模式": "mode", "切换": "switch", "服务": "server",
    "日志": "log", "命令": "command", "版本": "version", "模型": "model",
    "样本": "sample", "数据集": "dataset", "方法": "method", "实验": "experiment",
    "结论": "conclusion", "训练": "training", "推理": "inference", "局限": "limitations",
    "精度": "precision", "基线": "baseline", "结果": "results", "误差": "error",
    "消融": "ablation", "召回": "recall", "准确率": "accuracy", "延迟": "latency",
}
_CJK = re.compile(r"[\u3400-\u9fff]")


def _expand(query, assigned):
    if not assigned or not _CJK.search(query):
        return []
    sample = "\n".join(c["text"][:300] for c in assigned[:12])
    if len(re.findall("[a-zA-Z]", sample)) <= 3 * len(_CJK.findall(sample)):
        return []
    return sorted({en for zh, en in _CONCEPTS.items() if zh in query} - set(tokenize(query)))


def _rank(rows, query, document):
    """Downweight terms repeated across the document. Keep search order on ties."""
    words = set(tokenize(query))
    df = Counter()
    matches = {}
    for c in document:
        body = words.intersection(tokenize(c["text"]))
        heading = words.intersection(tokenize(c["heading"]))
        df.update(body | heading)
        matches[c["id"]] = body, heading
    weights = {w: log((len(document)+1)/(n+0.5)) for w, n in df.items()}

    def score(c):
        body, heading = matches[c["id"]]
        # A term in the body is stronger than one inherited only from its heading.
        return sum(weights[t] for t in sorted(body)) + 0.6 * sum(weights[t] for t in sorted(heading))

    return sorted(rows, key=score, reverse=True)


def reader_lines(rows, *, legacy=False):
    """Use the same packing rule for generation and for checking saved line IDs."""
    buf = {}
    chars = 0
    seen = set()
    for r in rows:
        for line in r["text"].splitlines():
            line = line.strip()
            if len(line) < 8 or chars + len(line) > MAX_CHARS:
                continue
            if not legacy:
                # Keep separate provenance across files, including repeated values.
                key = (r["source"], line)
                if key in seen or re.fullmatch(r"[|: =-]+", line):
                    continue
                seen.add(key)
            buf[len(buf)+1] = dict(chunk_id=r["id"], quote=line)
            chars += len(line)
    return buf


def retrieve_reader(retriever, snapshot, chunks, search, config):
    query = search["query"]
    source = search.get("source", "")
    assigned = [c for c in chunks if c["source"] == source] if source else []
    # A caller setting a score floor wants exactly that query and scoring function.
    hints = _expand(query, assigned) if config.min_score == 0 else []
    effective = " ".join([query, *hints])
    rows, _ = retriever.search(snapshot, effective, replace(config, top_k=20), source=source or None)
    if assigned:
        rows = _rank(rows, effective, assigned)
    rows = rows[:min(MAX_CHUNKS, config.top_k)]
    buf = reader_lines(rows)
    trace = dict(focus=search["focus"], query=query, source=source, retrieval_policy=POLICY,
                 expansion=hints, retrieved=[r["id"] for r in rows],
                 provided_lines=len(buf), provided_chars=sum(len(q["quote"]) for q in buf.values()))
    return rows, buf, trace

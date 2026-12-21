from __future__ import annotations

import hashlib
import json
import re
from pathlib import PurePosixPath

PIPELINE_VERSION = "markdown-lines-v1"


def digest(value) -> str:
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def normalize(text: str) -> str:
    return " ".join(text.split())


def source_name(source: str) -> str:
    source = source.replace("\\", "/").strip()
    path = PurePosixPath(source)
    if not source or path.is_absolute() or ".." in path.parts or ":" in source or "\x00" in source:
        raise ValueError("文档名必须是相对路径，不能包含 .. 或盘符")
    if path.suffix.lower() not in {".md", ".txt"}:
        raise ValueError("首版只接收 UTF-8 Markdown / TXT 文档")
    return path.as_posix()


def build_snapshot(documents: list[dict], *, chunk_chars: int = 1600) -> tuple[dict, list[dict]]:
    if not 200 <= chunk_chars <= 6000:
        raise ValueError("chunk_chars 必须在 200–6000 之间")
    if not documents or len(documents) > 200:
        raise ValueError("每次导入需要 1–200 个文档")
    records, chunks, seen = [], [], set()
    total_bytes = 0
    for document in sorted(documents, key=lambda d: d["source"]):
        source = source_name(document["source"])
        if source in seen:
            raise ValueError(f"重复文档名：{source}")
        seen.add(source)
        text = document["text"].replace("\r\n", "\n").replace("\r", "\n")
        if not text.strip() or "\x00" in text:
            raise ValueError(f"空文档或无效文本：{source}")
        size = len(text.encode())
        total_bytes += size
        if size > 2_000_000 or total_bytes > 10_000_000:
            raise ValueError("单文档最大 2 MB，单次导入总计最大 10 MB")
        version = hashlib.sha256(text.encode()).hexdigest()
        origin=document.get('origin')
        if origin is not None and (not isinstance(origin,dict) or not isinstance(origin.get('locations'),list)):
            raise ValueError('无效的全文来源定位')
        records.append({"source": source, "version": version, "text": text,**({'origin':origin} if origin else {})})
        lines = text.splitlines()
        heading, start, buffer, length = "", 1, [], 0

        def flush(end):
            nonlocal buffer, length
            content = "\n".join(buffer)
            if content.strip():
                payload = {"source": source, "version": version, "start_line": start,
                           "end_line": end, "heading": heading, "text": content}
                if origin:
                    payload['origin']={k:v for k,v in origin.items() if k!='locations'}
                    payload['locations']=[p for p in origin['locations'] if p['start_line']<=end and p['end_line']>=start]
                chunks.append({"id": "chunk_" + digest(payload)[:24], **payload,
                               "text_sha256": hashlib.sha256(content.encode()).hexdigest()})
            buffer, length = [], 0

        for number, line in enumerate(lines, 1):
            is_heading = bool(re.match(r"^#{1,6}\s+", line))
            if buffer and (is_heading or length + len(line) + 1 > chunk_chars):
                flush(number - 1)
                start = number
            if is_heading:
                heading = re.sub(r"^#+\s*", "", line).strip()
            buffer.append(line)
            length += len(line) + 1
        flush(len(lines))
    manifest = {"pipeline": PIPELINE_VERSION, "chunk_chars": chunk_chars,
                "documents": records, "chunk_ids": [c["id"] for c in chunks]}
    return {"id": "snapshot_" + digest(manifest)[:24], **manifest}, chunks

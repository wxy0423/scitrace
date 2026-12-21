from __future__ import annotations

from contextlib import contextmanager, closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from .documents import build_snapshot, digest


def now():
    return datetime.now(timezone.utc).isoformat()


class Store:
    """Immutable snapshots and records plus a transactionally hash-chained audit log."""

    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = self.root / "scitrace.sqlite3"
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS snapshots(id TEXT PRIMARY KEY, created TEXT, manifest TEXT);
                CREATE TABLE IF NOT EXISTS chunks(id TEXT PRIMARY KEY, payload TEXT);
                CREATE TABLE IF NOT EXISTS records(id TEXT PRIMARY KEY, kind TEXT, created TEXT, payload TEXT);
                CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY, created TEXT, kind TEXT,
                    payload TEXT, previous_hash TEXT, hash TEXT);
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.db, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=30000")
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _event(db, kind, payload):
        # The transaction lock serializes chain construction across requests.
        db.execute("BEGIN IMMEDIATE")
        previous = db.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        previous_hash = previous[0] if previous else "0" * 64
        stamp = now()
        value = {"created": stamp, "kind": kind, "payload": payload, "previous_hash": previous_hash}
        db.execute("INSERT INTO events(created,kind,payload,previous_hash,hash) VALUES(?,?,?,?,?)",
                   (stamp, kind, json.dumps(payload, ensure_ascii=False), previous_hash, digest(value)))

    def ingest(self, documents, *, chunk_chars=1600):
        manifest, chunks = build_snapshot(documents, chunk_chars=chunk_chars)
        with self.connect() as db:
            self._event(db, "snapshot_import", {"snapshot_id": manifest["id"], "documents": len(documents)})
            if self._snapshot_deleted(db,manifest['id']):
                raise ValueError('相同内容的文档版本已删除，请先在“已删除版本”中恢复')
            db.execute("INSERT OR IGNORE INTO snapshots VALUES(?,?,?)",
                       (manifest["id"], now(), json.dumps(manifest, ensure_ascii=False)))
            db.executemany("INSERT OR IGNORE INTO chunks VALUES(?,?)",
                           [(c["id"], json.dumps(c, ensure_ascii=False)) for c in chunks])
        return {"snapshot_id": manifest["id"], "documents": len(documents), "chunks": len(chunks)}

    @staticmethod
    def _snapshot_deleted(db,ident):
        row=db.execute("""SELECT kind FROM records WHERE kind IN ('snapshot_deletion','snapshot_restoration')
            AND json_extract(payload,'$.snapshot_id')=? ORDER BY rowid DESC LIMIT 1""",(ident,)).fetchone()
        return bool(row and row['kind']=='snapshot_deletion')

    def require_active_snapshot(self,ident):
        """New work requires an active version; immutable historical reads do not."""
        with self.connect() as db:
            if not db.execute('SELECT 1 FROM snapshots WHERE id=?',(ident,)).fetchone():raise ValueError('文档快照不存在')
            if self._snapshot_deleted(db,ident):raise ValueError('文档版本已删除，请先恢复后再用于新任务')

    def snapshots(self,*,include_deleted=False):
        with self.connect() as db:
            rows=db.execute('SELECT rowid AS version_number,* FROM snapshots ORDER BY rowid DESC').fetchall()
            return [{"id": r["id"], "created": r["created"],"version_number":r['version_number'],
                     "deleted":self._snapshot_deleted(db,r['id']),
                     "documents": len(json.loads(r["manifest"])["documents"]),
                     "chunks": len(json.loads(r["manifest"])["chunk_ids"])}
                    for r in rows if include_deleted or not self._snapshot_deleted(db,r['id'])]

    def snapshot_deletion_preview(self,ident):
        manifest,_=self.snapshot(ident)
        with self.connect() as db:
            projects=[dict(r) for r in db.execute("""SELECT DISTINCT p.id,json_extract(p.payload,'$.title') AS title
                FROM records p JOIN records l ON l.kind='project_link'
                    AND json_extract(l.payload,'$.project_id')=p.id
                WHERE p.kind='project' AND json_extract(l.payload,'$.target_kind')='snapshot'
                    AND json_extract(l.payload,'$.target_id')=?
                    AND NOT EXISTS(SELECT 1 FROM records d WHERE d.kind='project_deletion'
                        AND json_extract(d.payload,'$.project_id')=p.id)""",(ident,))]
            counts={r['kind']:r['n'] for r in db.execute("""SELECT kind,count(*) AS n FROM records
                WHERE kind IN ('answer','evaluation') AND json_extract(payload,'$.snapshot_id')=? GROUP BY kind""",(ident,))}
            busy=self._snapshot_busy_jobs(db,ident)
            deleted=self._snapshot_deleted(db,ident)
        return {'snapshot_id':ident,'documents':len(manifest['documents']),'projects':projects,
            'historical_answers':counts.get('answer',0),'historical_evaluations':counts.get('evaluation',0),
            'busy_jobs':busy,'deleted':deleted,'can_delete':not deleted and not busy,
            'scope':'从所有可用文档和项目参考列表移除；历史原文和回放保留，不永久擦除或释放磁盘；恢复后原项目关联重新可用'}

    @staticmethod
    def _snapshot_busy_jobs(db,ident):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone():return 0
        return db.execute("""SELECT count(*) FROM jobs WHERE json_extract(payload,'$.snapshot_id')=?
            AND json_extract(payload,'$.status') IN ('queued','running','cancelling')""",(ident,)).fetchone()[0]

    def set_snapshot_deleted(self,ident,deleted,*,confirm_id=None):
        self.snapshot(ident)
        if deleted and confirm_id!=ident:raise ValueError('文档版本确认信息不匹配，请重新打开删除窗口')
        kind='snapshot_deletion' if deleted else 'snapshot_restoration'
        body={'id':kind+'_'+uuid4().hex,'snapshot_id':ident,'changed_at':now(),
            'retained':'immutable documents, shared chunks, original project links and historical results'}
        with self.connect() as db:
            self._event(db,kind,{'id':body['id'],'payload_sha256':digest(body)})
            if self._snapshot_deleted(db,ident)==deleted:
                raise ValueError('文档版本已删除' if deleted else '文档版本当前未删除')
            if deleted and self._snapshot_busy_jobs(db,ident):
                raise ValueError('此文档版本仍有任务执行或排队，请先停止并等待任务结束')
            db.execute('INSERT INTO records VALUES(?,?,?,?)',(body['id'],kind,now(),json.dumps(body,ensure_ascii=False)))
        return {**body,'status':'deleted' if deleted else 'active'}

    def snapshot(self, snapshot_id):
        with self.connect() as db:
            row = db.execute("SELECT manifest FROM snapshots WHERE id=?", (snapshot_id,)).fetchone()
            if not row:
                raise ValueError("文档快照不存在")
            manifest = json.loads(row[0])
            expected, _ = build_snapshot(manifest["documents"], chunk_chars=manifest["chunk_chars"])
            if expected != manifest:
                raise ValueError("文档快照完整性检查失败")
            chunks = []
            for chunk_id in manifest["chunk_ids"]:
                row = db.execute("SELECT payload FROM chunks WHERE id=?", (chunk_id,)).fetchone()
                if not row:
                    raise ValueError("文档片段缺失")
                chunks.append(json.loads(row[0]))
            _, rebuilt = build_snapshot(manifest["documents"], chunk_chars=manifest["chunk_chars"])
            if chunks != rebuilt:
                raise ValueError("文档片段完整性检查失败")
            return manifest, chunks

    def save(self, kind, payload, *, record_id=None):
        record_id = record_id or f"{kind}_{uuid4().hex}"
        body = {**payload, "id": record_id}
        with self.connect() as db:
            self._event(db, kind, {"id": record_id, "payload_sha256": digest(body)})
            db.execute("INSERT INTO records VALUES(?,?,?,?)", (record_id, kind, now(), json.dumps(body, ensure_ascii=False)))
        return body

    def get(self, record_id):
        with self.connect() as db:
            row = db.execute("SELECT payload FROM records WHERE id=?", (record_id,)).fetchone()
        if not row:
            raise ValueError("记录不存在")
        body = json.loads(row[0])
        with self.connect() as db:
            events = [json.loads(r[0]) for r in db.execute("SELECT payload FROM events WHERE kind != 'snapshot_import'")]
        if not any(e.get("id") == record_id and e.get("payload_sha256") == digest(body) for e in events):
            raise ValueError("记录与审计哈希不一致")
        return body

    def recent(self, kind, limit=30):
        with self.connect() as db:
            return [json.loads(row[0]) for row in db.execute(
                "SELECT payload FROM records WHERE kind=? ORDER BY rowid DESC LIMIT ?", (kind, limit))]

    def answers(self, *, query="", mode="", status="", limit=20, offset=0):
        clauses, args = ["kind='answer'"], []
        for field, value in [("answer_mode", mode), ("status", status)]:
            if value:
                clauses.append(f"json_extract(payload,'$.{field}')=?")
                args.append(value)
        if query.strip():
            clauses.append("instr(lower(json_extract(payload,'$.question')),lower(?))>0")
            args.append(query.strip())
        where = " AND ".join(clauses)
        with self.connect() as db:
            count = db.execute("SELECT count(*) FROM records WHERE "+where, args).fetchone()[0]
            rows = db.execute("SELECT id,created,payload FROM records WHERE "+where+" ORDER BY rowid DESC LIMIT ? OFFSET ?", [*args, limit, offset]).fetchall()
        keys = ["question", "snapshot_id", "answer_mode", "task_type", "status", "latency_ms", "usage"]
        items = [{"id": r["id"], "created": r["created"], **{k: json.loads(r["payload"]).get(k) for k in keys}} for r in rows]
        return {"items": items, "total": count, "limit": limit, "offset": offset}

    def overview(self):
        with self.connect() as db:
            counts = {r[0]: r[1] for r in db.execute("SELECT kind,count(*) FROM records GROUP BY kind")}
            snapshots = db.execute("SELECT count(*) FROM snapshots").fetchone()[0]
        return {"snapshots": snapshots, "records": counts}

    def backup(self, output):
        output = Path(output).resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("xb"):
            pass
        try:
            # A SQLite connection context only manages transactions. Close the
            # target explicitly before FileResponse cleans its temporary file.
            with self.connect() as source, closing(sqlite3.connect(output)) as target:
                source.backup(target)
                if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("备份数据库完整性检查失败")
        except Exception:
            output.unlink(missing_ok=True)
            raise
        return {"output": str(output), "bytes": output.stat().st_size,
                "scope": "文档快照、问答、评测、期刊会议库、论文比对及审计链；不包含 LangGraph 检查点运行目录、虚拟环境或环境变量"}

    def audit(self):
        with self.connect() as db:
            rows = [dict(r) for r in db.execute("SELECT * FROM events ORDER BY seq")]
        previous = "0" * 64
        for row in rows:
            body = {k: row[k] for k in ("created", "kind", "previous_hash")}
            body["payload"] = json.loads(row["payload"])
            if row["previous_hash"] != previous or digest(body) != row["hash"]:
                raise ValueError(f"审计链校验失败：{row['seq']}")
            previous = row["hash"]
        return {"events": len(rows), "head_sha256": previous, "ok": True,
                "scope": "Local hash chain; not an externally signed tamper-proof ledger"}

"""Bounded, persisted local jobs with cooperative cancellation."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import threading
from uuid import uuid4

from fastapi import HTTPException


class JobCancelled(Exception):
    pass


def timestamp():
    return datetime.now(timezone.utc).isoformat()


class Jobs:
    def __init__(self, service):
        self.service = service
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="scitrace-jobs")
        self.slots = threading.BoundedSemaphore(3)
        self.team_slots = threading.BoundedSemaphore(1)
        self.lock, self.active = threading.RLock(), {}
        with service.store.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, payload TEXT)")
            for row in db.execute("SELECT id,payload FROM jobs").fetchall():
                data = json.loads(row["payload"])
                if data["status"] in {"queued", "running", "cancelling"}:
                    data.update(status="interrupted", error="服务已重启，未完成任务已中断；已保存记录保留", updated=timestamp())
                    db.execute("UPDATE jobs SET payload=? WHERE id=?", (json.dumps(data, ensure_ascii=False), row["id"]))

    def _write(self, ident, data):
        with self.lock, self.service.store.connect() as db:
            row = db.execute("SELECT payload FROM jobs WHERE id=?", (ident,)).fetchone()
            body = json.loads(row[0]) if row else {"id": ident, "created": timestamp()}
            body.update(data, updated=timestamp())
            if ident in self.active and self.active[ident].is_set() and body["status"] == "running":
                body["status"] = "cancelling"
            db.execute("INSERT OR REPLACE INTO jobs VALUES(?,?)", (ident, json.dumps(body, ensure_ascii=False)))

    def get(self, ident):
        with self.service.store.connect() as db:
            row = db.execute("SELECT payload FROM jobs WHERE id=?", (ident,)).fetchone()
        if row is None:
            raise ValueError("任务不存在")
        return json.loads(row[0])

    def recent(self):
        with self.service.store.connect() as db:
            return [json.loads(r[0]) for r in db.execute("SELECT payload FROM jobs ORDER BY rowid DESC LIMIT 30")]

    def cancel(self, ident):
        with self.lock:
            data = self.get(ident)
            event = self.active.get(ident)
            if event and data["status"] in {"queued", "running", "cancelling"}:
                event.set()
                self._write(ident, {"status": "cancelling", "error": "已请求取消，正在停止执行并保存可用记录"})
            return self.get(ident)

    def submit(self, request, *, team=False, discovery=None):
        if team and not self.team_slots.acquire(blocking=False):
            raise HTTPException(429, "已有 Team 任务在执行，请等待或取消该任务")
        if not self.slots.acquire(blocking=False):
            if team:
                self.team_slots.release()
            raise HTTPException(429, "任务队列已满，请等待已有任务完成")
        ident, cancelled = "job_"+uuid4().hex, threading.Event()
        with self.lock:
            self.active[ident] = cancelled
        self._write(ident, {"status": "queued", "kind": "paper_discovery" if discovery else "team" if team else "evaluation", "completed": 0, "total": 0,
                           "project_id":getattr(request,'project_id',None),
                           "task_type":"literature_discovery" if discovery else getattr(request,"task_type","qa") if team else None,
                           "question": request.topic if discovery else request.question if team else "离线检索评测", "snapshot_id": getattr(request,'snapshot_id','')})

        def run():
            try:
                if cancelled.is_set():
                    raise JobCancelled
                self._write(ident, {"status": "running"})
                if team:
                    events, completed, active_stages, planned_tasks = [], 0, set(), set()
                    def progress(event):
                        nonlocal completed
                        if event["type"] == "stage_completed":
                            completed += 1
                            active_stages.discard(event['stage'])
                        elif event['type'] == 'stage_started':
                            active_stages.add(event['stage'])
                        elif event['type']=='dag_created':
                            planned_tasks.update(event.get('task_ids',[]))
                        events.append({k: v for k, v in event.items() if k != "result"})
                        self._write(ident, {"status": "running", "completed": completed, "total": len(planned_tasks)+2 if planned_tasks else 8 if getattr(request,"task_type","qa")=="qa" else 12,
                            "stage": event.get("stage", ""), "active_stages": sorted(active_stages), "events": events[-80:]})
                    if discovery:
                        result=discovery.run(request.model_dump(exclude={'project_id','discovery_mode'}),
                            project_id=request.project_id,progress=progress,cancel_event=cancelled)
                    else:
                        options = {"task_type":request.task_type} if getattr(request,"task_type","qa")!="qa" else {}
                        if getattr(request,'planning_mode','template')=='adaptive':options['planning_mode']='adaptive'
                        if getattr(request,'task_type',None)=='article_review':options['manuscript_id']=request.manuscript_id
                        if getattr(request,'project_id',None):options['project_id']=request.project_id
                        if getattr(request,'task_type',None)=='evidence_matrix':options['matrix_fields']=request.matrix_fields
                        result = self.service.ask(request.snapshot_id, request.question, request.config.value(),
                                                  mode=getattr(request,"mode",None) or "team", progress=progress, cancel_event=cancelled,**options)
                    size = len(result.get("team", {}).get("handoffs", []))
                else:
                    def progress(completed, total):
                        if cancelled.is_set():
                            raise JobCancelled
                        self._write(ident, {"status": "running", "completed": completed, "total": total})
                    result = self.service.evaluate(request.snapshot_id,
                        request.cases if request.cases is not None else self.service.demo_cases(),
                        request.config.value(), progress=progress)
                    size = len(result["rows"])
                self._write(ident, {"status": "cancelled" if cancelled.is_set() else "completed",
                    "result_id": result["id"], "result_status": result.get("status"), "completed": size, "total": size})
            except JobCancelled:
                self._write(ident, {"status": "cancelled", "error": "任务已取消；取消前已完成的问答记录仍可查询"})
            except ValueError as exc:
                self._write(ident, {"status": "failed", "error": str(exc)})
            except Exception:
                self._write(ident, {"status": "cancelled" if cancelled.is_set() else "failed",
                    "error": "任务已取消" if cancelled.is_set() else "执行失败，请检查输入及运行依赖"})
            finally:
                with self.lock:
                    self.active.pop(ident, None)
                self.slots.release()
                if team:
                    self.team_slots.release()
        self.executor.submit(run)
        return {"job_id": ident}

    def close(self):
        with self.lock:
            for event in self.active.values():
                event.set()
        self.executor.shutdown(wait=True, cancel_futures=False)

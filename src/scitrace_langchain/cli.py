from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .retrieval import RetrievalConfig
from .service import Service
from .store import Store


def main():
    parser = argparse.ArgumentParser(description="SciTrace LangChain — document QA and evidence regression")
    parser.add_argument("--data-dir", default=".scitrace-langchain")
    commands = parser.add_subparsers(dest="command", required=True)
    web = commands.add_parser("serve")
    web.add_argument("--port", type=int, default=8770)
    commands.add_parser("demo")
    backup = commands.add_parser("backup", help="创建一致的 SQLite 备份，不覆盖已有文件")
    backup.add_argument("--output", type=Path, required=True)
    commands.add_parser("status", help="输出本地环境状态，不发起模型请求")
    venue = commands.add_parser('venues',help='本地期刊/会议库；不调用模型')
    vs=venue.add_subparsers(dest='venue_action',required=True)
    vs.add_parser('init');vs.add_parser('stats');vs.add_parser('check')
    vi=vs.add_parser('import');vi.add_argument('file',type=Path)
    vi.add_argument('--title',default='');vi.add_argument('--defaults',type=Path)
    vb=vs.add_parser('search');vb.add_argument('query',nargs='?',default='')
    vb.add_argument('--scheme',default='');vb.add_argument('--year',type=int);vb.add_argument('--kind',default='')
    vb.add_argument('--limit',type=int,default=20)
    vx=vs.add_parser('export');vx.add_argument('catalog_id');vx.add_argument('--output',type=Path,required=True)
    vr=vs.add_parser('recompare');vr.add_argument('search_id')
    ingest = commands.add_parser("import")
    ingest.add_argument("directory", type=Path)
    ingest.add_argument("--chunk-chars", type=int, default=1600)
    for name in ("ask", "evaluate"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--snapshot", required=True)
        cmd.add_argument("--method", choices=["auto", "bm25", "dense", "hybrid"], default="bm25")
        cmd.add_argument("--top-k", type=int, default=5)
        cmd.add_argument("--bm25-weight", type=float, default=.5)
        cmd.add_argument("--lsa-dimensions", type=int, default=64)
        cmd.add_argument("--seed", type=int, default=42)
        cmd.add_argument("--min-score", type=float, default=0)
        if name == "ask":
            cmd.add_argument("question")
            cmd.add_argument("--mode", choices=["auto", "extractive", "model", "agent", "team"], default=None)
            cmd.add_argument("--task-type",choices=["qa","research","implementation"],default="qa")
            cmd.add_argument('--planning-mode',choices=['template','adaptive'],default='template')
        else:
            cmd.add_argument("--cases", type=Path)
            cmd.add_argument("--output", type=Path)
    comp = commands.add_parser("compare")
    comp.add_argument("baseline")
    comp.add_argument("candidate")
    comp.add_argument("--fail-on-regression", action="store_true")
    replay = commands.add_parser("replay")
    replay.add_argument("answer_id")
    export = commands.add_parser("export")
    export.add_argument("record_id")
    export.add_argument("--graph", action="store_true")
    export.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "serve":
        import uvicorn
        from .api import create_app
        uvicorn.run(create_app(args.data_dir), host="127.0.0.1", port=args.port)
        return 0
    service = Service(Store(args.data_dir))
    try:
        config = (RetrievalConfig(method=args.method, top_k=args.top_k, bm25_weight=args.bm25_weight,
            lsa_dimensions=args.lsa_dimensions, seed=args.seed, min_score=args.min_score)
            if args.command in {"ask", "evaluate"} else None)
        if args.command=='venues':
            from .venue_quality import VenueQuality
            database=VenueQuality(service.store).database
            if args.venue_action in {'init','stats'}:result=database.stats()
            elif args.venue_action=='check':result=database.integrity()
            elif args.venue_action=='import':
                from .venue_import import read_catalog,MAX_BYTES
                if args.file.stat().st_size>MAX_BYTES:raise ValueError('目录文件最多 10 MB')
                defaults=json.loads(args.defaults.read_text(encoding='utf-8-sig')) if args.defaults else {}
                title,entries=read_catalog(args.file.name,args.file.read_text(encoding='utf-8-sig'),title=args.title,defaults=defaults)
                result=VenueQuality(service.store).import_catalog(title,entries)
            elif args.venue_action=='search':result=database.browse(query=args.query,scheme=args.scheme,year=args.year,kind=args.kind,limit=args.limit)
            elif args.venue_action=='recompare':
                if not args.search_id.startswith('paper_search_'):raise ValueError('需要论文检索记录 ID')
                result=database.recompare_search(service.store.get(args.search_id))
            else:
                value=database.catalog(args.catalog_id)
                args.output.parent.mkdir(parents=True,exist_ok=True)
                with args.output.open('x',encoding='utf-8') as out:json.dump(value,out,ensure_ascii=False,indent=2)
                result={'output':str(args.output.resolve()),'sha256':value['sha256']}
        elif args.command == "backup":
            result = service.store.backup(args.output)
        elif args.command == "status":
            from .team_bridge import public_status
            from . import __version__
            result = {"version": __version__, "model": service.model.settings.public(), "team": public_status(),
                      "workspace": service.store.overview(), "audit": service.store.audit()}
        elif args.command == "demo":
            result = service.demo()
        elif args.command == "import":
            directory = args.directory.resolve(strict=True)
            docs = []
            for path in sorted(directory.rglob("*")):
                if path.is_file() and path.suffix.lower() in {".md", ".txt"}:
                    if not path.resolve().is_relative_to(directory) or path.is_symlink():
                        raise ValueError("不能导入指向目录外的文档")
                    if path.stat().st_size > 2_000_000:
                        raise ValueError("文档超过 2 MB")
                    docs.append({"source": path.relative_to(directory).as_posix(), "text": path.read_text(encoding="utf-8-sig")})
                    if len(docs) > 200:
                        raise ValueError("单次最多导入 200 个文档")
            result = service.store.ingest(docs, chunk_chars=args.chunk_chars)
        elif args.command == "ask":
            def progress(event):
                if event["type"] in {"stage_started", "model_call_started", "stage_completed"}:
                    print(json.dumps({k: v for k, v in event.items() if k != "result"}, ensure_ascii=False), file=sys.stderr, flush=True)
            result = service.ask(args.snapshot, args.question, config, mode=args.mode, progress=progress,task_type=args.task_type,planning_mode=args.planning_mode)
        elif args.command == "evaluate":
            cases = ([json.loads(line) for line in args.cases.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
                     if args.cases else service.demo_cases())
            result = service.evaluate(args.snapshot, cases, config)
            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        elif args.command == "compare":
            result = service.compare(args.baseline, args.candidate)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 2 if args.fail_on_regression and result["losses"] else 0
        elif args.command == "export":
            result = service.export_graph(args.record_id) if args.graph else service.store.get(args.record_id)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            result = {"output": str(args.output.resolve())}
        else:
            result = service.replay(args.answer_id)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError) as exc:
        parser.exit(1, str(exc)+"\n")


if __name__ == "__main__":
    sys.exit(main())

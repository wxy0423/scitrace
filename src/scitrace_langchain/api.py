from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import asdict
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, Response, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.background import BackgroundTask

from .retrieval import RetrievalConfig
from .service import Service
from .store import Store
from .team_bridge import public_status as native_status
from . import __version__
from .jobs import Jobs


MAX_WRITE_BYTES = 12_000_000


def write_request_problem(headers):
    """Return why a local write request is unsafe, or None when it is fine.

    Browsers always declare a length, but a small CLI client may send a
    bodyless POST without Content-Length. Treat a missing header as an empty
    body; refuse only unknown-length streaming bodies and oversized ones.
    """
    declared = headers.get("content-length")
    if declared is None:
        return "请求体长度未知；不接受分块写入" if headers.get("transfer-encoding") else None
    try:
        length = int(declared)
    except ValueError:
        return "请求需声明长度且不超过 12 MB"
    if length < 0 or length > MAX_WRITE_BYTES:
        return "请求需声明长度且不超过 12 MB"
    return None


class ConfigInput(BaseModel):
    method: Literal["auto", "bm25", "dense", "hybrid"] = "bm25"
    top_k: int = Field(default=5, ge=1, le=20, strict=True)
    bm25_weight: float = Field(default=.5, ge=0, le=1, allow_inf_nan=False)
    lsa_dimensions: int = Field(default=64, ge=2, le=256, strict=True)
    seed: int = Field(default=42, ge=0, le=2**32-1, strict=True)
    min_score: float = Field(default=0, ge=0, allow_inf_nan=False)

    def value(self):
        return RetrievalConfig(**self.model_dump())


class DocumentInput(BaseModel):
    source: str = Field(min_length=1, max_length=300)
    text: str = Field(min_length=1, max_length=2_000_000)


class ImportInput(BaseModel):
    documents: list[DocumentInput] = Field(min_length=1, max_length=200)
    chunk_chars: int = Field(default=1600, ge=200, le=6000)
    project_id: str | None = None


class ProjectScopeInput(BaseModel):
    project_id: str | None = None


class SnapshotDeleteInput(BaseModel):
    confirm_id: str = Field(min_length=1,max_length=80)


class AskInput(BaseModel):
    snapshot_id: str = ''
    question: str = Field(min_length=1, max_length=4000)
    config: ConfigInput = Field(default_factory=ConfigInput)
    mode: Literal["auto", "extractive", "model", "agent", "team"] | None = None
    task_type: Literal["qa", "research", "implementation","article_review","evidence_matrix"] = "qa"
    manuscript_id: str | None = None
    project_id: str | None = None
    matrix_fields:list[dict]|None=Field(default=None,max_length=6)
    planning_mode:Literal['template','adaptive']='template'


class ManuscriptInput(BaseModel):
    title:str=Field(min_length=1,max_length=200)
    text:str=Field(min_length=1,max_length=30000)
    project_id:str|None=None


class PaperSearchInput(BaseModel):
    topic:str=Field(min_length=2,max_length=300)
    year_from:int|None=Field(default=None,ge=1800,le=2100)
    year_to:int|None=Field(default=None,ge=1800,le=2100)
    venues:list[str]=Field(default_factory=list,max_length=8)
    limit:int=Field(default=10,ge=1,le=20)
    sort:Literal['relevance','citations','recent']='relevance'
    project_id:str|None=None
    match_mode:Literal['all','any']='all'
    publication_scope:Literal['all','published']='all'
    venue_match:Literal['contains','exact']='contains'
    min_citations:int=Field(default=0,ge=0,le=1_000_000,strict=True)
    require_abstract:bool=False
    quality_filter:Literal['all','ccf_a','ccf_ab','ccf_abc','scie','jcr_q1','jcr_q12','cas_1','cas_12']='all'
    quality_year:int|None=Field(default=None,ge=1900,le=2100,strict=True)
    quality_category:str=Field(default='',max_length=200)
    discovery_mode:Literal['basic','team']='basic'


class PaperFulltextInput(BaseModel):
    model_config={'extra':'forbid'}
    paper_id:str=Field(min_length=1,max_length=80)
    project_id:str=Field(min_length=1,max_length=80)
    base_snapshot_id:str|None=Field(default=None,max_length=80)


class VenueCatalogInput(BaseModel):
    title:str=Field(min_length=1,max_length=150)
    entries:list[dict]=Field(min_length=1,max_length=50000)
    defaults:dict=Field(default_factory=dict)


class VenueFileInput(BaseModel):
    filename:str=Field(min_length=1,max_length=180)
    text:str=Field(min_length=1,max_length=10_000_000)
    title:str=Field(default='',max_length=150)
    defaults:dict=Field(default_factory=dict)


class VenueStateInput(BaseModel):
    active:bool


class JournalExportInput(BaseModel):
    filename:str=Field(min_length=1,max_length=180)
    content_base64:str=Field(min_length=1,max_length=10_666_672)
    sheet:str=Field(default='',max_length=200)
    header_row:int=Field(default=1,ge=1,le=30,strict=True)


class JournalImportInput(JournalExportInput):
    profile:Literal['mjl_scie','jcr']
    mapping:dict[str,str]=Field(default_factory=dict,max_length=9)
    defaults:dict=Field(default_factory=dict)
    title:str=Field(default='',max_length=150)
    scie_only:bool=False
    preview_sha256:str=Field(default='',max_length=64)


class JournalBatchInput(BaseModel):
    files:list[JournalExportInput]=Field(min_length=1,max_length=50)
    defaults:dict=Field(default_factory=dict)
    title:str=Field(default='',max_length=150)
    preview_sha256:str=Field(default='',max_length=64)


class VenueMatchInput(BaseModel):
    venue:str=Field(default='',max_length=500)
    issns:list[str]=Field(default_factory=list,max_length=8)
    publication_type:Literal['journal-article','proceedings-article','posted-content']='journal-article'
    title:str=Field(default='',max_length=1000)
    doi:str=Field(default='',max_length=250)
    quality_year:int|None=Field(default=None,ge=1900,le=2100)
    quality_category:str=Field(default='',max_length=200)


class PaperSelectionInput(BaseModel):
    selected_ids:list[str]=Field(min_length=1,max_length=20)
    project_id:str|None=None
    base_snapshot_id:str|None=None


class ProjectInput(BaseModel):
    title:str=Field(min_length=1,max_length=200)
    topic:str=Field(min_length=1,max_length=200)


class ProjectDeleteInput(BaseModel):
    confirm_title:str=Field(min_length=1,max_length=200)


class ProjectLinkInput(BaseModel):
    target_id:str
    target_kind:Literal['snapshot','paper_search','paper_collection','paper_fulltext','manuscript','answer','fulltext','matrix_revision']


class ReferenceMergeInput(BaseModel):
    snapshot_ids:list[str]=Field(min_length=1,max_length=20)


class FulltextInput(BaseModel):
    filename:str=Field(min_length=1,max_length=180)
    content_base64:str=Field(min_length=1,max_length=10_666_672)
    project_id:str|None=None
    as_reference:bool=True


class MatrixRevisionInput(BaseModel):
    edits:list[dict]=Field(min_length=1,max_length=36)
    comment:str=Field(min_length=1,max_length=1000)


class DoiInput(BaseModel):
    doi:str=Field(min_length=7,max_length=260)


class RevisionInput(BaseModel):
    issue_ids:list[str]=Field(min_length=1,max_length=8)


class SnapshotUpdateInput(BaseModel):
    documents: list[DocumentInput] = Field(default_factory=list, max_length=200)
    remove_sources: list[str] = Field(default_factory=list, max_length=200)
    project_id: str | None = None


class EvaluationInput(BaseModel):
    snapshot_id: str
    config: ConfigInput = Field(default_factory=ConfigInput)
    cases: list[dict] | None = Field(default=None, min_length=1, max_length=300)


class CompareInput(BaseModel):
    baseline_id: str
    candidate_id: str


def create_app(data_dir=".scitrace-langchain", *, model=None, team=None,papers=None,open_access=None):
    service = Service(Store(data_dir), model=model, team=team)
    jobs = Jobs(service)
    from .papers import PaperCatalog
    catalog=papers or PaperCatalog(service.store)
    from .open_access import OpenAccess
    oa=open_access or OpenAccess(service.store)
    from .projects import Projects
    projects=Projects(service.store)
    @asynccontextmanager
    async def lifespan(app):
        yield
        jobs.close()
    app = FastAPI(title="SciTrace Docs", version=__version__, lifespan=lifespan)
    app.state.service = service
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])

    @app.middleware("http")
    async def local_writes(request, call_next):
        if request.method in {"POST", "PUT", "DELETE", "PATCH"}:
            origin = request.headers.get("origin")
            if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
                return JSONResponse({"detail": "不允许跨站写入本地工作区"}, status_code=403)
            problem = write_request_problem(request.headers)
            if problem:
                return JSONResponse({"detail": problem}, status_code=413)
        return await call_next(request)

    @app.exception_handler(ValueError)
    async def invalid_request(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.get("/api/status")
    def status():
        return {"version": __version__, "model": service.model.settings.public(),
                "encoder": "corpus-fitted LSA", "evaluation_paid_calls": False, "team": native_status(),
                "workspace": service.store.overview(), "supported_documents": [".md", ".txt"],
                "supported_fulltext": {"formats":[".pdf",".docx"],"max_bytes":8_000_000,
                    "max_pdf_pages":100,"scope":"extracted_text_only","ocr":False,
                    "open_access":{"provider":"OpenAlex","requires_project":True,"model_calls":0,
                        "max_pdf_locations":3,"https_only":True,
                        "fallback_provider":"PMC Open Access Cloud","max_pmc_versions":3}}}

    @app.get("/api/snapshots")
    def snapshots(project_id:str|None=None,include_deleted:bool=False):
        items=service.store.snapshots(include_deleted=include_deleted)
        if project_id:
            ids={m['target_id'] for m in projects.members(project_id) if m['target_kind']=='snapshot'}
            items=[s for s in items if s['id'] in ids]
        return items

    @app.get('/api/snapshots/{ident}/deletion-preview')
    def snapshot_deletion_preview(ident:str):
        return service.store.snapshot_deletion_preview(ident)

    @app.post('/api/snapshots/{ident}/delete')
    def snapshot_delete(ident:str,request:SnapshotDeleteInput):
        with jobs.lock:return service.store.set_snapshot_deleted(ident,True,confirm_id=request.confirm_id)

    @app.post('/api/snapshots/{ident}/restore')
    def snapshot_restore(ident:str):
        return service.store.set_snapshot_deleted(ident,False)

    @app.get("/api/snapshots/{ident}")
    def snapshot(ident: str):
        manifest, chunks = service.store.snapshot(ident)
        return {"id": ident, "documents": [{"source": d["source"], "version": d["version"],
                   "lines": len(d["text"].splitlines()),'origin':d.get('origin')} for d in manifest["documents"]], "chunks": len(chunks)}

    @app.post("/api/snapshots/{ident}/update")
    def update_snapshot(ident: str, request: SnapshotUpdateInput):
        if request.project_id:
            if not projects.contains(request.project_id,ident,'snapshot'):raise ValueError('目标文档版本不属于当前项目')
        result=service.update_snapshot(ident, [d.model_dump() for d in request.documents], request.remove_sources)
        if request.project_id:projects.attach(request.project_id,result['snapshot_id'],'snapshot')
        return result

    @app.get("/api/snapshot-diff")
    def snapshot_diff(baseline: str, candidate: str):
        return service.compare_snapshots(baseline, candidate)

    @app.get("/api/snapshots/{ident}/document")
    def document(ident: str, source: str = Query(max_length=300), start: int = Query(1, ge=1), end: int | None = Query(None, ge=1)):
        manifest, _ = service.store.snapshot(ident)
        found = next((d for d in manifest["documents"] if d["source"] == source), None)
        if found is None:
            raise ValueError("文档不在指定快照中")
        lines = found["text"].splitlines()
        stop = min(end or start+199, len(lines), start+499)
        if start > len(lines) or stop < start:
            raise ValueError("请求的原文行号超出范围")
        return {"snapshot_id": ident, "source": source, "version": found["version"], "total_lines": len(lines),
                "start": start, "end": stop, "lines": [{"number": i, "text": lines[i-1]} for i in range(start, stop+1)],
                'origin':found.get('origin'),
                'locations':[p for p in found.get('origin',{}).get('locations',[]) if p['start_line']<=stop and p['end_line']>=start]}

    @app.post("/api/import")
    def ingest(request: ImportInput):
        if request.project_id:projects.get(request.project_id)
        result=service.store.ingest([d.model_dump() for d in request.documents], chunk_chars=request.chunk_chars)
        if request.project_id:projects.attach(request.project_id,result['snapshot_id'],'snapshot')
        return result

    @app.post("/api/demo")
    def demo(request:ProjectScopeInput|None=None):
        ident=request.project_id if request else None
        if ident:projects.get(ident)
        result=service.demo()
        if ident:projects.attach(ident,result['snapshot_id'],'snapshot')
        return result

    @app.post('/api/manuscripts')
    def manuscript(request:ManuscriptInput):
        from .manuscripts import create_manuscript
        if request.project_id:projects.get(request.project_id)
        article=create_manuscript(service.store,request.title,request.text,project_id=request.project_id)
        if request.project_id:projects.attach(request.project_id,article['id'],'manuscript')
        return article

    @app.post('/api/projects')
    def project_create(request:ProjectInput):return projects.create(request.title,request.topic)

    @app.get('/api/projects')
    def project_list():return projects.list()

    @app.post('/api/projects/{ident}/delete')
    def project_delete(ident:str,request:ProjectDeleteInput):
        with jobs.lock:
            return projects.delete(ident,request.confirm_title)

    @app.get('/api/projects/{ident}')
    def project_get(ident:str):return {**projects.get(ident),'members':projects.members(ident),'references':projects.references(ident)}

    @app.post('/api/projects/{ident}/attach')
    def project_attach(ident:str,request:ProjectLinkInput):return projects.attach(ident,request.target_id,request.target_kind)

    @app.post('/api/projects/{ident}/references')
    def project_merge(ident:str,request:ReferenceMergeInput):return projects.merge(ident,request.snapshot_ids)

    @app.post('/api/fulltext')
    def fulltext_import(request:FulltextInput):
        import base64,binascii
        try:data=base64.b64decode(request.content_base64,validate=True)
        except (ValueError,binascii.Error):raise ValueError('文件编码无效') from None
        from .fulltext import import_fulltext
        return import_fulltext(service.store,request.filename,data,project_id=request.project_id,as_reference=request.as_reference)

    @app.get('/api/fulltext/{ident}/original')
    def fulltext_original(ident:str):
        from .fulltext import original_bytes
        from urllib.parse import quote
        record,data=original_bytes(service.store,ident)
        return Response(data,media_type='application/octet-stream',headers={'Content-Disposition':"attachment; filename*=UTF-8''"+quote(record['filename']),
            'X-Content-Type-Options':'nosniff','Cache-Control':'no-store'})

    @app.post('/api/fulltext/{ident}/manuscript')
    def fulltext_manuscript(ident:str):
        from .manuscripts import create_manuscript
        if not ident.startswith('fulltext_'):raise ValueError('需要全文记录 ID')
        full=service.store.get(ident)
        if len(full['text'])>30000:raise ValueError('提取文本超过审校单次 30000 字符，请复制相关章节分节审校')
        article=create_manuscript(service.store,full['filename'],full['text'],project_id=full.get('project_id'),fulltext_id=ident)
        if full.get('project_id'):projects.attach(full['project_id'],article['id'],'manuscript')
        return article

    @app.get('/api/matrix/fields')
    def matrix_fields():
        from .matrix import DEFAULT_FIELDS
        return DEFAULT_FIELDS

    @app.post('/api/matrix/{ident}/revise')
    def matrix_revise(ident:str,request:MatrixRevisionInput):
        from .matrix import revise_matrix
        return revise_matrix(service.store,ident,request.edits,request.comment)

    @app.get('/api/matrix/{ident}/csv')
    def matrix_export(ident:str):
        from .matrix import matrix_csv
        if not ident.startswith(('answer_','matrix_revision_')):raise ValueError('需要矩阵记录 ID')
        return PlainTextResponse(matrix_csv(service.store.get(ident)),media_type='text/csv',headers={'Content-Disposition':'attachment; filename="evidence-matrix.csv"'})

    @app.post('/api/academic/demo')
    def academic_demo():
        from .manuscripts import create_manuscript
        folder=Path(__file__).parent/'demo/academic'
        article=create_manuscript(service.store,'跌倒检测示例稿（含预设错误，非真实实验）',
            (folder/'fall_detection_example.md').read_text(encoding='utf-8'),is_test_fixture=True)
        snapshot=service.store.ingest([{'source':'papers/fall_detection_reference.md',
            'text':(folder/'fall_detection_references.md').read_text(encoding='utf-8')}])
        return {'manuscript':article,**snapshot,'model_calls':0,'scope':'Deliberately flawed software fixture; no real experiment or model review.'}

    @app.get('/api/manuscripts')
    def manuscript_list():
        return [{k:r.get(k) for k in ('id','title','sha256','project_id','fulltext_id')} for r in service.store.recent('manuscript',50)]

    @app.get('/api/manuscripts/{ident}')
    def manuscript_get(ident:str):
        from .manuscripts import get_manuscript
        return get_manuscript(service.store,ident)

    @app.get('/api/manuscripts/{ident}/checks')
    def manuscript_checks(ident:str):
        from .manuscripts import get_manuscript,local_checks
        return {'issues':local_checks(get_manuscript(service.store,ident)),'model_calls':0,'scope':'规则提示，尚未经过模型或人工审核'}

    @app.post('/api/reviews/{ident}/apply')
    def apply_review(ident:str,request:RevisionInput):
        from .manuscripts import apply_revision
        return apply_revision(service.store,ident,request.issue_ids)

    @app.get('/api/papers/catalogs')
    def paper_catalogs():
        from .venue_quality import VenueQuality
        return VenueQuality(service.store).summaries()

    @app.post('/api/papers/catalogs')
    def import_paper_catalog(request:VenueCatalogInput):
        from .venue_quality import VenueQuality
        return VenueQuality(service.store).import_catalog(request.title,[{**request.defaults,**r} for r in request.entries])

    @app.get('/api/papers/catalogs/{ident}')
    def paper_catalog_detail(ident:str):
        from .venue_quality import VenueQuality
        return VenueQuality(service.store).database.catalog(ident)

    @app.post('/api/papers/catalogs/{ident}/state')
    def paper_catalog_state(ident:str,request:VenueStateInput):
        from .venue_quality import VenueQuality
        return VenueQuality(service.store).database.set_active(ident,request.active)

    @app.post('/api/venues/import-file')
    def venue_import_file(request:VenueFileInput):
        from .venue_quality import VenueQuality
        from .venue_import import read_catalog
        title,entries=read_catalog(request.filename,request.text,title=request.title,defaults=request.defaults)
        return VenueQuality(service.store).import_catalog(title,entries)

    @app.get('/api/journal-sources')
    def journal_sources():
        from .journal_sources import SOURCES
        return {'sources':SOURCES,'mode':'local_export_import','formats':['csv','tsv','xlsx'],
            'live_api_connected':False,'scope':'本地导入官方/机构导出，不包含全量商业数据；JCR API 订阅另行配置'}

    def journal_bytes(request):
        import base64,binascii
        try:value=base64.b64decode(request.content_base64,validate=True)
        except (ValueError,binascii.Error):raise ValueError('目录文件编码无效') from None
        if not 1<=len(value)<=8_000_000:raise ValueError('目录文件最多 8 MB')
        return value

    @app.post('/api/journal-sources/inspect')
    def journal_inspect(request:JournalExportInput):
        from .journal_sources import inspect
        return inspect(request.filename,journal_bytes(request),sheet=request.sheet,header_row=request.header_row)

    @app.post('/api/journal-sources/preview')
    def journal_preview(request:JournalImportInput):
        from .journal_sources import preview
        options=request.model_dump(exclude={'filename','content_base64','preview_sha256'})
        return preview(request.filename,journal_bytes(request),**options)

    @app.post('/api/journal-sources/import')
    def journal_import(request:JournalImportInput):
        from .journal_sources import commit
        options=request.model_dump(exclude={'filename','content_base64'})
        return commit(service.store,request.filename,journal_bytes(request),**options)

    @app.post('/api/journal-sources/batch-preview')
    def journal_batch_preview(request:JournalBatchInput):
        from .journal_sources import preview_batch
        files=[(r.filename,journal_bytes(r)) for r in request.files]
        return preview_batch(files,defaults=request.defaults,title=request.title)

    @app.post('/api/journal-sources/batch-import')
    def journal_batch_import(request:JournalBatchInput):
        from .journal_sources import commit_batch
        files=[(r.filename,journal_bytes(r)) for r in request.files]
        return commit_batch(service.store,files,defaults=request.defaults,title=request.title,preview_sha256=request.preview_sha256)

    @app.get('/api/venues/stats')
    def venue_stats():
        from .venue_quality import VenueQuality
        return VenueQuality(service.store).database.stats()

    @app.get('/api/venues')
    def venues(query:str=Query('',max_length=200),scheme:Literal['','CCF','SCIE','JCR','CAS']='',rank:str=Query('',max_length=10),
               year:int|None=Query(None,ge=1900,le=2100),kind:Literal['','journal','conference']='',
               limit:int=Query(20,ge=1,le=100),offset:int=Query(0,ge=0,le=1_000_000)):
        from .venue_quality import VenueQuality
        return VenueQuality(service.store).database.browse(query=query,scheme=scheme,rank=rank,year=year,kind=kind,limit=limit,offset=offset)

    @app.get('/api/venues/checks/{ident}')
    def venue_check(ident:str):
        from .venue_quality import VenueQuality
        return VenueQuality(service.store).database.check(ident)

    @app.post('/api/venues/compare')
    def venue_compare(request:VenueMatchInput):
        import re
        from .venue_quality import VenueQuality
        from .papers import normalize_doi
        if not request.venue.strip() and not request.issns:raise ValueError('请提供渠道名称或 ISSN')
        if any(not re.fullmatch(r'\d{4}-\d{3}[\dXx]',i) for i in request.issns):raise ValueError('ISSN 格式无效')
        paper=request.model_dump(exclude={'quality_year','quality_category'})
        if paper['doi']:paper['doi']=normalize_doi(paper['doi'])
        database=VenueQuality(service.store).database
        check=database.compare(paper,year=request.quality_year,category=request.quality_category)
        return database.check(database.save_checks([(paper,check)])[0])

    @app.get('/api/venues/{ident}')
    def venue_detail(ident:str):
        from .venue_quality import VenueQuality
        return VenueQuality(service.store).database.detail(ident)

    @app.post('/api/papers/{ident}/recompare')
    def papers_recompare(ident:str):
        from .venue_quality import VenueQuality
        if not ident.startswith('paper_search_'):raise ValueError('需要论文检索记录')
        return VenueQuality(service.store).database.recompare_search(service.store.get(ident))

    @app.post('/api/papers/search')
    def papers_search(request:PaperSearchInput):
        if request.project_id:projects.get(request.project_id)
        if request.discovery_mode=='team':
            if not service.model.settings.public()['configured']:raise ValueError('Agent 联想检索需要启动带模型配置的服务')
            from .paper_discovery import PaperDiscovery
            with jobs.lock:return jobs.submit(request,team=True,discovery=PaperDiscovery(service.store,service.team))
        result=catalog.search(**request.model_dump(exclude={'project_id','discovery_mode'}))
        if request.project_id:projects.attach(request.project_id,result['id'],'paper_search')
        return result

    @app.post('/api/papers/plan')
    def papers_plan(request:PaperSearchInput):
        from .paper_query import prepare_query,scholar_url
        if request.year_from and request.year_to and request.year_from>request.year_to:raise ValueError('起始年份不能晚于结束年份')
        plan=prepare_query(request.topic,request.match_mode)
        return {'query_plan':plan,'scholar_url':scholar_url(plan,request.year_from,request.year_to),
                'external_requests':0,'model_calls':0,
                'scholar_scope':'外部打开 Google Scholar；不自动导回结果，发表渠道、摘要和引用门槛需在外部自行核对。'}

    @app.get('/api/papers')
    def papers_history():return [r for r in service.store.recent('paper_search',40) if r.get('retrieval_phase')!='agent_unreviewed'][:20]

    @app.post('/api/papers/verify')
    def papers_verify(request:DoiInput):return catalog.lookup(request.doi)

    @app.post('/api/papers/{ident}/collection')
    def papers_collect(ident:str,request:PaperSelectionInput):
        if request.project_id:
            projects.get(request.project_id)
            if not projects.contains(request.project_id,ident,'paper_search'):raise ValueError('检索记录不属于当前项目，请先加入项目')
            if request.base_snapshot_id and not projects.contains(request.project_id,request.base_snapshot_id,'snapshot'):raise ValueError('目标文档版本不属于当前项目')
        result=catalog.collection(ident,request.selected_ids,base_snapshot_id=request.base_snapshot_id) if request.base_snapshot_id else catalog.collection(ident,request.selected_ids)
        if request.project_id:
            projects.attach(request.project_id,result['id'],'paper_collection');projects.attach(request.project_id,result['snapshot_id'],'snapshot')
        return result

    @app.post('/api/papers/{ident}/fulltext')
    def papers_fulltext(ident:str,request:PaperFulltextInput):
        return oa.acquire(ident,request.paper_id,request.project_id,base_snapshot_id=request.base_snapshot_id)

    @app.get('/api/papers/{ident}/fulltexts')
    def papers_fulltext_history(ident:str,project_id:str):
        projects.get(project_id)
        if not projects.contains(project_id,ident,'paper_search'):raise ValueError('检索记录不属于当前项目')
        with service.store.connect() as db:
            rows=db.execute("SELECT id FROM records WHERE kind='paper_fulltext' AND "
                "json_extract(payload,'$.project_id')=? AND json_extract(payload,'$.search_id')=? ORDER BY rowid DESC",
                (project_id,ident)).fetchall()
        return [service.store.get(r['id']) for r in rows]

    @app.get('/api/papers/{ident}/bibtex')
    def papers_bibtex(ident:str):
        from .papers import bibliography
        from fastapi.responses import PlainTextResponse
        if not ident.startswith(('paper_search_','paper_collection_')):raise ValueError('需要论文检索或文献库 ID')
        result=service.store.get(ident)
        return PlainTextResponse(bibliography([*result['papers'],*result.get('related_papers',[])]),media_type='text/plain',
            headers={'Content-Disposition':'attachment; filename="scitrace-references.bib"'})

    @app.post("/api/route")
    def route_preview(request: AskInput):
        from .routing import route
        return route(request.question,request.task_type)

    @app.post("/api/ask")
    def ask(request: AskInput):
        from .routing import route
        if request.mode is None:
            request.mode="auto" if service.model.settings.public()["configured"] else "extractive"
        selected=route(request.question,request.task_type) if request.mode=="auto" else None
        if selected and not service.model.settings.public()["configured"]:
            raise ValueError("自动分流需要配置 DeepSeek 或显式指定模型服务")
        target=selected["mode"] if selected else request.mode
        if request.task_type != "qa" and target != "team":
            raise ValueError("调研、实施方案和文章审校需要选择协作解答")
        if request.task_type=='article_review':
            from .manuscripts import get_manuscript
            get_manuscript(service.store,request.manuscript_id)
        if request.project_id:
            projects.get(request.project_id)
            if request.snapshot_id and not projects.contains(request.project_id,request.snapshot_id,'snapshot'):raise ValueError('参考版本不属于当前项目')
            if request.manuscript_id and not projects.contains(request.project_id,request.manuscript_id,'manuscript'):raise ValueError('原稿不属于当前项目')
        if request.task_type=='evidence_matrix':
            from .matrix import fields_checked
            request.matrix_fields=fields_checked(request.matrix_fields)
            count=len(service.store.snapshot(request.snapshot_id)[0]['documents'])
            if not 1<=count<=6:raise ValueError('矩阵每次选择 1–6 份文献')
        if target == "team":
            with jobs.lock:
                if request.project_id:projects.get(request.project_id)
                if request.snapshot_id:service.store.require_active_snapshot(request.snapshot_id)
                result=jobs.submit(request, team=True)
                if selected:result["routing"]=selected
                return result
        return service.ask(request.snapshot_id, request.question, request.config.value(), mode=request.mode,project_id=request.project_id)

    @app.get("/api/answers")
    def answers(q: str = Query("", max_length=200), mode: Literal["", "extractive", "model", "agent", "team"] = "",
                status: Literal["", "success", "blocked", "provider_error", "team_error", "cancelled"] = "",
                limit: int = Query(20, ge=1, le=50), offset: int = Query(0, ge=0)):
        return service.store.answers(query=q, mode=mode, status=status, limit=limit, offset=offset)

    @app.get("/api/records/{ident}")
    def record(ident: str):
        return service.store.get(ident)

    @app.post("/api/replay/{ident}")
    def replay(ident: str):
        return service.replay(ident)

    @app.get("/api/graph/{ident}")
    def graph(ident: str):
        return service.export_graph(ident)

    @app.get("/api/demo-cases")
    def cases():
        return service.demo_cases()

    @app.post("/api/evaluations")
    def evaluate(request: EvaluationInput):
        with jobs.lock:
            service.store.require_active_snapshot(request.snapshot_id)
            return jobs.submit(request)

    @app.get("/api/jobs/{ident}")
    def job(ident: str):
        return jobs.get(ident)

    @app.get("/api/jobs")
    def recent_jobs():
        return jobs.recent()

    @app.post("/api/jobs/{ident}/cancel")
    def cancel_job(ident: str):
        return jobs.cancel(ident)

    @app.get("/api/evaluations")
    def evaluations():
        return [{k: r[k] for k in ("id", "snapshot_id", "config", "metrics", "dataset_sha256")}
                for r in service.store.recent("evaluation")]

    @app.post("/api/compare")
    def comparison(request: CompareInput):
        return service.compare(request.baseline_id, request.candidate_id)

    @app.get("/api/audit")
    def audit():
        return service.store.audit()

    @app.post("/api/backup")
    def backup():
        # SQLite's backup API includes committed WAL state. Serve a temporary
        # copy, then remove it after the download; never replace the live DB.
        directory = TemporaryDirectory(prefix="scitrace-langchain-backup-")
        try:
            path = Path(directory.name) / "scitrace-langchain-backup.sqlite3"
            service.store.backup(path)
            return FileResponse(path, media_type="application/vnd.sqlite3",
                filename="scitrace-langchain-backup.sqlite3",
                headers={"Cache-Control": "no-store"},
                background=BackgroundTask(directory.cleanup))
        except Exception:
            directory.cleanup()
            raise

    static = Path(__file__).parent / "static"
    app.mount("/static", StaticFiles(directory=static), name="static")
    @app.get("/")
    def home():
        return FileResponse(static / "index.html")

    @app.get("/help")
    def help_page():
        return FileResponse(static / "help.html")
    return app

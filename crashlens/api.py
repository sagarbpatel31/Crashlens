"""HTTP API for CrashLens analysis, counterfactuals, and run history."""
import os
import secrets
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from . import EvidenceRemovalError, IncidentBundle, Investigation, analyze, evaluate_counterfactual, remove_evidence
from .briefing import BriefingError, BriefingUnavailable, generate_briefing
from .export import render_markdown
from .__main__ import MAX_BUNDLE_BYTES, parse_bundle_bytes
from .schemas import CounterfactualReport, OperatorBriefing, RunSummary, StoredRun
from .store import RunStore


def _validation_detail(exc: ValidationError) -> list[dict]:
    return [{"loc": list(error["loc"]), "msg": error["msg"]}
            for error in exc.errors(include_url=False, include_context=False, include_input=False)]


def create_app(db_path=None) -> FastAPI:
    app = FastAPI(title="CrashLens", version="0.1.0",
                  description="Evidence-based Linux container incident investigation")
    origins = [origin.strip() for origin in os.getenv(
        "CRASHLENS_CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"
    ).split(",") if origin.strip()]
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=False,
                       allow_methods=["GET", "POST"], allow_headers=["Content-Type", "X-API-Key"])
    store = RunStore(db_path)
    api_key = os.getenv("CRASHLENS_API_KEY", "")
    app.state.store = store
    app.state.auth_required = bool(api_key)

    def require_api_key(x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None):
        if api_key and not secrets.compare_digest(x_api_key or "", api_key):
            raise HTTPException(status_code=401, detail="invalid or missing API key")

    auth = [Depends(require_api_key)]

    async def read_bundle(request: Request) -> IncidentBundle:
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > MAX_BUNDLE_BYTES:
            raise HTTPException(status_code=413, detail="bundle exceeds the 8 MiB limit")
        chunks, total = [], 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > MAX_BUNDLE_BYTES:
                raise HTTPException(status_code=413, detail="bundle exceeds the 8 MiB limit")
            chunks.append(chunk)
        raw = b"".join(chunks)
        try:
            return parse_bundle_bytes(raw)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=_validation_detail(exc)) from None
        except (ValueError, RecursionError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @app.get("/healthz")
    def healthz():
        return {"status": "ok", "report_version": 1, "auth_required": bool(api_key),
                "ai_briefing": bool(os.getenv("FIREWORKS_API_KEY"))}

    @app.get("/api/v1/schema/bundle", dependencies=auth)
    def bundle_schema():
        return IncidentBundle.model_json_schema()

    @app.get("/api/v1/schema/investigation", dependencies=auth)
    def investigation_schema():
        return Investigation.model_json_schema()

    @app.get("/api/v1/schema/counterfactual", dependencies=auth)
    def counterfactual_schema():
        return CounterfactualReport.model_json_schema()

    @app.post("/api/v1/analyze", response_model=Investigation, dependencies=auth)
    async def analyze_bundle(request: Request):
        return analyze(await read_bundle(request))

    @app.post("/api/v1/counterfactual", response_model=CounterfactualReport, dependencies=auth)
    async def counterfactual(request: Request):
        pointers = request.query_params.getlist("without")
        if not pointers:
            raise HTTPException(status_code=422, detail="at least one 'without' pointer is required")
        bundle = await read_bundle(request)
        try:
            return evaluate_counterfactual(bundle, pointers)
        except EvidenceRemovalError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @app.post("/api/v1/briefing", response_model=OperatorBriefing, dependencies=auth)
    async def briefing(request: Request):
        pointers = request.query_params.getlist("without")
        bundle = await read_bundle(request)
        try:
            derived = remove_evidence(bundle, pointers) if pointers else bundle
            report = analyze(derived)
            return generate_briefing(derived, report, removed_pointers=pointers)
        except EvidenceRemovalError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except BriefingUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        except BriefingError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from None

    @app.post("/api/v1/export", dependencies=auth)
    async def export_report(request: Request):
        if request.query_params.get("format", "markdown").lower() not in {"markdown", "md"}:
            raise HTTPException(status_code=422, detail="only markdown export is supported")
        pointers = request.query_params.getlist("without")
        bundle = await read_bundle(request)
        try:
            derived = remove_evidence(bundle, pointers) if pointers else bundle
            report = analyze(derived)
        except EvidenceRemovalError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        markdown = render_markdown(report, derived)
        return Response(content=markdown, media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="crashlens-{report.run_id}.md"'})

    @app.post("/api/v1/runs", response_model=StoredRun, status_code=201, dependencies=auth)
    async def save_run(request: Request):
        bundle = await read_bundle(request)
        report = analyze(bundle)
        return store.save(bundle, report)

    @app.get("/api/v1/runs", response_model=list[RunSummary], dependencies=auth)
    def list_runs():
        return store.list()

    @app.get("/api/v1/runs/{bundle_sha256}/bundle", dependencies=auth)
    def get_run_bundle(bundle_sha256: str):
        stored = store.get(bundle_sha256)
        if stored is None:
            raise HTTPException(status_code=404, detail="run not found")
        return Response(content=stored.bundle.model_dump_json(), media_type="application/json")

    @app.get("/api/v1/runs/{bundle_sha256}", response_model=StoredRun, dependencies=auth)
    def get_run(bundle_sha256: str):
        stored = store.get(bundle_sha256)
        if stored is None:
            raise HTTPException(status_code=404, detail="run not found")
        return stored

    frontend = Path(__file__).resolve().parent.parent / "frontend"
    if frontend.is_dir():
        app.mount("/", StaticFiles(directory=frontend, html=True), name="frontend")

    return app


app = create_app()

"""Review web UI (`labsheet serve`): FastAPI + one static HTML page with plain JS.

Security: binds to 127.0.0.1 by default; strict Content-Security-Policy (no inline scripts);
documents and pages are addressed only by validated ids, never by file paths; every state change is
a POST carrying a per-process CSRF token; every decision goes to the append-only audit log.
"""

import hmac
import re
import secrets
import shutil
import tempfile
import threading
from contextvars import ContextVar
from pathlib import Path
from typing import NamedTuple

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

from labsheet import audit
from labsheet.analytes import load_dictionary, parse_number
from labsheet.display import document_warning, measurement_display
from labsheet.ingest import RejectedFile
from labsheet.models import Document
from labsheet.pipeline import list_documents, load_document, save_document
from labsheet.signals import STATUS_ORDER, computed_status

STATIC = Path(__file__).resolve().parent / "static"
# Extraction results of the synthetic documents in data/examples, so the demo works without API calls.
SAMPLES = Path(__file__).resolve().parent.parent / "data" / "examples" / "results"
# One more synthetic report, with two pages and a Critical value (scripts/build_tour_sample.py); it is
# loaded with the samples and used by the guided tour.
TOUR_SAMPLES = Path(__file__).resolve().parent.parent / "data" / "examples" / "tour" / "results"
TOUR_ID = re.compile(r"^[0-9a-f]{16}$")


class Scope(NamedTuple):
    """Where one request reads and writes: the real work directory, or the tour sandbox."""

    cfg: dict
    work: Path
    audit: Path


def copy_results(src_dir: Path, dest: Path) -> list[str]:
    """Copy stored results (document.json and page images only) into a work directory."""
    copied = []
    if not src_dir.is_dir():
        return copied
    for src in sorted(src_dir.iterdir()):
        if not (src.is_dir() and DOC_ID.fullmatch(src.name) and (src / "document.json").is_file()):
            continue
        target = dest / src.name
        if target.exists():
            continue
        target.mkdir(parents=True)
        for f in src.iterdir():
            if f.name == "document.json" or re.fullmatch(r"page-\d+\.png", f.name):
                shutil.copyfile(f, target / f.name)
        copied.append(src.name)
    return copied
DOC_ID = re.compile(r"^[0-9a-f]{12}$")
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class Correction(BaseModel):
    value_raw: str
    unit_raw: str | None = None
    reason: str | None = None  # required when the value is Critical


class Reason(BaseModel):
    reason: str | None = None


REASON_MIN, REASON_MAX = 5, 300


def critical_reason(m, reason: str | None) -> str | None:
    """A Critical value is confirmed or corrected only with a written reason (checked here, whatever
    the UI does). Returns the cleaned reason, or None for other values."""
    if m.status != "critical":
        return None
    text = " ".join((reason or "").split())
    if not REASON_MIN <= len(text) <= REASON_MAX:
        raise HTTPException(422, f"A Critical value needs a reason of {REASON_MIN} to {REASON_MAX} characters "
                                 "before it can be confirmed or corrected.")
    return text


class Selection(BaseModel):
    indices: list[int] | None = None  # rows shown to the reviewer (a filter is active); None = all


class Acknowledgement(BaseModel):
    acknowledged: bool = False
    indices: list[int] | None = None


class BulkUndo(BaseModel):
    batch: str


# Fields a correction changes; restored by "revert".
EXTRACTED_FIELDS = ("value_raw", "value", "qualifier", "unit_raw", "unit", "value_canonical")


def create_app(cfg: dict, extractor_factory=None) -> FastAPI:
    app = FastAPI(title="labsheet", docs_url=None, redoc_url=None, openapi_url=None)
    csrf_token = secrets.token_urlsafe(32)
    lock = threading.Lock()
    work = Path(cfg["paths"]["work_dir"])
    audit_path = Path(cfg["paths"]["audit_log"])
    d = load_dictionary()

    # Tour sandbox: a throw-away copy of the sample results with its own audit log. Requests that carry
    # the X-Tour-Session header of the active sandbox use it instead of the real work directory, through
    # the same endpoints and rules. At most one sandbox exists; leftovers are removed at start-up.
    base_scope = Scope(cfg, work, audit_path)
    scope_var: ContextVar[Scope | None] = ContextVar("labsheet_scope", default=None)
    tour_root = work / "tour"
    tour_lock = threading.Lock()
    tour: dict = {"active": None}  # {"id", "root", "scope"}
    if tour_root.exists():
        shutil.rmtree(tour_root, ignore_errors=True)

    def sc() -> Scope:
        return scope_var.get() or base_scope

    def in_tour() -> bool:
        return scope_var.get() is not None

    def remove_sandbox() -> None:
        active = tour["active"]
        tour["active"] = None
        if active:
            shutil.rmtree(active["root"], ignore_errors=True)
        if tour_root.exists() and not any(tour_root.iterdir()):
            tour_root.rmdir()  # leave data/work exactly as it was

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        if request.method not in ("GET", "HEAD"):
            sent = request.headers.get("x-csrf-token", "")
            if not hmac.compare_digest(sent, csrf_token):
                return JSONResponse({"detail": "Missing or invalid CSRF token."}, status_code=403)
        token = None
        session = request.headers.get("x-tour-session")
        if session is None and request.method == "GET":
            session = request.query_params.get("tour")  # page images and export links cannot send headers
        if session is not None and request.url.path != "/api/tour/end":
            with tour_lock:
                active = tour["active"]
            if not (active and TOUR_ID.fullmatch(session) and hmac.compare_digest(session, active["id"])):
                return JSONResponse({"detail": "The tour workspace has ended."}, status_code=409)
            token = scope_var.set(active["scope"])
        try:
            response = await call_next(request)
        finally:
            if token is not None:
                scope_var.reset(token)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        return response

    def doc_or_404(doc_id: str) -> Document:
        if not DOC_ID.fullmatch(doc_id):
            raise HTTPException(404, "Unknown document.")
        try:
            return load_document(doc_id, sc().cfg)
        except FileNotFoundError:
            raise HTTPException(404, "Unknown document.") from None

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html", media_type="text/html")

    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    @app.get("/static/{name}")
    def static(name: str):
        allowed = {"app.js": "text/javascript", "tour.js": "text/javascript", "app.css": "text/css"}
        if name not in allowed:
            raise HTTPException(404)
        return FileResponse(STATIC / name, media_type=allowed[name])

    @app.get("/api/session")
    def session():
        return {"csrf_token": csrf_token}

    @app.get("/api/documents")
    def documents():
        out = []
        for doc in list_documents(sc().cfg):
            counts: dict[str, int] = {}
            for m in doc.measurements:
                counts[m.status] = counts.get(m.status, 0) + 1
            out.append({"id": doc.id, "source_file": doc.source_file, "kind": doc.kind, "lab_name": doc.lab_name,
                        "collected_at": doc.collected_at, "patient_ref": doc.patient_ref, "counts": counts,
                        "doc_flags": [f.model_dump() for f in doc.doc_flags]})
        out.sort(key=lambda x: x["source_file"])
        return out

    @app.get("/api/documents/{doc_id}")
    def document(doc_id: str):
        doc = doc_or_404(doc_id)
        data = doc.model_dump(mode="json")
        order = sorted(range(len(doc.measurements)), key=lambda i: (STATUS_ORDER[doc.measurements[i].status], i))
        data["review_order"] = order
        data["display"] = [measurement_display(m, d, doc.doc_flags) for m in doc.measurements]
        data["warning"] = document_warning(doc)
        return data

    @app.get("/api/documents/{doc_id}/pages/{number}")
    def page_image(doc_id: str, number: int):
        doc = doc_or_404(doc_id)
        if not 1 <= number <= doc.pages:
            raise HTTPException(404)
        path = sc().work / doc_id / f"page-{number}.png"
        if not path.exists():
            raise HTTPException(404)
        return FileResponse(path, media_type="image/png")

    def flag_record(doc: Document, acknowledged: bool) -> dict | None:
        """Audit details for decisions on a flagged document: which flags, and whether the reviewer
        confirmed checking the document against the original."""
        if not doc.doc_flags:
            return None
        return {"document_flags": {"codes": [f.code.value for f in doc.doc_flags], "acknowledged": acknowledged}}

    def update(doc_id: str, index: int, action: str, change, acknowledged: bool = False,
               reason: str | None = None) -> dict:
        with lock:
            doc = doc_or_404(doc_id)
            if not 0 <= index < len(doc.measurements):
                raise HTTPException(404, "Unknown measurement.")
            m = doc.measurements[index]
            note = critical_reason(m, reason)
            old = {"value_raw": m.value_raw, "unit_raw": m.unit_raw, "status": m.status}
            change(m)
            if doc.doc_flags:
                m.flag_acknowledged = acknowledged
            if note is not None:
                m.review_note = note
            new = {"value_raw": m.value_raw, "unit_raw": m.unit_raw, "status": m.status}
            save_document(doc, sc().cfg)
            extra = {**(flag_record(doc, acknowledged) or {}), **({"reason": note} if note is not None else {})}
            audit.append(sc().audit, action, doc_id, index, m.raw_name, old, new, extra or None)
            return m.model_dump(mode="json")

    @app.post("/api/documents/{doc_id}/measurements/{index}/confirm")
    def confirm(doc_id: str, index: int, acknowledged: bool = False, body: Reason | None = None):
        def change(m):
            m.status = "confirmed"
        return update(doc_id, index, "confirm", change, acknowledged, body.reason if body else None)

    @app.post("/api/documents/{doc_id}/measurements/{index}/correct")
    def correct(doc_id: str, index: int, body: Correction, acknowledged: bool = False):
        value, qualifier = parse_number(body.value_raw)
        if value is None:
            raise HTTPException(422, "Value is not a number.")
        unit_raw = (body.unit_raw or "").strip() or None

        def change(m):
            if m.extracted is None:
                m.extracted = {k: getattr(m, k) for k in EXTRACTED_FIELDS}
            m.value_raw, m.value, m.qualifier = body.value_raw.strip(), value, qualifier
            if unit_raw is not None:
                m.unit_raw = unit_raw
            if m.analyte and d.is_known_unit(m.analyte, m.unit_raw):
                m.value_canonical, m.unit = d.to_canonical(m.analyte, value, m.unit_raw)
            else:
                m.value_canonical, m.unit = None, None
            m.status = "corrected"
        return update(doc_id, index, "correct", change, acknowledged, body.reason)

    @app.post("/api/documents/{doc_id}/confirm-all")
    def confirm_all(doc_id: str, body: Acknowledgement):
        """Confirm the values of a flagged document (all, or the visible ones), only after the reviewer
        confirms checking it against the original. Critical values are never confirmed in bulk."""
        with lock:
            doc = doc_or_404(doc_id)
            if not doc.doc_flags:
                raise HTTPException(409, "This document is not flagged; confirm its OK values instead.")
            if not body.acknowledged:
                raise HTTPException(409, "Confirm that you have checked this document against the original first.")
            changed = []
            batch = secrets.token_hex(6)
            wanted = set(range(len(doc.measurements))) if body.indices is None else set(body.indices)
            skipped_critical = 0
            for i, m in enumerate(doc.measurements):
                if i not in wanted or m.status in ("confirmed", "corrected"):
                    continue
                if m.status == "critical":
                    skipped_critical += 1
                    continue
                old = {"value_raw": m.value_raw, "unit_raw": m.unit_raw, "status": m.status}
                m.status = "confirmed"
                m.flag_acknowledged = True
                changed.append(i)
                audit.append(sc().audit, "confirm_all_flagged", doc_id, i, m.raw_name, old,
                             {"value_raw": m.value_raw, "unit_raw": m.unit_raw, "status": "confirmed"},
                             {**flag_record(doc, True), "batch": batch})
            doc.last_bulk = {"id": batch, "indices": changed} if changed else None
            save_document(doc, sc().cfg)
            return {"confirmed": changed, "batch": doc.last_bulk["id"] if changed else None,
                    "skipped_critical": skipped_critical}

    @app.post("/api/documents/{doc_id}/confirm-auto-ok")
    def confirm_auto(doc_id: str, body: Selection | None = None):
        """Confirm the OK values (all, or the visible ones when a filter is active)."""
        with lock:
            doc = doc_or_404(doc_id)
            changed = []
            batch = secrets.token_hex(6)
            wanted = None if body is None or body.indices is None else set(body.indices)
            for i, m in enumerate(doc.measurements):
                if m.status == "auto_ok" and (wanted is None or i in wanted):
                    m.status = "confirmed"
                    changed.append(i)
                    audit.append(sc().audit, "confirm_auto_ok", doc_id, i, m.raw_name,
                                 {"value_raw": m.value_raw, "unit_raw": m.unit_raw, "status": "auto_ok"},
                                 {"value_raw": m.value_raw, "unit_raw": m.unit_raw, "status": "confirmed"},
                                 {"batch": batch})
            doc.last_bulk = {"id": batch, "indices": changed} if changed else None
            save_document(doc, sc().cfg)
            return {"confirmed": changed, "batch": doc.last_bulk["id"] if changed else None}

    def undo_one(doc: Document, i: int, batch: str | None = None) -> str:
        """Undo the human decision on one value. Appends to the audit log; never removes entries."""
        m = doc.measurements[i]
        old = {"value_raw": m.value_raw, "unit_raw": m.unit_raw, "status": m.status}
        if m.status == "corrected":
            action = "revert"
            for k, v in (m.extracted or {}).items():
                setattr(m, k, v)
            m.extracted = None
        elif m.status == "confirmed":
            action = "unconfirm"
        else:
            raise HTTPException(409, "There is nothing to undo for this value.")
        m.flag_acknowledged = None
        m.review_note = None  # undo needs no reason; the old one stays in the audit log
        m.status = computed_status(m, doc, d)
        new = {"value_raw": m.value_raw, "unit_raw": m.unit_raw, "status": m.status}
        audit.append(sc().audit, action, doc.id, i, m.raw_name, old, new, {"batch": batch} if batch else None)
        return action

    @app.post("/api/documents/{doc_id}/measurements/{index}/undo")
    def undo(doc_id: str, index: int):
        with lock:
            doc = doc_or_404(doc_id)
            if not 0 <= index < len(doc.measurements):
                raise HTTPException(404, "Unknown measurement.")
            action = undo_one(doc, index)
            if doc.last_bulk and index in doc.last_bulk["indices"]:
                rest = [i for i in doc.last_bulk["indices"] if i != index]
                doc.last_bulk = {"id": doc.last_bulk["id"], "indices": rest} if rest else None
            save_document(doc, sc().cfg)
            return {"action": action, "measurement": doc.measurements[index].model_dump(mode="json")}

    @app.post("/api/documents/{doc_id}/undo-bulk")
    def undo_bulk(doc_id: str, body: BulkUndo):
        """Undo the last bulk confirmation: every value it confirmed that is still confirmed."""
        with lock:
            doc = doc_or_404(doc_id)
            if not doc.last_bulk or doc.last_bulk["id"] != body.batch:
                raise HTTPException(409, "This action can no longer be undone.")
            undone = [i for i in doc.last_bulk["indices"] if doc.measurements[i].status == "confirmed"]
            for i in undone:
                undo_one(doc, i, body.batch)
            doc.last_bulk = None
            save_document(doc, sc().cfg)
            return {"undone": undone}

    def comparison(before: str, after: str) -> dict:
        from labsheet.compare import compare

        return compare(doc_or_404(before), doc_or_404(after), d)

    @app.get("/api/compare")
    def compare_view(before: str, after: str):
        return comparison(before, after)

    @app.get("/api/compare/export.{fmt}")
    def compare_export(fmt: str, before: str, after: str):
        from labsheet.compare import to_csv, to_xlsx

        result = comparison(before, after)
        if result["export_blocked"]:
            raise HTTPException(409, "Export is blocked until every value of both documents is reviewed "
                                     "and both documents belong to the same patient.")
        name = f"before-after_{before}_{after}"
        if fmt == "csv":
            return Response(to_csv(result), media_type="text/csv; charset=utf-8",
                            headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})
        if fmt == "xlsx":
            return Response(to_xlsx(result),
                            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            headers={"Content-Disposition": f'attachment; filename="{name}.xlsx"'})
        raise HTTPException(404)

    @app.post("/api/samples")
    def load_samples():
        """Copy the stored sample results into the work directory (no parsing, no model calls)."""
        if in_tour():
            raise HTTPException(409, "Sample documents are already loaded in the tour.")
        return {"loaded": copy_results(SAMPLES, work) + copy_results(TOUR_SAMPLES, work)}

    @app.post("/api/tour/start")
    def tour_start():
        """Create the tour sandbox: a copy of the sample results with its own audit log."""
        with tour_lock:
            remove_sandbox()  # at most one sandbox at a time
            tour_id = secrets.token_hex(8)
            root = tour_root / tour_id
            sandbox_work = root / "work"
            sandbox_work.mkdir(parents=True)
            copy_results(SAMPLES, sandbox_work)
            copy_results(TOUR_SAMPLES, sandbox_work)
            scope_cfg = {**cfg, "paths": {**cfg["paths"], "work_dir": str(sandbox_work),
                                          "audit_log": str(root / "audit.jsonl")}}
            tour["active"] = {"id": tour_id, "root": root,
                              "scope": Scope(scope_cfg, sandbox_work, root / "audit.jsonl")}
        return {"id": tour_id}

    @app.post("/api/tour/end")
    def tour_end(request: Request):
        """Remove the tour sandbox. Ending an already ended tour is not an error."""
        session = request.headers.get("x-tour-session", "")
        with tour_lock:
            active = tour["active"]
            if active and hmac.compare_digest(session, active["id"]):
                remove_sandbox()
        return {"ended": True}

    @app.post("/api/documents")
    async def upload(request: Request):
        if in_tour():  # the tour never reads new files, so it never calls the model
            raise HTTPException(409, "Uploading is not available during the tour.")
        if extractor_factory is None:
            raise HTTPException(503, "Uploads are disabled.")
        limit = int(cfg["input"]["max_file_mb"]) * 1024 * 1024
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > limit:
                raise HTTPException(413, f"File is larger than {cfg['input']['max_file_mb']} MB.")
        if not body:
            raise HTTPException(400, "Empty upload.")
        from starlette.concurrency import run_in_threadpool

        from labsheet.llm import BudgetExceeded, FatalAPIError
        from labsheet.pipeline import process_file

        # The browser may send the original file name; it is only displayed, never used as a path.
        from urllib.parse import unquote

        name = unquote(request.headers.get("x-file-name", "upload"))
        name = re.sub(r"[\x00-\x1f\x7f]", "", name.replace("\\", "/").rsplit("/", 1)[-1])[:100] or "upload"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "upload"
            path.write_bytes(bytes(body))
            extractor, passes = extractor_factory()
            try:
                doc = await run_in_threadpool(process_file, path, cfg, extractor, passes, None, name)
            except RejectedFile as exc:
                raise HTTPException(422, str(exc)) from None
            except (BudgetExceeded, FatalAPIError) as exc:
                raise HTTPException(503, str(exc)) from None
        return {"id": doc.id}

    return app


def serve(cfg: dict, host: str, port: int) -> None:
    import uvicorn

    from labsheet.llm import Budget, ClaudeExtractor, passes_from_config

    budget = Budget.from_config(cfg)

    def factory():
        return (ClaudeExtractor(cfg, budget, cache_dir=Path(cfg["paths"]["work_dir"]) / "cache"),
                passes_from_config(cfg))

    uvicorn.run(create_app(cfg, factory), host=host, port=port, log_level="warning", server_header=False)

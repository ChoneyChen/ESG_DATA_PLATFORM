"""Independent local ingestion service. Receipt precedes any review/publication."""
from contextlib import asynccontextmanager
import os
from zipfile import BadZipFile
from pathlib import Path
from esg_runtime.release import ModuleRelease
from fastapi import FastAPI, Request, HTTPException, Query
from fastapi.responses import JSONResponse
from .client import DatabaseBridge, DatabaseError, module_release
from .ingestion import decode_archive, MAX_ARCHIVE_BYTES
from .contracts import CaptureFactPage
from esg_contracts.exports import IngestionReceipt, EXPORT_VERSION
from .projector import ProjectionWorker
from .products_api import product_router
from .sources_api import sources_router


def create_app(bridge=None):
    owned = bridge is None
    bridge = bridge or DatabaseBridge({"ESG_DATABASE_PROFILE": "capture"})
    release = module_release("capture")
    projector = ProjectionWorker(bridge)

    @asynccontextmanager
    async def lifespan(app):
        if owned:
            bridge.start()
            projector.start()
        yield
        if owned:
            projector.close()
            bridge.close()

    app = FastAPI(title="Independent extraction ingestion", lifespan=lifespan)

    @app.exception_handler(DatabaseError)
    async def database_error(_, exc):
        status = 404 if exc.code == "not_found" else 422 if exc.code in {
            "invalid_query", "invalid_cursor", "invalid_preview", "restatement_publication_order_conflict"
        } else 409 if exc.code in {"preview_changed", "revision_conflict", "restatement_cycle", "projection_in_use"} else 503
        return JSONResponse(status_code=status, content={"detail": "投影已被发布快照引用，不能单独彻底删除。" if exc.code == "projection_in_use" else exc.code})

    @app.get("/health")
    def health():
        schema = bridge.call("ingestion_health", {})
        ready = schema.get("ready")
        if not ready:
            raise HTTPException(503, "Install the capture schema with the explicit management command")
        return {**release.snapshot(), "status": "ok", "export_contract": EXPORT_VERSION,
                "supported_export_contracts": ["extraction-export-1.1", EXPORT_VERSION], "auto_publish": False,
                "products_ready": bool(schema.get("products_ready"))}

    @app.post("/v1/ingestion/exports", response_model=IngestionReceipt)
    async def ingest(request: Request):
        if release.snapshot()["restart_required"]:
            raise HTTPException(503, "Restart the updated receiver before ingesting")
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > MAX_ARCHIVE_BYTES:
                raise HTTPException(413, "Export exceeds receiver capacity")
        try:
            payload = decode_archive(bytes(data))
            result = bridge.call("ingest_export", payload)
            projector.wake()
            return result
        except DatabaseError as exc:
            raise HTTPException(409 if exc.code == "export_identity_conflict" else 503, exc.code) from exc
        except (ValueError, KeyError, TypeError, BadZipFile) as exc:
            raise HTTPException(422, "Export archive is invalid: " + str(exc)[:200]) from exc

    @app.get("/v1/ingestion/receipts/{export_id}", response_model=IngestionReceipt)
    def receipt(export_id: str):
        import re
        if not re.fullmatch(r"export-[a-f0-9]{64}", export_id):
            raise HTTPException(404, "Unknown export")
        result = bridge.call("export_receipt", {"export_id": export_id})
        if result is None:
            raise HTTPException(404, "Receipt not found")
        return result

    @app.get("/v1/ingestion/exports/{export_id}/facts", response_model=CaptureFactPage)
    def facts(export_id: str, limit: int = Query(200, ge=1, le=1000), cursor: str | None = Query(None, max_length=2048),
              period: str | None = Query(None, max_length=160), clause_key: str | None = Query(None, max_length=160),
              relation: str | None = Query(None, pattern="^(match|different|uncertain)$")):
        receipt(export_id)
        return bridge.call("capture_facts", {"export_id": export_id,"limit":limit,"cursor":cursor,"period":period,"clause_key":clause_key,"relation":relation})

    app.include_router(product_router(bridge, release, projector))
    app.include_router(sources_router(bridge,release))
    return app


app = create_app()

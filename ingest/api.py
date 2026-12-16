"""Small HTTP endpoint for n8n.

    uvicorn ingest.api:app --host 172.17.0.1 --port 8088   # Docker bridge on Linux
    uvicorn ingest.api:app --host 127.0.0.1 --port 8088    # Docker Desktop
"""
from __future__ import annotations

import hmac
import os
import re
from typing import Annotated, Literal

import psycopg
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from ingest.embed import EmbeddingError
from ingest.parse import ParseError
from ingest.store import ingest_file, reindex

load_dotenv()
MAX_BYTES = 50 * 1024 * 1024
app = FastAPI(title="ops-knowledge-hub ingest")
_bearer = HTTPBearer(auto_error=False)


def require_token(cred: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]) -> None:
    expected = os.getenv("INGEST_API_TOKEN", "")
    if not expected:
        raise HTTPException(503, "INGEST_API_TOKEN is not set")
    if cred is None or not hmac.compare_digest(cred.credentials.encode(), expected.encode()):
        raise HTTPException(401, "bad token")


def _connect() -> psycopg.Connection:
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)


@app.get("/health")
def health() -> dict:
    return {"ok": True}


# Plain `def`: FastAPI runs it in a worker thread, so parsing does not block the server.
@app.post("/ingest", dependencies=[Depends(require_token)])
def post_ingest(
    file: Annotated[UploadFile, File()],
    source: Annotated[Literal["drive", "gmail", "upload"], Form()],
    source_id: Annotated[str, Form(min_length=1)],
    department: Annotated[Literal["sales", "claims", "mgmt"], Form()],
    sensitivity: Annotated[Literal["public", "internal", "confidential"], Form()],
    title: Annotated[str | None, Form()] = None,
    filename: Annotated[str | None, Form()] = None,  # n8n cannot always name the uploaded part
) -> dict:
    data = file.file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, f"file is larger than {MAX_BYTES // 1024 // 1024} MB")
    try:
        with _connect() as conn:
            r = ingest_file(conn, name=filename or file.filename or source_id, data=data, source=source, source_id=source_id,
                            department=department, sensitivity=sensitivity, title=title)
    except ParseError as e:
        raise HTTPException(422, str(e)) from e
    except EmbeddingError as e:
        raise HTTPException(502, str(e)) from e
    return {"status": r.status, "document_id": r.document_id, "chunks": r.chunks}


@app.post("/reindex", dependencies=[Depends(require_token)])
def post_reindex(changed_since: Annotated[str | None, Query(examples=["24h"])] = None) -> dict:
    hours = None
    if changed_since is not None:
        m = re.fullmatch(r"(\d{1,4})([hd])", changed_since)
        if not m:
            raise HTTPException(422, "changed_since must look like 24h or 7d")
        hours = int(m[1]) * (24 if m[2] == "d" else 1)
    try:
        with _connect() as conn:
            return {"reindexed": reindex(conn, hours)}
    except EmbeddingError as e:
        raise HTTPException(502, str(e)) from e

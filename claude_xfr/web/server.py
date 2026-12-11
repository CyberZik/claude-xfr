"""FastAPI backend for Claude XFR web interface."""
from __future__ import annotations

import io
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from claude_xfr.core import (
    Session,
    copy_sessions,
    discover_sessions,
    export_package,
    find_cards_roots,
    get_account_json,
    get_jobs_dir,
    get_transcript_root,
    import_package,
    is_claude_running,
    list_accounts,
    move_sessions,
    read_current_account,
)
from claude_xfr import __version__

# ── App setup ─────────────────────────────────────────────────────────────────

app = FastAPI(
    title="Claude XFR",
    description="Claude Code session transfer tool",
    version=__version__,
    docs_url="/api/docs",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

STATIC_DIR = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# ── Pydantic models ───────────────────────────────────────────────────────────

class TransferRequest(BaseModel):
    root_idx: int = 0
    source_account: str
    dest_root_idx: int = 0
    dest_account: str
    dest_org: Optional[str] = None
    session_ids: list[str]
    mode: str  # "copy" or "move"
    overwrite: bool = False


class ExportRequest(BaseModel):
    root_idx: int = 0
    account: str
    session_ids: list[str]
    include_transcripts: bool = True


class ImportRequest(BaseModel):
    dest_root_idx: int = 0
    dest_account: str
    dest_org: Optional[str] = None
    overwrite: bool = False


# ── Helper ────────────────────────────────────────────────────────────────────

def _get_root(idx: int) -> Path:
    roots = find_cards_roots()
    if not roots:
        raise HTTPException(503, "No Claude session storage found on this machine.")
    idx = max(0, min(idx, len(roots) - 1))
    return roots[idx]


def _resolve_dest_org(root: Path, account: str, hint: Optional[str]) -> str:
    if hint:
        return hint
    accounts = list_accounts(root)
    for acc in accounts:
        if acc["uuid"] == account and acc["orgs"]:
            return acc["orgs"][0]
    return "00000000-0000-0000-0000-000000000000"


def _sessions_by_ids(root: Path, account: str, session_ids: list[str]) -> list[Session]:
    all_sessions = discover_sessions(root)
    id_set = set(session_ids)
    return [s for s in all_sessions if s.account_uuid == account and s.session_id in id_set]


# ── Routes ────────────────────────────────────────────────────────────────────

@app.get("/")
def index():
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/api/status")
def get_status():
    """System information and health check."""
    import platform
    roots = find_cards_roots()
    return {
        "version": __version__,
        "platform": platform.system(),
        "platform_release": platform.release(),
        "claude_running": is_claude_running(),
        "roots": [str(r) for r in roots],
        "roots_count": len(roots),
        "current_account": read_current_account(get_account_json()),
    }


@app.get("/api/roots")
def get_roots():
    """List all Claude session storage roots."""
    roots = find_cards_roots()
    return {
        "roots": [
            {"idx": i, "path": str(r), "exists": r.is_dir()}
            for i, r in enumerate(roots)
        ]
    }


@app.get("/api/accounts")
def get_accounts(root_idx: int = 0):
    """List accounts in a cards root."""
    root = _get_root(root_idx)
    current = read_current_account(get_account_json())
    accounts = list_accounts(root)
    for acc in accounts:
        acc["is_current"] = acc["uuid"] == current
    return {"root": str(root), "accounts": accounts}


@app.get("/api/sessions")
def get_sessions(root_idx: int = 0, account: str = "", include_archived: bool = False):
    """List sessions for an account."""
    if not account:
        raise HTTPException(400, "account query param is required")
    root = _get_root(root_idx)
    sessions = discover_sessions(root)
    result = [
        s.to_dict()
        for s in sessions
        if s.account_uuid == account
        and (include_archived or not s.is_archived)
    ]
    return {"sessions": result, "total": len(result)}


@app.post("/api/transfer")
def transfer(req: TransferRequest):
    """Copy or move sessions between accounts."""
    if is_claude_running():
        raise HTTPException(
            409,
            "Claude Desktop is running. Close it before transferring sessions.",
        )

    if req.mode not in ("copy", "move"):
        raise HTTPException(400, "mode must be 'copy' or 'move'")

    src_root = _get_root(req.root_idx)
    dst_root = _get_root(req.dest_root_idx)
    dest_org = _resolve_dest_org(dst_root, req.dest_account, req.dest_org)
    sessions = _sessions_by_ids(src_root, req.source_account, req.session_ids)

    if not sessions:
        raise HTTPException(404, "No matching sessions found")

    jobs_dir = get_jobs_dir()
    jobs_dir.mkdir(parents=True, exist_ok=True)

    if req.mode == "copy":
        results = copy_sessions(
            sessions, dst_root, req.dest_account, dest_org, jobs_dir, req.overwrite
        )
    else:
        results = move_sessions(sessions, dst_root, req.dest_account, dest_org, jobs_dir)

    return {"results": results}


@app.post("/api/export")
def export_sessions(req: ExportRequest):
    """Export sessions as a downloadable .claudexfr.zip."""
    root = _get_root(req.root_idx)
    sessions = _sessions_by_ids(root, req.account, req.session_ids)

    if not sessions:
        raise HTTPException(404, "No matching sessions found")

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    fname = f"claude_sessions_{ts}.claudexfr.zip"

    # Write to a temp file and stream it
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    tmp.close()
    tmp_path = Path(tmp.name)

    try:
        export_package(
            sessions,
            get_transcript_root(),
            tmp_path,
            include_transcripts=req.include_transcripts,
        )
        data = tmp_path.read_bytes()
    finally:
        tmp_path.unlink(missing_ok=True)

    return StreamingResponse(
        io.BytesIO(data),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.post("/api/import")
async def import_sessions(
    file: UploadFile = File(...),
    dest_root_idx: int = 0,
    dest_account: str = "",
    dest_org: Optional[str] = None,
    overwrite: bool = False,
):
    """Import sessions from an uploaded .claudexfr.zip."""
    if not dest_account:
        raise HTTPException(400, "dest_account is required")

    dst_root = _get_root(dest_root_idx)
    resolved_org = _resolve_dest_org(dst_root, dest_account, dest_org)

    # Save upload to temp file
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    try:
        content = await file.read()
        tmp.write(content)
        tmp.close()
        tmp_path = Path(tmp.name)

        results = import_package(
            tmp_path,
            dst_root,
            dest_account,
            resolved_org,
            get_transcript_root(),
            get_jobs_dir(),
            overwrite=overwrite,
        )
    finally:
        Path(tmp.name).unlink(missing_ok=True)

    return {"results": results}

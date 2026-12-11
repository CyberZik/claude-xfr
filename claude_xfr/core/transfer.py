"""Session copy, move, export, and import operations.

Safety contract:
  - Claude Desktop MUST be closed before any operation (caller's responsibility).
  - Every copy is verified with SHA-256 before the source is removed (move).
  - Operations are logged to a timestamped job folder for undo support.
  - Atomic writes via temp-file → rename to prevent partial writes.
"""
import json
import shutil
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from .safety import sha256_file, verify_copy
from .session import Session, find_transcript, discover_sessions

MANIFEST_VERSION = "1.0"


class TransferError(Exception):
    """Raised when a transfer operation cannot be completed safely."""


class SafetyError(TransferError):
    """Raised when an integrity check fails."""


# ── helpers ──────────────────────────────────────────────────────────────────

def _dest_dir(dest_root: Path, account: str, org: str) -> Path:
    d = dest_root / account / org
    d.mkdir(parents=True, exist_ok=True)
    return d


def _atomic_copy(src: Path, dst: Path) -> None:
    """Copy src → dst atomically via a sibling temp file."""
    tmp = dst.with_suffix(".tmp")
    try:
        shutil.copy2(src, tmp)
        tmp.replace(dst)
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        raise TransferError(f"Copy failed: {exc}") from exc


def _make_job_dir(jobs_dir: Path) -> Path:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    job = jobs_dir / ts
    job.mkdir(parents=True, exist_ok=True)
    return job


# ── single-session operations ─────────────────────────────────────────────────

def _check_cli_id_conflict(cli_session_id: str, dest_root: Path, dest_account: str) -> bool:
    """Return True if any existing card at the destination already uses this cliSessionId."""
    account_dir = dest_root / dest_account
    if not account_dir.is_dir():
        return False
    for card in account_dir.rglob("local_*.json"):
        if card.is_symlink():
            continue
        try:
            import json as _json
            data = _json.loads(card.read_text(encoding="utf-8-sig", errors="replace"))
            if data.get("cliSessionId") == cli_session_id:
                return True
        except Exception:
            continue
    return False


def copy_session(
    session: Session,
    dest_root: Path,
    dest_account: str,
    dest_org: str,
    jobs_dir: Path,
    overwrite: bool = False,
) -> Path:
    """Copy a session card to a destination account folder.

    Returns the destination path.
    Raises SafetyError if the destination already exists with different content
    and overwrite=False.
    """
    dst_dir = _dest_dir(dest_root, dest_account, dest_org)
    dst = dst_dir / session.path.name

    if dst.exists():
        if not overwrite:
            if sha256_file(dst) == session.get_sha256():
                return dst  # Already identical — skip silently
            raise SafetyError(
                f"Destination already exists and differs: {dst}\n"
                "Use overwrite=True to replace it."
            )
    elif not overwrite:
        # Check that no other card at the destination already uses the same cliSessionId
        if _check_cli_id_conflict(session.cli_session_id, dest_root, dest_account):
            raise SafetyError(
                f"A card at the destination already references cliSessionId "
                f"{session.cli_session_id}. Use overwrite=True to force."
            )

    _atomic_copy(session.path, dst)

    if not verify_copy(session.path, dst):
        dst.unlink(missing_ok=True)
        raise SafetyError("SHA-256 mismatch after copy")

    return dst


def move_session(
    session: Session,
    dest_root: Path,
    dest_account: str,
    dest_org: str,
    jobs_dir: Path,
) -> Path:
    """Copy a session card to destination, verify, then remove the source.

    A backup of the source is kept in the job folder so the operation can
    be undone (see restore_session_from_job).
    """
    job_dir = _make_job_dir(jobs_dir)
    backup_dir = job_dir / "backup-source"
    backup_dir.mkdir()

    # 1. Backup source
    backup = backup_dir / session.path.name
    _atomic_copy(session.path, backup)
    if not verify_copy(session.path, backup):
        backup.unlink(missing_ok=True)
        raise SafetyError("Source backup hash mismatch — aborting move")

    # 2. Copy to destination
    dst = copy_session(session, dest_root, dest_account, dest_org, job_dir)

    # 3. Verify destination matches backup
    if sha256_file(backup) != sha256_file(dst):
        raise SafetyError("Destination does not match backup — aborting delete")

    # 4. Remove source
    session.path.unlink()

    # 5. Write receipt
    receipt = {
        "operation": "move",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "source": str(session.path),
        "destination": str(dst),
        "backup": str(backup),
        "hash": sha256_file(dst),
    }
    (job_dir / "receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")

    return dst


def undo_move(job_dir: Path) -> None:
    """Restore a moved session from a job backup."""
    receipt_path = job_dir / "receipt.json"
    if not receipt_path.exists():
        raise TransferError(f"No receipt found in {job_dir}")

    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    if receipt.get("operation") != "move":
        raise TransferError("Job is not a move operation")

    backup = Path(receipt["backup"])
    source = Path(receipt["source"])
    dest = Path(receipt["destination"])

    if not backup.exists():
        raise TransferError(f"Backup file not found: {backup}")

    # Verify destination still matches what we put there
    if dest.exists():
        if sha256_file(dest) != receipt["hash"]:
            raise SafetyError("Destination was modified since the move — cannot undo safely")
        dest.unlink()

    source.parent.mkdir(parents=True, exist_ok=True)
    _atomic_copy(backup, source)
    if not verify_copy(backup, source):
        source.unlink(missing_ok=True)
        raise SafetyError("Hash mismatch when restoring source from backup")


# ── bulk operations ───────────────────────────────────────────────────────────

def _topological_order(sessions: list[Session]) -> list[Session]:
    """Sort sessions so parents always precede their forked children."""
    by_id = {s.session_id: s for s in sessions}
    ordered: list[Session] = []
    visited: set[str] = set()

    def visit(s: Session) -> None:
        if s.session_id in visited:
            return
        parent_id = s.parent_session_id
        if parent_id and parent_id in by_id:
            visit(by_id[parent_id])
        visited.add(s.session_id)
        ordered.append(s)

    for s in sessions:
        visit(s)
    return ordered


def copy_sessions(
    sessions: list[Session],
    dest_root: Path,
    dest_account: str,
    dest_org: str,
    jobs_dir: Path,
    overwrite: bool = False,
    progress_cb: Optional[Callable[[str, int, int], None]] = None,
) -> list[dict]:
    """Copy multiple sessions (parents before children). Returns a results list."""
    ordered = _topological_order(sessions)
    results = []
    for i, s in enumerate(ordered):
        if progress_cb:
            progress_cb(s.title, i + 1, len(ordered))
        try:
            dst = copy_session(s, dest_root, dest_account, dest_org, jobs_dir, overwrite)
            results.append({"title": s.title, "status": "ok", "path": str(dst)})
        except Exception as exc:
            results.append({"title": s.title, "status": "error", "reason": str(exc)})
    return results


def move_sessions(
    sessions: list[Session],
    dest_root: Path,
    dest_account: str,
    dest_org: str,
    jobs_dir: Path,
    progress_cb: Optional[Callable[[str, int, int], None]] = None,
) -> list[dict]:
    """Move multiple sessions (parents before children). Returns a results list."""
    ordered = _topological_order(sessions)
    results = []
    for i, s in enumerate(ordered):
        if progress_cb:
            progress_cb(s.title, i + 1, len(ordered))
        try:
            dst = move_session(s, dest_root, dest_account, dest_org, jobs_dir)
            results.append({"title": s.title, "status": "ok", "path": str(dst)})
        except Exception as exc:
            results.append({"title": s.title, "status": "error", "reason": str(exc)})
    return results


# ── export / import (cross-machine transfer) ──────────────────────────────────

def export_package(
    sessions: list[Session],
    transcript_root: Path,
    output_path: Path,
    include_transcripts: bool = True,
    progress_cb: Optional[Callable[[str, int, int], None]] = None,
) -> Path:
    """Create a portable .claudexfr.zip package for cross-machine transfer.

    Package layout:
      manifest.json                              ← metadata
      cards/<account>/<org>/local_<uuid>.json    ← session cards
      transcripts/<cli_session_id>.jsonl         ← conversation transcripts (optional)
    """
    manifest = {
        "version": MANIFEST_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "tool": "claude-xfr",
        "sessions": [],
    }

    with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for i, session in enumerate(sessions):
            if progress_cb:
                progress_cb(session.title, i + 1, len(sessions))

            card_arc = (
                f"cards/{session.account_uuid}/{session.org_uuid}/{session.path.name}"
            )
            zf.write(session.path, card_arc)

            transcript_arc: Optional[str] = None
            if include_transcripts:
                tp = find_transcript(session.cli_session_id, transcript_root)
                if tp and tp.exists():
                    transcript_arc = f"transcripts/{session.cli_session_id}.jsonl"
                    zf.write(tp, transcript_arc)

            manifest["sessions"].append(
                {
                    "session_id": session.session_id,
                    "cli_session_id": session.cli_session_id,
                    "title": session.title,
                    "cwd": session.cwd,
                    "card_arc": card_arc,
                    "transcript_arc": transcript_arc,
                    "original_account": session.account_uuid,
                    "original_org": session.org_uuid,
                    "created_at": (
                        session.created_at.isoformat() if session.created_at else None
                    ),
                    "last_activity_at": (
                        session.last_activity_at.isoformat()
                        if session.last_activity_at
                        else None
                    ),
                }
            )

        zf.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))

    return output_path


def import_package(
    zip_path: Path,
    dest_root: Path,
    dest_account: str,
    dest_org: str,
    transcript_root: Path,
    jobs_dir: Path,
    overwrite: bool = False,
    progress_cb: Optional[Callable[[str, int, int], None]] = None,
) -> list[dict]:
    """Import sessions from a .claudexfr.zip package.

    Cards go into <dest_root>/<dest_account>/<dest_org>/.
    Transcripts are restored to <transcript_root>/ only if they don't exist yet.
    """
    results = []

    with zipfile.ZipFile(zip_path, "r") as zf:
        try:
            manifest = json.loads(zf.read("manifest.json"))
        except Exception as exc:
            raise TransferError(f"Invalid package — cannot read manifest: {exc}") from exc

        if manifest.get("version") != MANIFEST_VERSION:
            raise TransferError(
                f"Unsupported package version: {manifest.get('version')}"
            )

        dst_dir = _dest_dir(dest_root, dest_account, dest_org)
        entries = manifest.get("sessions", [])

        for i, entry in enumerate(entries):
            if progress_cb:
                progress_cb(entry.get("title", "?"), i + 1, len(entries))

            title = entry.get("title", "(untitled)")
            try:
                # --- Card ---
                card_arc = entry["card_arc"]
                dst_card = dst_dir / Path(card_arc).name

                if dst_card.exists() and not overwrite:
                    results.append(
                        {"title": title, "status": "skipped", "reason": "already exists"}
                    )
                    continue

                card_data = json.loads(zf.read(card_arc))
                tmp = dst_card.with_suffix(".tmp")
                tmp.write_text(
                    json.dumps(card_data, indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
                tmp.replace(dst_card)

                # --- Transcript ---
                t_arc = entry.get("transcript_arc")
                if t_arc and t_arc in zf.namelist():
                    cli_id = entry["cli_session_id"]
                    # Transcripts are shared; keep existing ones
                    existing = find_transcript(cli_id, transcript_root)
                    if not existing:
                        transcript_root.mkdir(parents=True, exist_ok=True)
                        t_dst = transcript_root / f"{cli_id}.jsonl"
                        with zf.open(t_arc) as src_f, open(t_dst, "wb") as dst_f:
                            shutil.copyfileobj(src_f, dst_f)

                results.append({"title": title, "status": "ok", "path": str(dst_card)})

            except Exception as exc:
                results.append({"title": title, "status": "error", "reason": str(exc)})

    return results

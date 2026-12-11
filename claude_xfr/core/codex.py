"""Codex CLI ↔ Claude Code session conversion.

Codex CLI (OpenAI) stores sessions under ~/.codex/history/ as JSON files.
Each file is a JSON object with messages in OpenAI chat-completion format.

Claude Code stores sessions as:
  - card:       <cards_root>/<account>/<org>/local_<uuid>.json
  - transcript: ~/.claude/projects/<encoded_cwd>/<cli_session_id>.jsonl
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------------------
# Path detection
# ---------------------------------------------------------------------------

import platform
import os


def find_codex_history_dirs() -> list[Path]:
    """Return candidate directories where Codex CLI stores session history."""
    candidates: list[Path] = []
    home = Path.home()
    system = platform.system()

    # Codex CLI official: ~/.codex/history/
    candidates.append(home / ".codex" / "history")

    if system == "Windows":
        appdata = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
        candidates.append(appdata / "codex" / "history")
        localappdata = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
        candidates.append(localappdata / "codex" / "history")
    elif system == "Darwin":
        candidates.append(home / "Library" / "Application Support" / "codex" / "history")
    else:
        xdg_data = Path(os.environ.get("XDG_DATA_HOME", home / ".local" / "share"))
        candidates.append(xdg_data / "codex" / "history")

    return [p for p in candidates if p.is_dir()]


def find_codex_sessions() -> list[dict]:
    """Discover Codex CLI sessions from known history directories."""
    sessions = []
    for history_dir in find_codex_history_dirs():
        for f in sorted(history_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            if f.suffix in (".json", ".jsonl"):
                parsed = _parse_codex_file(f)
                if parsed:
                    sessions.append(parsed)
    return sessions


def _parse_codex_file(path: Path) -> Optional[dict]:
    """Parse a single Codex history file."""
    try:
        content = path.read_text(encoding="utf-8-sig", errors="replace")
        # Could be JSON object or JSONL
        if content.strip().startswith("[") or content.strip().startswith("{"):
            data = json.loads(content)
        else:
            # JSONL: each line is a turn
            data = [json.loads(line) for line in content.splitlines() if line.strip()]

        messages = _extract_messages(data)
        if not messages:
            return None

        # Derive title from first user message
        first_user = next(
            (m["content"] for m in messages if m.get("role") == "user" and m.get("content")), None
        )
        title = (first_user or path.stem)[:60]
        stat = path.stat()
        return {
            "path": path,
            "title": title,
            "messages": messages,
            "message_count": len(messages),
            "created_at": datetime.fromtimestamp(stat.st_ctime, tz=timezone.utc).isoformat(),
            "last_activity_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
            "cwd": "",
        }
    except Exception:
        return None


def _extract_messages(data) -> list[dict]:
    """Normalize various Codex JSON shapes into a list of {role, content} dicts."""
    if isinstance(data, list):
        # List of messages directly, or list of turn objects
        msgs = []
        for item in data:
            if isinstance(item, dict):
                if "role" in item and "content" in item:
                    msgs.append({"role": item["role"], "content": _str_content(item["content"])})
                elif "messages" in item:
                    for m in item["messages"]:
                        if isinstance(m, dict) and "role" in m:
                            msgs.append({"role": m["role"], "content": _str_content(m.get("content", ""))})
        return msgs
    if isinstance(data, dict):
        # Could be {messages: [...]} or {history: [...]}
        for key in ("messages", "history", "conversation"):
            if key in data and isinstance(data[key], list):
                return _extract_messages(data[key])
    return []


def _str_content(content) -> str:
    """Convert OpenAI content (string or list of parts) to plain string."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict):
                parts.append(part.get("text", ""))
            elif isinstance(part, str):
                parts.append(part)
        return "\n".join(p for p in parts if p)
    return str(content) if content else ""


# ---------------------------------------------------------------------------
# Conversion: Codex → Claude Code
# ---------------------------------------------------------------------------

def codex_to_claude(
    codex_session: dict,
    dest_root: Path,
    dest_account: str,
    dest_org: str,
    transcript_root: Path,
) -> dict:
    """Convert a Codex session to Claude Code card + transcript files.

    Returns a dict: {status, card_path, transcript_path, error?}
    """
    try:
        cli_session_id = str(uuid.uuid4())
        session_id = f"local_{uuid.uuid4()}"
        messages = codex_session["messages"]
        title = codex_session["title"]
        cwd = codex_session.get("cwd", "")

        # Write transcript (.jsonl) — Claude Code format
        transcript_path = _write_claude_transcript(
            cli_session_id, messages, transcript_root, cwd
        )

        # Write session card
        card_dir = dest_root / dest_account / dest_org
        card_dir.mkdir(parents=True, exist_ok=True)
        card_path = card_dir / f"{session_id}.json"

        now_ms = int(datetime.now(tz=timezone.utc).timestamp() * 1000)
        card_data = {
            "sessionId": session_id,
            "cliSessionId": cli_session_id,
            "title": title,
            "cwd": cwd,
            "createdAt": now_ms,
            "lastActivityAt": now_ms,
            "isArchived": False,
            "_importedFrom": "codex",
        }
        card_path.write_text(json.dumps(card_data, indent=2), encoding="utf-8")

        return {
            "status": "ok",
            "card_path": card_path,
            "transcript_path": transcript_path,
            "title": title,
        }
    except Exception as exc:
        return {"status": "error", "error": str(exc), "title": codex_session.get("title", "?")}


def _write_claude_transcript(
    cli_session_id: str,
    messages: list[dict],
    transcript_root: Path,
    cwd: str,
) -> Path:
    """Write messages as a Claude Code .jsonl transcript file."""
    # Claude Code transcripts live in a subdir keyed by encoded cwd
    if cwd:
        encoded = _encode_path_to_dirname(cwd)
        subdir = transcript_root / encoded
    else:
        subdir = transcript_root / "_codex_imports"
    subdir.mkdir(parents=True, exist_ok=True)
    path = subdir / f"{cli_session_id}.jsonl"

    lines = []
    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content", "")

        if role == "system":
            # Encode system prompt as summary entry
            entry = {
                "type": "summary",
                "summary": content,
                "leafUuid": str(uuid.uuid4()),
            }
        elif role == "user":
            entry = {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": [{"type": "text", "text": content}],
                },
                "uuid": str(uuid.uuid4()),
                "timestamp": datetime.now(tz=timezone.utc).isoformat(),
            }
        else:  # assistant / tool
            entry = {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": content}],
                },
                "uuid": str(uuid.uuid4()),
                "timestamp": datetime.now(tz=timezone.utc).isoformat(),
            }
        lines.append(json.dumps(entry, ensure_ascii=False))

    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _encode_path_to_dirname(cwd: str) -> str:
    """Approximate Claude's project directory encoding for a cwd path."""
    # Claude encodes the cwd as a URL-like string; we approximate with
    # a simple slug for imported sessions
    slug = cwd.replace("\\", "/").replace(":", "").replace("/", "-").strip("-")
    return slug[:60] or "_root"


# ---------------------------------------------------------------------------
# Conversion: Claude Code → Codex format
# ---------------------------------------------------------------------------

def claude_to_codex(session, transcript_root: Path) -> Optional[dict]:
    """Convert a Claude Code session to Codex CLI JSON format.

    Returns the Codex-format dict (suitable for JSON export), or None.
    """
    from .session import find_transcript

    transcript_path = find_transcript(session.cli_session_id, transcript_root)
    if not transcript_path:
        return None

    messages = _read_claude_transcript(transcript_path)
    if not messages:
        return None

    return {
        "id": session.cli_session_id,
        "title": session.title,
        "created_at": session.created_at.isoformat() if session.created_at else None,
        "updated_at": session.last_activity_at.isoformat() if session.last_activity_at else None,
        "cwd": session.cwd,
        "messages": messages,
        "_exportedFrom": "claude-xfr",
    }


def _read_claude_transcript(path: Path) -> list[dict]:
    """Read a Claude Code .jsonl and return OpenAI-style messages."""
    messages = []
    try:
        for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue

            entry_type = entry.get("type")
            msg = entry.get("message", {})
            role = msg.get("role")

            if entry_type == "summary":
                messages.append({"role": "system", "content": entry.get("summary", "")})
            elif role == "user":
                content = _extract_claude_text(msg.get("content", ""))
                if content:
                    messages.append({"role": "user", "content": content})
            elif role == "assistant":
                content = _extract_claude_text(msg.get("content", ""))
                if content:
                    messages.append({"role": "assistant", "content": content})
    except Exception:
        pass
    return messages


def _extract_claude_text(content) -> str:
    """Pull text from Claude's content blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
        return "\n".join(p for p in parts if p)
    return ""


# ---------------------------------------------------------------------------
# Bulk helpers
# ---------------------------------------------------------------------------

def import_codex_sessions(
    codex_sessions: list[dict],
    dest_root: Path,
    dest_account: str,
    dest_org: str,
    transcript_root: Path,
    progress_cb=None,
) -> list[dict]:
    results = []
    for i, cs in enumerate(codex_sessions):
        if progress_cb:
            progress_cb(cs.get("title", "?"), i + 1, len(codex_sessions))
        result = codex_to_claude(cs, dest_root, dest_account, dest_org, transcript_root)
        results.append(result)
    return results


def export_claude_to_codex(
    sessions,
    transcript_root: Path,
    out_dir: Path,
    progress_cb=None,
) -> list[dict]:
    """Export Claude Code sessions as Codex-format JSON files in out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    total = len(sessions)
    for i, session in enumerate(sessions):
        if progress_cb:
            progress_cb(session.title, i + 1, total)
        codex_data = claude_to_codex(session, transcript_root)
        if codex_data is None:
            results.append({"status": "skipped", "title": session.title, "reason": "no transcript"})
            continue
        out_path = out_dir / f"{session.cli_session_id}.json"
        out_path.write_text(json.dumps(codex_data, indent=2, ensure_ascii=False), encoding="utf-8")
        results.append({"status": "ok", "title": session.title, "path": str(out_path)})
    return results

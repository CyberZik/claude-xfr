"""Codex desktop app (OpenAI) ↔ Claude Code session conversion.

Codex desktop app (Windows MSIX: OpenAI.Codex_*, formerly ChatGPT) stores
sessions locally under ~/.codex/:

  ~/.codex/session_index.jsonl                        ← index (id, thread_name, updated_at)
  ~/.codex/thread_history_1.sqlite                    ← message content (thread_items table)
  ~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl.zst    ← full rollout files (compressed)
  ~/.codex/archived_sessions/rollout-*.jsonl.zst      ← archived sessions

Message types in thread_items.item_json:
  userMessage   → {type, id, clientId, content: [{type:"text", text:"..."}]}
  agentMessage  → {type, id, text, phase, ...}
  commandExecution / fileChange / mcpToolCall / reasoning / ...  (tool activity)
"""
from __future__ import annotations

import json
import platform
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


# ── Path detection ────────────────────────────────────────────────────────────

def find_codex_dirs() -> list[Path]:
    """Return existing ~/.codex directories (Windows/macOS/Linux)."""
    home = Path.home()
    candidates = [home / ".codex"]
    return [p for p in candidates if p.is_dir()]


def _session_db(codex_dir: Path) -> Optional[Path]:
    """Return the first thread_history_*.sqlite found, preferring higher numbers."""
    hits = sorted(codex_dir.glob("thread_history_*.sqlite"), reverse=True)
    return hits[0] if hits else None


# ── Session discovery ─────────────────────────────────────────────────────────

def find_codex_sessions() -> list[dict]:
    """Return all Codex desktop sessions as dicts with messages pre-loaded."""
    results = []
    for codex_dir in find_codex_dirs():
        index_file = codex_dir / "session_index.jsonl"
        db_path = _session_db(codex_dir)

        # Build index: thread_id → {thread_name, updated_at}
        index: dict[str, dict] = {}
        if index_file.exists():
            for line in index_file.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                    tid = entry.get("id", "")
                    if tid:
                        index[tid] = entry
                except json.JSONDecodeError:
                    pass

        # Load messages from SQLite
        messages_by_thread: dict[str, list[dict]] = {}
        timestamps_by_thread: dict[str, int] = {}
        if db_path and db_path.exists():
            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    "SELECT thread_id, item_type, item_json, created_at_ms "
                    "FROM thread_items ORDER BY thread_id, rollout_ordinal"
                ).fetchall()
                for row in rows:
                    tid = row["thread_id"]
                    if tid not in messages_by_thread:
                        messages_by_thread[tid] = []
                    msg = _item_to_message(row["item_type"], row["item_json"])
                    if msg:
                        messages_by_thread[tid].append(msg)
                    ts = row["created_at_ms"]
                    if ts and (tid not in timestamps_by_thread or ts > timestamps_by_thread[tid]):
                        timestamps_by_thread[tid] = ts
            finally:
                conn.close()

        # Also scan session files for threads not in SQLite
        for sessions_root in [codex_dir / "sessions", codex_dir / "archived_sessions"]:
            if sessions_root.is_dir():
                for zst_file in sorted(sessions_root.rglob("rollout-*.jsonl.zst")):
                    tid = _thread_id_from_filename(zst_file.name)
                    if tid and tid not in messages_by_thread:
                        msgs, ts = _read_zst_session(zst_file)
                        if msgs:
                            messages_by_thread[tid] = msgs
                        if ts:
                            timestamps_by_thread[tid] = ts
                        # Add to index if missing
                        if tid not in index:
                            index[tid] = {"id": tid, "thread_name": tid[:8] + "…"}

        # Merge everything into session dicts
        all_thread_ids = set(index.keys()) | set(messages_by_thread.keys())
        for tid in all_thread_ids:
            meta = index.get(tid, {"id": tid, "thread_name": "(untitled)"})
            msgs = messages_by_thread.get(tid, [])
            ts_ms = timestamps_by_thread.get(tid)

            updated_at = meta.get("updated_at")
            if not updated_at and ts_ms:
                updated_at = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).isoformat()

            first_user = next(
                (m["content"] for m in msgs if m.get("role") == "user" and m.get("content")), None
            )
            title = meta.get("thread_name") or (first_user[:60] if first_user else tid[:8])

            results.append({
                "id": tid,
                "title": title,
                "messages": msgs,
                "message_count": len(msgs),
                "updated_at": updated_at or "",
                "created_at": updated_at or "",
                "cwd": "",
                "source": "codex-desktop",
            })

    # Sort newest first
    results.sort(key=lambda s: s.get("updated_at") or "", reverse=True)
    return results


def _item_to_message(item_type: str, item_json: str) -> Optional[dict]:
    """Convert a Codex thread_item to an OpenAI-style {role, content} message."""
    try:
        item = json.loads(item_json)
    except (json.JSONDecodeError, TypeError):
        return None

    if item_type == "userMessage":
        content = _extract_user_text(item.get("content", ""))
        if content:
            return {"role": "user", "content": content}

    elif item_type == "agentMessage":
        text = item.get("text", "")
        if text:
            return {"role": "assistant", "content": text}

    elif item_type == "reasoning":
        text = item.get("text", "") or item.get("summary", "")
        if text:
            return {"role": "assistant", "content": f"[reasoning] {text}"}

    elif item_type in ("commandExecution", "mcpToolCall", "dynamicToolCall"):
        cmd = item.get("command") or item.get("name") or item_type
        output = item.get("output") or item.get("result") or ""
        if cmd:
            body = f"[tool:{cmd}]"
            if output:
                body += f"\n{str(output)[:500]}"
            return {"role": "tool", "content": body}

    elif item_type == "fileChange":
        path = item.get("path") or ""
        change = item.get("changeType") or item.get("type") or "changed"
        if path:
            return {"role": "tool", "content": f"[fileChange:{change}] {path}"}

    elif item_type == "webSearch":
        query = item.get("query") or ""
        return {"role": "tool", "content": f"[webSearch] {query}"}

    elif item_type == "imageGeneration":
        prompt = item.get("prompt") or ""
        return {"role": "tool", "content": f"[imageGeneration] {prompt}"}

    return None


def _extract_user_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text":
                    parts.append(block.get("text", ""))
                elif "text" in block:
                    parts.append(block["text"])
        return "\n".join(p for p in parts if p)
    return ""


def _thread_id_from_filename(name: str) -> Optional[str]:
    """Extract thread UUID from rollout-<date>-<uuid>.jsonl.zst."""
    # filename: rollout-2026-04-27T15-11-44-019dce50-f314-7bc3-b1b7-24aac7dfccaf.jsonl.zst
    # The UUID is the last 36 chars before .jsonl.zst
    base = name.replace(".jsonl.zst", "")
    # Try last segment after final hyphen groups that look like a UUID
    parts = base.split("-")
    if len(parts) >= 5:
        # UUID is 8-4-4-4-12 hex chars
        candidate = "-".join(parts[-5:])
        if len(candidate) == 36:
            return candidate
    return None


def _read_zst_session(path: Path) -> tuple[list[dict], Optional[int]]:
    """Read a .jsonl.zst file, returning (messages, last_ts_ms). Requires zstandard."""
    try:
        import zstandard as zstd  # type: ignore
    except ImportError:
        return [], None

    messages: list[dict] = []
    last_ts: Optional[int] = None
    try:
        dctx = zstd.ZstdDecompressor()
        with open(path, "rb") as fh:
            data = dctx.decompress(fh.read())
        for line in data.decode("utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            item_type = entry.get("type", "")
            msg = _item_to_message(item_type, json.dumps(entry))
            if msg:
                messages.append(msg)
            ts = entry.get("created_at_ms")
            if ts and (last_ts is None or ts > last_ts):
                last_ts = ts
    except Exception:
        pass
    return messages, last_ts


# ── Conversion: Codex → Claude Code ──────────────────────────────────────────

def codex_to_claude(
    codex_session: dict,
    dest_root: Path,
    dest_account: str,
    dest_org: str,
    transcript_root: Path,
) -> dict:
    """Convert one Codex session to Claude Code card + transcript.

    Returns {status, card_path, transcript_path, title, error?}
    """
    try:
        cli_session_id = str(uuid.uuid4())
        session_id = f"local_{uuid.uuid4()}"
        messages = codex_session.get("messages", [])
        title = codex_session.get("title", "(untitled)")
        cwd = codex_session.get("cwd", "")

        transcript_path = _write_claude_transcript(cli_session_id, messages, transcript_root, cwd)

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
            "_importedFrom": "codex-desktop",
            "_codexThreadId": codex_session.get("id", ""),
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
    if cwd:
        encoded = cwd.replace("\\", "/").replace(":", "").replace("/", "-").strip("-")[:60]
        subdir = transcript_root / encoded
    else:
        subdir = transcript_root / "_codex_imports"
    subdir.mkdir(parents=True, exist_ok=True)
    path = subdir / f"{cli_session_id}.jsonl"

    lines = []
    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content", "")

        if role == "user":
            entry = {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": [{"type": "text", "text": content}],
                },
                "uuid": str(uuid.uuid4()),
                "timestamp": datetime.now(tz=timezone.utc).isoformat(),
            }
        elif role == "assistant":
            entry = {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": content}],
                },
                "uuid": str(uuid.uuid4()),
                "timestamp": datetime.now(tz=timezone.utc).isoformat(),
            }
        else:  # tool
            entry = {
                "type": "tool_result",
                "content": content,
                "uuid": str(uuid.uuid4()),
                "timestamp": datetime.now(tz=timezone.utc).isoformat(),
            }
        lines.append(json.dumps(entry, ensure_ascii=False))

    path.write_text("\n".join(lines), encoding="utf-8")
    return path


# ── Conversion: Claude Code → Codex format ───────────────────────────────────

def claude_to_codex(session, transcript_root: Path) -> Optional[dict]:
    """Convert a Claude Code session to Codex JSON format for export."""
    from .session import find_transcript

    transcript_path = find_transcript(session.cli_session_id, transcript_root)
    if not transcript_path:
        return None

    messages = _read_claude_transcript(transcript_path)
    if not messages:
        return None

    return {
        "id": session.cli_session_id,
        "thread_name": session.title,
        "created_at": session.created_at.isoformat() if session.created_at else None,
        "updated_at": session.last_activity_at.isoformat() if session.last_activity_at else None,
        "cwd": session.cwd,
        "messages": messages,
        "_exportedFrom": "claude-xfr",
        "_source": "claude-code",
    }


def _read_claude_transcript(path: Path) -> list[dict]:
    """Read a Claude Code .jsonl and return Codex-style messages."""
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
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
        return "\n".join(p for p in parts if p)
    return ""


# ── Bulk helpers ──────────────────────────────────────────────────────────────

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
    for i, session in enumerate(sessions):
        if progress_cb:
            progress_cb(session.title, i + 1, len(sessions))
        codex_data = claude_to_codex(session, transcript_root)
        if codex_data is None:
            results.append({"status": "skipped", "title": session.title, "reason": "no transcript"})
            continue
        out_path = out_dir / f"{session.cli_session_id}.json"
        out_path.write_text(json.dumps(codex_data, indent=2, ensure_ascii=False), encoding="utf-8")
        results.append({"status": "ok", "title": session.title, "path": str(out_path)})
    return results


# ── Write: Claude Code → Codex SQLite ────────────────────────────────────────

def write_claude_to_codex_db(
    claude_session,
    transcript_root: Path,
    codex_dir: Path,
) -> dict:
    """Insert a Claude Code session into Codex's local SQLite database.

    Creates rows in thread_items / thread_turns / thread_history_projection_state
    and appends an entry to session_index.jsonl so it appears in Codex UI.
    """
    from .session import find_transcript

    db_path = _session_db(codex_dir)
    if not db_path or not db_path.exists():
        return {"status": "error", "error": "Codex database not found", "title": getattr(claude_session, "title", "?")}

    transcript_path = find_transcript(claude_session.cli_session_id, transcript_root)
    if not transcript_path:
        return {"status": "skipped", "error": "no transcript", "title": claude_session.title}

    messages = _read_claude_transcript(transcript_path)
    if not messages:
        return {"status": "skipped", "error": "empty transcript", "title": claude_session.title}

    thread_id = str(uuid.uuid4())
    turn_id = str(uuid.uuid4())
    now_ms = int(datetime.now(tz=timezone.utc).timestamp() * 1000)

    conn = sqlite3.connect(str(db_path))
    try:
        ordinal = 1
        first_user_item_id: Optional[str] = None
        last_agent_item_id: Optional[str] = None

        for i, msg in enumerate(messages):
            item_id = f"claude-xfr-{i + 1}"
            role = msg.get("role", "user")
            content = msg.get("content", "")

            if role == "user":
                item_type = "userMessage"
                item_json = json.dumps({
                    "type": "userMessage",
                    "id": item_id,
                    "clientId": None,
                    "content": [{"type": "text", "text": content, "text_elements": []}],
                })
                if first_user_item_id is None:
                    first_user_item_id = item_id
            elif role == "assistant":
                item_type = "agentMessage"
                item_json = json.dumps({
                    "type": "agentMessage",
                    "id": item_id,
                    "text": content,
                    "phase": "final",
                    "memoryCitation": None,
                    "delivery": None,
                    "questions": None,
                })
                last_agent_item_id = item_id
            else:
                item_type = "commandExecution"
                item_json = json.dumps({
                    "type": "commandExecution",
                    "id": item_id,
                    "command": content,
                    "source": "agent",
                    "status": "completed",
                })

            conn.execute(
                "INSERT OR IGNORE INTO thread_items "
                "(thread_id, turn_id, item_id, rollout_ordinal, created_at_ms, "
                " item_json, item_type, updated_at_ordinal) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [thread_id, turn_id, item_id, ordinal, now_ms, item_json, item_type, ordinal],
            )
            ordinal += 1

        conn.execute(
            "INSERT OR IGNORE INTO thread_turns "
            "(thread_id, turn_id, rollout_ordinal, status, completed_at, "
            " first_user_item_id, final_agent_item_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [thread_id, turn_id, 1, "completed", now_ms // 1000,
             first_user_item_id, last_agent_item_id],
        )
        conn.execute(
            "INSERT OR IGNORE INTO thread_history_projection_state "
            "(thread_id, next_rollout_byte_offset, next_rollout_ordinal) "
            "VALUES (?, ?, ?)",
            [thread_id, 0, ordinal],
        )
        conn.commit()
    finally:
        conn.close()

    # Append to session_index.jsonl
    index_path = codex_dir / "session_index.jsonl"
    entry = {
        "id": thread_id,
        "thread_name": claude_session.title or "(imported from Claude)",
        "updated_at": datetime.now(tz=timezone.utc).isoformat(),
    }
    with open(index_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")

    return {
        "status": "ok",
        "thread_id": thread_id,
        "title": claude_session.title,
        "message_count": len(messages),
    }


def export_codex_sessions_zip(sessions: list[dict], zip_path: Path) -> None:
    """Write selected Codex sessions as a portable ZIP for cross-PC transfer.

    Each session becomes a <thread_id>.json file. The JSON includes messages
    so it can be imported into Claude (via codex_to_claude) on another machine.
    """
    import zipfile

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for s in sessions:
            # Strip the in-memory messages list to keep file size reasonable
            # but keep everything needed for re-import
            exportable = {k: v for k, v in s.items() if k != "messages"}
            exportable["messages"] = s.get("messages", [])
            tid = s.get("id", str(uuid.uuid4()))
            zf.writestr(f"{tid}.json", json.dumps(exportable, indent=2, ensure_ascii=False))


def write_claude_sessions_to_codex(
    sessions,
    transcript_root: Path,
    codex_dir: Path,
    progress_cb=None,
) -> list[dict]:
    """Write multiple Claude Code sessions into Codex desktop SQLite."""
    results = []
    for i, session in enumerate(sessions):
        if progress_cb:
            progress_cb(session.title, i + 1, len(sessions))
        result = write_claude_to_codex_db(session, transcript_root, codex_dir)
        results.append(result)
    return results


# Keep old alias for compatibility
def find_codex_history_dirs() -> list[Path]:
    return find_codex_dirs()

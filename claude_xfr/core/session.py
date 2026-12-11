"""Session card discovery and representation.

A "session card" is the small local_<uuid>.json file inside:
  <cards_root>/<account_uuid>/<org_uuid>/local_<uuid>.json

It is a pointer to a transcript: ~/.claude/projects/**/<cli_session_id>.jsonl
Transcripts are NEVER moved; only cards are transferred between accounts.
"""
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

CARD_RE = re.compile(r"^local_[0-9a-fA-F\-]{36}\.json$", re.IGNORECASE)
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$", re.IGNORECASE)


@dataclass
class Session:
    path: Path
    session_id: str           # filename stem: local_<uuid>
    cli_session_id: str       # references ~/.claude/projects/**/<id>.jsonl
    title: str
    cwd: str
    created_at: Optional[datetime]
    last_activity_at: Optional[datetime]
    is_archived: bool
    parent_session_id: Optional[str]  # forkedFromSessionId
    scheduled_task_id: Optional[str]  # blocks transfer if set
    notify_session_id: Optional[str]  # blocks transfer if set
    raw: dict = field(repr=False, default_factory=dict)
    _sha256: Optional[str] = field(default=None, repr=False, compare=False)

    @property
    def is_transferable(self) -> bool:
        """Sessions with active scheduled tasks can't be safely transferred."""
        return not self.scheduled_task_id and not self.notify_session_id

    @property
    def account_uuid(self) -> str:
        """Account UUID: <root>/<account>/<org>/local_*.json"""
        return self.path.parent.parent.name

    @property
    def org_uuid(self) -> str:
        return self.path.parent.name

    @property
    def cards_root(self) -> Path:
        return self.path.parent.parent.parent

    def get_sha256(self) -> str:
        from .safety import sha256_file
        if self._sha256 is None:
            object.__setattr__(self, "_sha256", sha256_file(self.path))
        return self._sha256

    def to_dict(self) -> dict:
        return {
            "session_id": self.session_id,
            "cli_session_id": self.cli_session_id,
            "title": self.title,
            "cwd": self.cwd,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "last_activity_at": self.last_activity_at.isoformat() if self.last_activity_at else None,
            "is_archived": self.is_archived,
            "parent_session_id": self.parent_session_id,
            "scheduled_task_id": self.scheduled_task_id,
            "notify_session_id": self.notify_session_id,
            "is_transferable": self.is_transferable,
            "account_uuid": self.account_uuid,
            "org_uuid": self.org_uuid,
            "path": str(self.path),
        }


def _parse_ts(value) -> Optional[datetime]:
    if value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            # Unix milliseconds
            return datetime.fromtimestamp(value / 1000)
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except Exception:
        return None


def parse_card(path: Path) -> Optional[Session]:
    """Parse a session card JSON file. Returns None if the file is invalid."""
    if path.is_symlink():
        return None

    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except Exception:
        return None

    if not isinstance(data, dict):
        return None

    cli_id = data.get("cliSessionId", "")
    if not cli_id:
        return None

    # sessionId in the file must match the filename stem
    sid = data.get("sessionId") or path.stem
    if sid != path.stem:
        sid = path.stem  # trust the filename; card may have been renamed

    title = (data.get("title") or "(untitled)")[:250]
    cwd = (data.get("cwd") or data.get("originCwd") or "")[:1000]

    # Check scheduled-tasks registry file for this session
    sched_in_registry = _session_in_scheduled_tasks(path, sid, cli_id)

    return Session(
        path=path,
        session_id=sid,
        cli_session_id=cli_id,
        title=title,
        cwd=cwd,
        created_at=_parse_ts(data.get("createdAt")),
        last_activity_at=_parse_ts(data.get("lastActivityAt")) or _mtime_dt(path),
        is_archived=bool(data.get("isArchived", False)),
        parent_session_id=data.get("forkedFromSessionId"),
        scheduled_task_id=data.get("scheduledTaskId") or (sid if sched_in_registry else None),
        notify_session_id=data.get("notifySessionId"),
        raw=data,
    )


def _mtime_dt(path: Path) -> Optional[datetime]:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime)
    except Exception:
        return None


def _session_in_scheduled_tasks(card_path: Path, session_id: str, cli_session_id: str) -> bool:
    """Return True if this session appears in the sibling scheduled-tasks.json."""
    st_file = card_path.parent / "scheduled-tasks.json"
    if not st_file.exists():
        return False
    try:
        text = st_file.read_text(encoding="utf-8-sig", errors="replace")
        return session_id in text or cli_session_id in text
    except Exception:
        return False


def discover_sessions(cards_root: Path) -> list[Session]:
    """Discover all valid session cards under a cards root directory."""
    if not cards_root.is_dir() or cards_root.is_symlink():
        return []
    sessions: list[Session] = []
    for card_path in sorted(cards_root.rglob("local_*.json")):
        if card_path.is_symlink():
            continue
        if CARD_RE.match(card_path.name):
            session = parse_card(card_path)
            if session is not None:
                sessions.append(session)
    # Sort newest-first by last_activity_at
    sessions.sort(
        key=lambda s: s.last_activity_at or datetime.min,
        reverse=True,
    )
    return sessions


def list_accounts(cards_root: Path) -> list[dict]:
    """List account UUIDs found directly under a cards root.

    Each account includes orgs as a list of dicts: {"uuid": str, "session_count": int}.
    """
    accounts: list[dict] = []
    if not cards_root.is_dir():
        return accounts
    for account_dir in sorted(cards_root.iterdir()):
        if account_dir.is_dir() and UUID_RE.match(account_dir.name):
            orgs = []
            for org_dir in sorted(account_dir.iterdir()):
                if org_dir.is_dir() and UUID_RE.match(org_dir.name):
                    org_count = sum(
                        1 for f in org_dir.glob("local_*.json") if CARD_RE.match(f.name)
                    )
                    orgs.append({"uuid": org_dir.name, "session_count": org_count})
            session_count = sum(o["session_count"] for o in orgs)
            accounts.append(
                {
                    "uuid": account_dir.name,
                    "path": str(account_dir),
                    "orgs": orgs,
                    "session_count": session_count,
                }
            )
    return accounts


def read_current_account(claude_json: Path) -> Optional[str]:
    """Read the current account UUID from ~/.claude.json."""
    try:
        with open(claude_json, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        if isinstance(data.get("oauthAccount"), dict):
            return data["oauthAccount"].get("accountUuid")
        return data.get("accountUuid")
    except Exception:
        return None


def find_transcript(cli_session_id: str, transcript_root: Path) -> Optional[Path]:
    """Locate the .jsonl transcript for a given CLI session ID.

    Claude stores transcripts at ~/.claude/projects/<encoded_cwd>/<cli_id>.jsonl.
    We use a two-level glob (not rglob) matching the actual layout.
    """
    if not transcript_root.is_dir():
        return None
    # Two-level: <root>/<project_dir>/<cli_session_id>.jsonl
    for match in transcript_root.glob(f"*/{cli_session_id}.jsonl"):
        if not match.is_symlink():
            return match
    # Fallback: direct at root level (some versions)
    direct = transcript_root / f"{cli_session_id}.jsonl"
    if direct.exists() and not direct.is_symlink():
        return direct
    return None

"""Cross-platform Claude session path detection.

Storage layout (all platforms):
  <cards_root>/<account_uuid>/<org_uuid>/local_<uuid>.json   ← session cards
  ~/.claude/projects/<encoded_path>/<cli_session_id>.jsonl   ← transcripts (shared)
  ~/.claude.json                                              ← active account info
"""
import os
import platform
from pathlib import Path

PLATFORM = platform.system()  # 'Windows', 'Darwin', 'Linux'


def get_transcript_root() -> Path:
    """~/.claude/projects/ — shared across all accounts on all platforms."""
    return Path.home() / ".claude" / "projects"


def get_account_json() -> Path:
    """~/.claude.json — active account info."""
    return Path.home() / ".claude.json"


def find_cards_roots() -> list[Path]:
    """Find all Claude session-cards directories for the current platform.

    Returns a list of roots; each root contains <account>/<org>/local_*.json.
    Multiple roots can exist on Windows (Win32 + MSIX installations).
    """
    roots: list[Path] = []

    if PLATFORM == "Windows":
        local = Path(os.environ.get("LOCALAPPDATA", ""))
        appdata = Path(os.environ.get("APPDATA", ""))
        seen: set[str] = set()

        def _add(p: Path) -> None:
            if p.is_dir() and not p.is_symlink():
                key = str(p.resolve()).lower()
                if key not in seen:
                    seen.add(key)
                    roots.append(p)

        # Newer MSIX: %LOCALAPPDATA%\Claude-Data\claude_*\claude-code-sessions
        if local.is_dir():
            for p in sorted(local.glob("Claude-Data/claude_*/claude-code-sessions")):
                _add(p)

        # Older MSIX: %LOCALAPPDATA%\Packages\Claude_*\LocalCache\Roaming\Claude\claude-code-sessions
        if local.is_dir():
            for p in sorted(
                local.glob(
                    "Packages/Claude_*/LocalCache/Roaming/Claude/claude-code-sessions"
                )
            ):
                _add(p)

        # Win32: %APPDATA%\Claude\claude-code-sessions (appended last)
        _add(appdata / "Claude" / "claude-code-sessions")

    elif PLATFORM == "Darwin":
        mac_root = (
            Path.home()
            / "Library"
            / "Application Support"
            / "Claude"
            / "claude-code-sessions"
        )
        if mac_root.is_dir():
            roots.append(mac_root)

    else:  # Linux and other POSIX
        # Standard XDG config
        xdg_config = Path(
            os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))
        )
        linux_root = xdg_config / "Claude" / "claude-code-sessions"
        if linux_root.is_dir():
            roots.append(linux_root)

        # Snap package: ~/snap/claude/current/.config/...
        snap_root = (
            Path.home()
            / "snap"
            / "claude"
            / "current"
            / ".config"
            / "Claude"
            / "claude-code-sessions"
        )
        if snap_root.is_dir() and snap_root not in roots:
            roots.append(snap_root)

    return roots


def get_jobs_dir() -> Path:
    """Directory to store operation manifests and undo data."""
    if PLATFORM == "Windows":
        local = Path(
            os.environ.get(
                "LOCALAPPDATA", str(Path.home() / "AppData" / "Local")
            )
        )
        return local / "ClaudeXFR" / "jobs"
    elif PLATFORM == "Darwin":
        return (
            Path.home()
            / "Library"
            / "Application Support"
            / "claude-xfr"
            / "jobs"
        )
    else:
        return Path.home() / ".local" / "share" / "claude-xfr" / "jobs"


def platform_label() -> str:
    labels = {"Windows": "Windows", "Darwin": "macOS", "Linux": "Linux"}
    return labels.get(PLATFORM, PLATFORM)

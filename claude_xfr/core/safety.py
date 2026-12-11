"""Process detection and file integrity utilities."""
import hashlib
import platform
import subprocess
from pathlib import Path

PLATFORM = platform.system()


def is_claude_running() -> bool:
    """Return True if Claude Desktop is currently running.

    Claude rewrites session cards on exit, so it must be closed before
    any card operations to avoid data corruption.
    """
    try:
        if PLATFORM == "Windows":
            result = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq Claude.exe", "/NH"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            return "Claude.exe" in result.stdout
        elif PLATFORM == "Darwin":
            result = subprocess.run(
                ["pgrep", "-x", "Claude"],
                capture_output=True,
                timeout=5,
            )
            return result.returncode == 0
        else:  # Linux
            # Try both capitalized and lowercase
            for name in ("Claude", "claude-desktop"):
                result = subprocess.run(
                    ["pgrep", "-x", name],
                    capture_output=True,
                    timeout=5,
                )
                if result.returncode == 0:
                    return True
            return False
    except Exception:
        return False


def sha256_file(path: Path) -> str:
    """Compute the SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def verify_copy(src: Path, dst: Path) -> bool:
    """Return True if src and dst have identical content (SHA-256 match)."""
    return sha256_file(src) == sha256_file(dst)

```
 ██████╗██╗      █████╗ ██╗   ██╗██████╗ ███████╗   ██╗  ██╗███████╗██████╗
██╔════╝██║     ██╔══██╗██║   ██║██╔══██╗██╔════╝   ╚██╗██╔╝██╔════╝██╔══██╗
██║     ██║     ███████║██║   ██║██║  ██║█████╗      ╚███╔╝ █████╗  ██████╔╝
██║     ██║     ██╔══██║██║   ██║██║  ██║██╔══╝      ██╔██╗ ██╔══╝  ██╔══██╗
╚██████╗███████╗██║  ██║╚██████╔╝██████╔╝███████╗   ██╔╝ ██╗██║     ██║  ██║
 ╚═════╝╚══════╝╚═╝  ╚═╝ ╚═════╝ ╚═════╝ ╚══════╝   ╚═╝  ╚═╝╚═╝     ╚═╝  ╚═╝
                                                                  by cyberzik
```

**Claude XFR** — Copy, move, and migrate Claude Code sessions between accounts or
machines. Works on **Windows**, **macOS**, and **Linux** with a polished TUI or a
browser-based web interface.

---

## Features

| Feature | Description |
|---|---|
| Copy sessions | Duplicate cards to another account (source kept) |
| Move sessions | Transfer cards with backup + SHA-256 verify + undo |
| Export package | Bundle selected sessions (cards + transcripts) into a `.claudexfr.zip` |
| Import package | Restore sessions on any machine from a zip |
| Polished TUI | Textual-powered three-panel interface with ASCII art banner |
| Web interface | Dark-themed SPA served locally — no external services |
| Cross-platform | Windows (Win32 + MSIX), macOS, Linux (XDG + Snap) |
| Safety-first | Claude-running detection, atomic writes, SHA-256 verification |

---

## How Claude stores sessions

Claude Code sessions consist of two parts that live in different locations:

```
~/.claude/projects/<encoded-path>/<cli_session_id>.jsonl   ← transcript (chat history)
<cards_root>/<account_uuid>/<org_uuid>/local_<uuid>.json   ← session card (pointer + metadata)
```

**Only session cards are transferred.** Transcripts are shared across all accounts and
remain in `~/.claude/projects/`. When you move a session to a different account, that
account's Claude Desktop sidebar will show the conversation.

### Cards root locations by platform

| Platform | Cards root |
|---|---|
| Windows — Win32 | `%APPDATA%\Claude\claude-code-sessions\` |
| Windows — MSIX (new) | `%LOCALAPPDATA%\Claude-Data\claude_*\claude-code-sessions\` |
| Windows — MSIX (old) | `%LOCALAPPDATA%\Packages\Claude_*\...\claude-code-sessions\` |
| macOS | `~/Library/Application Support/Claude/claude-code-sessions/` |
| Linux (XDG) | `~/.config/Claude/claude-code-sessions/` |
| Linux (Snap) | `~/snap/claude/current/.config/Claude/claude-code-sessions/` |

---

## Requirements

- Python **3.10 or later**
- Claude Desktop installed (for session storage to exist)

---

## Installation

### From source (recommended)

```bash
git clone https://github.com/cyberzik/claude-xfr.git
cd claude-xfr
pip install -e .
```

### Quick run without installing

```bash
pip install textual click fastapi uvicorn python-multipart
python -m claude_xfr.cli tui
```

---

## Usage

> **Important:** Close Claude Desktop before transferring sessions.
> Claude rewrites session cards on exit, which can corrupt in-progress transfers.

### TUI (default)

```bash
claude-xfr
# or explicitly:
claude-xfr tui
```

The TUI opens a three-panel interface:

```
┌─── SOURCE ACCOUNT ──┬──────── SESSIONS ──────────────────┬── DESTINATION ACCOUNT ──┐
│                     │  ☑ All  ☐ None  ⊙ Archived         │                         │
│  ○ abc12345…        │                                     │  ○ abc12345…            │
│  ● def67890… (you)  │  ☑  My Python project  2024-12-01  │  ● def67890… (you)      │
│  ○ ghi11213…        │  ☑  API integration    2024-11-28  │  ○ ghi11213…            │
│                     │  ☐  Quick test         2024-11-25  │                         │
├─────────────────────┴────────────────────────────────────┴─────────────────────────┤
│  [⬦ COPY]  [⇄ MOVE]  [⬇ EXPORT ZIP]  [⬆ IMPORT ZIP]  [↩ UNDO]      ● Ready      │
└───────────────────────────────────────────────────────────────────────────────────-─┘
```

**Keyboard shortcuts:** `r` refresh · `Space` toggle row · `a` select all · `n` deselect · `q` quit

### Web interface

```bash
claude-xfr web
# opens http://127.0.0.1:8484 automatically

claude-xfr web --port 9000 --no-browser
```

### CLI commands

```bash
# List all sessions
claude-xfr list
claude-xfr list --account abc12345 --json

# Export sessions to zip (for cross-machine transfer)
claude-xfr export --account abc12345
claude-xfr export --account abc12345 --session <id1> --session <id2> -o my_sessions.claudexfr.zip

# Import sessions from zip
claude-xfr import my_sessions.claudexfr.zip --account def67890
```

---

## Cross-machine transfer

To move sessions from Computer A to Computer B:

1. On **Computer A** — open Claude XFR, select sessions, click **Export ZIP**
2. Copy the `.claudexfr.zip` to **Computer B** (USB, cloud drive, etc.)
3. On **Computer B** — open Claude XFR, select destination account, click **Import ZIP**

The zip contains both session cards and conversation transcripts, so the full chat
history is preserved.

---

## Safety guarantees

Every operation follows this contract:

1. **Detect Claude** — warns if Claude Desktop is running (cards can be overwritten on exit)
2. **Atomic write** — destination is written via temp-file → rename (no partial files)
3. **SHA-256 verify** — hash is checked after every copy
4. **Backup before delete** — for `move`, source is backed up before removal
5. **Receipt** — a `receipt.json` is written to `~/.local/share/claude-xfr/jobs/` (Linux/Mac) or `%LOCALAPPDATA%\ClaudeXFR\jobs\` (Windows) for undo

---

## Future scope

- **Codex ↔ Claude Code** migration — import/export between OpenAI Codex and Anthropic Claude Code sessions
- **Cross-system live sync** — transfer directly between two machines over the network
- **Bulk operations** — rename, re-tag, archive sessions in bulk
- **Session search** — full-text search across conversation transcripts

---

## Contributing

Pull requests are welcome. Please open an issue first for significant changes.

```bash
git clone https://github.com/cyberzik/claude-xfr.git
cd claude-xfr
pip install -e ".[dev]"
pytest
```

---

## License

[MIT](LICENSE) — by **cyberzik**

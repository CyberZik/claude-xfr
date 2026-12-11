# Changelog

All notable changes to Claude XFR are documented here.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.0.0/) · [Semantic Versioning](https://semver.org/).

---

## [1.0.0] — 2024-12-11

### Added
- Cross-platform session card discovery (Windows Win32 + MSIX new/old, macOS, Linux/Snap)
- **TUI** — polished Textual interface with ASCII art banner, three-panel layout, real-time session table, `by cyberzik` byline
- **Web UI** — FastAPI backend + single-file dark-themed SPA; auto-opens in browser
- **CLI** — `list`, `export`, `import` sub-commands
- Copy and move operations with SHA-256 integrity verification
- Atomic writes via temp-file → rename (no partial writes)
- Source backup + undo for move operations (`receipt.json`)
- Export to portable `.claudexfr.zip` package (cards + transcripts)
- Import from zip for cross-machine transfers
- Claude Desktop process detection — warns before operations
- Archived session toggle
- Session ordering by last-activity date

### Future scope (planned)
- Codex ↔ Claude Code cross-tool session migration
- Cross-system live sync via export/import on remote machines
- Bulk rename / re-title sessions
- Session search / filter by keyword or project path

---

## [Unreleased]

_No unreleased changes yet._

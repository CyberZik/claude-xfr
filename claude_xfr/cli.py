"""CLI entry point for Claude XFR."""
from __future__ import annotations

import sys

import click

from claude_xfr import __version__


@click.group(
    invoke_without_command=True,
    help="Claude XFR — Copy/move Claude Code sessions between accounts or machines.",
    context_settings={"help_option_names": ["-h", "--help"]},
)
@click.version_option(__version__, "--version", "-V")
@click.pass_context
def cli(ctx: click.Context) -> None:
    if ctx.invoked_subcommand is None:
        # Default to TUI when no sub-command given
        ctx.invoke(tui)


@cli.command()
def tui() -> None:
    """Launch the polished Terminal User Interface (default)."""
    try:
        from claude_xfr.tui.app import ClaudeXFRApp
    except ImportError as exc:
        click.echo(f"TUI requires 'textual'. Install it: pip install textual", err=True)
        raise SystemExit(1) from exc

    app = ClaudeXFRApp()
    app.run()


@cli.command()
@click.option("--host", default="127.0.0.1", show_default=True, help="Host to bind to.")
@click.option("--port", default=8484, show_default=True, help="Port to listen on.")
@click.option("--no-browser", is_flag=True, help="Don't auto-open the browser.")
def web(host: str, port: int, no_browser: bool) -> None:
    """Launch the web interface (opens in your browser)."""
    try:
        import uvicorn
    except ImportError as exc:
        click.echo("Web UI requires 'uvicorn'. Install it: pip install uvicorn", err=True)
        raise SystemExit(1) from exc

    if not no_browser:
        import threading
        import webbrowser
        threading.Timer(1.2, lambda: webbrowser.open(f"http://{host}:{port}")).start()

    click.echo(f"  Claude XFR web interface → http://{host}:{port}")
    uvicorn.run(
        "claude_xfr.web.server:app",
        host=host,
        port=port,
        log_level="warning",
    )


@cli.command(name="list")
@click.option("--root", "root_idx", default=0, show_default=True, help="Cards root index.")
@click.option("--account", "-a", default=None, help="Filter by account UUID (prefix ok).")
@click.option("--json", "as_json", is_flag=True, help="Output JSON.")
def list_sessions(root_idx: int, account: str | None, as_json: bool) -> None:
    """List discovered sessions on this machine."""
    from claude_xfr.core import find_cards_roots, discover_sessions, read_current_account, get_account_json

    roots = find_cards_roots()
    if not roots:
        click.echo("No Claude session storage found.", err=True)
        raise SystemExit(1)

    root = roots[min(root_idx, len(roots) - 1)]
    current = read_current_account(get_account_json())
    sessions = discover_sessions(root)

    if account:
        sessions = [s for s in sessions if s.account_uuid.startswith(account)]

    if as_json:
        import json
        click.echo(json.dumps([s.to_dict() for s in sessions], indent=2, default=str))
        return

    click.echo(f"\n  Root: {root}")
    click.echo(f"  Sessions: {len(sessions)}\n")
    for s in sessions:
        marker = "●" if s.account_uuid == current else "○"
        date = s.last_activity_at.strftime("%Y-%m-%d") if s.last_activity_at else "—"
        warn = " ⚠" if not s.is_transferable else ""
        arch = " [archived]" if s.is_archived else ""
        click.echo(
            f"  {marker} {s.account_uuid[:8]}…  {date}  {s.title[:50]}{arch}{warn}"
        )
    click.echo()


@cli.command()
@click.argument("output", type=click.Path(), default=None, required=False)
@click.option("--root", "root_idx", default=0, show_default=True)
@click.option("--account", "-a", required=True, help="Source account UUID (prefix ok).")
@click.option("--session", "-s", "session_ids", multiple=True, help="Session IDs to export (repeatable). Omit for all.")
@click.option("--no-transcripts", is_flag=True, help="Export cards only, skip transcripts.")
def export(output: str | None, root_idx: int, account: str, session_ids: tuple, no_transcripts: bool) -> None:
    """Export sessions to a portable .claudexfr.zip file."""
    from datetime import datetime, timezone
    from pathlib import Path
    from claude_xfr.core import find_cards_roots, discover_sessions, export_package, get_transcript_root

    roots = find_cards_roots()
    if not roots:
        click.echo("No Claude session storage found.", err=True)
        raise SystemExit(1)

    root = roots[min(root_idx, len(roots) - 1)]
    sessions = discover_sessions(root)
    sessions = [s for s in sessions if s.account_uuid.startswith(account)]

    if session_ids:
        id_set = set(session_ids)
        sessions = [s for s in sessions if s.session_id in id_set]

    if not sessions:
        click.echo("No matching sessions found.", err=True)
        raise SystemExit(1)

    if output is None:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        output = f"claude_sessions_{ts}.claudexfr.zip"

    out_path = Path(output)

    def progress(title: str, cur: int, total: int) -> None:
        click.echo(f"  [{cur}/{total}] {title[:60]}", err=True)

    export_package(sessions, get_transcript_root(), out_path,
                   include_transcripts=not no_transcripts, progress_cb=progress)
    click.echo(f"\n  ✓ Exported {len(sessions)} session(s) to: {out_path}")


@cli.command(name="import")
@click.argument("zip_file", type=click.Path(exists=True))
@click.option("--root", "root_idx", default=0, show_default=True)
@click.option("--account", "-a", required=True, help="Destination account UUID.")
@click.option("--overwrite", is_flag=True, help="Overwrite existing cards.")
def import_cmd(zip_file: str, root_idx: int, account: str, overwrite: bool) -> None:
    """Import sessions from a .claudexfr.zip file."""
    from pathlib import Path
    from claude_xfr.core import find_cards_roots, import_package, get_transcript_root, get_jobs_dir, list_accounts

    roots = find_cards_roots()
    if not roots:
        click.echo("No Claude session storage found.", err=True)
        raise SystemExit(1)

    root = roots[min(root_idx, len(roots) - 1)]
    accounts = list_accounts(root)
    dest_org = None
    for acc in accounts:
        if acc["uuid"].startswith(account) and acc["orgs"]:
            account = acc["uuid"]
            dest_org = acc["orgs"][0]
            break
    if dest_org is None:
        dest_org = "00000000-0000-0000-0000-000000000000"

    def progress(title: str, cur: int, total: int) -> None:
        click.echo(f"  [{cur}/{total}] {title[:60]}", err=True)

    results = import_package(
        Path(zip_file), root, account, dest_org,
        get_transcript_root(), get_jobs_dir(),
        overwrite=overwrite, progress_cb=progress,
    )
    ok = sum(1 for r in results if r["status"] == "ok")
    err = sum(1 for r in results if r["status"] == "error")
    skipped = sum(1 for r in results if r["status"] == "skipped")
    click.echo(f"\n  ✓ Import: {ok} ok, {skipped} skipped, {err} failed")


# ---------------------------------------------------------------------------
# Codex commands
# ---------------------------------------------------------------------------

@cli.command("codex-list")
def codex_list() -> None:
    """List Codex CLI sessions found on this machine."""
    from claude_xfr.core import find_codex_sessions, find_codex_history_dirs

    dirs = find_codex_history_dirs()
    if not dirs:
        click.echo("No Codex CLI history directories found.", err=True)
        raise SystemExit(1)

    sessions = find_codex_sessions()
    if not sessions:
        click.echo("No Codex sessions found.", err=True)
        return

    click.echo(f"\n  Found {len(sessions)} Codex session(s):\n")
    for s in sessions:
        date = s.get("last_activity_at", "?")[:10]
        title = s.get("title", "?")[:60]
        n = s.get("message_count", "?")
        click.echo(f"  {date}  {n:>4} msgs  {title}")
    click.echo()


@cli.command("codex-import")
@click.option("--root", "root_idx", default=0, show_default=True)
@click.option("--account", "-a", required=True, help="Destination Claude account UUID (prefix ok).")
@click.option("--limit", default=0, type=int, show_default=True,
              help="Max sessions to import (0 = all).")
def codex_import(root_idx: int, account: str, limit: int) -> None:
    """Import Codex CLI sessions into a Claude Code account."""
    from claude_xfr.core import (
        find_cards_roots, list_accounts, find_codex_sessions,
        import_codex_sessions, get_transcript_root,
    )

    roots = find_cards_roots()
    if not roots:
        click.echo("No Claude session storage found.", err=True)
        raise SystemExit(1)

    root = roots[min(root_idx, len(roots) - 1)]
    accounts = list_accounts(root)
    dest_org = None
    for acc in accounts:
        if acc["uuid"].startswith(account) and acc["orgs"]:
            account = acc["uuid"]
            dest_org = acc["orgs"][0]
            break
    if dest_org is None:
        dest_org = "00000000-0000-0000-0000-000000000000"

    codex_sessions = find_codex_sessions()
    if not codex_sessions:
        click.echo("No Codex sessions found.", err=True)
        raise SystemExit(1)

    if limit > 0:
        codex_sessions = codex_sessions[:limit]

    def progress(title: str, cur: int, total: int) -> None:
        click.echo(f"  [{cur}/{total}] {title[:60]}", err=True)

    results = import_codex_sessions(
        codex_sessions, root, account, dest_org, get_transcript_root(), progress_cb=progress
    )
    ok = sum(1 for r in results if r["status"] == "ok")
    err = sum(1 for r in results if r["status"] == "error")
    click.echo(f"\n  ✓ Codex import: {ok} ok, {err} failed")


@cli.command("codex-export")
@click.option("--root", "root_idx", default=0, show_default=True)
@click.option("--account", "-a", required=True, help="Source Claude account UUID (prefix ok).")
@click.option("--out-dir", "out_dir", default=None,
              help="Output directory for Codex JSON files (default: ~/Downloads/codex_export_<ts>/).")
@click.option("--session", "-s", "session_ids", multiple=True,
              help="Session IDs to export (repeatable). Omit for all.")
def codex_export(root_idx: int, account: str, out_dir: str | None, session_ids: tuple) -> None:
    """Export Claude Code sessions as Codex CLI JSON format."""
    from datetime import datetime, timezone
    from pathlib import Path
    from claude_xfr.core import (
        find_cards_roots, discover_sessions, get_transcript_root, export_claude_to_codex,
    )

    roots = find_cards_roots()
    if not roots:
        click.echo("No Claude session storage found.", err=True)
        raise SystemExit(1)

    root = roots[min(root_idx, len(roots) - 1)]
    sessions = discover_sessions(root)
    sessions = [s for s in sessions if s.account_uuid.startswith(account)]

    if session_ids:
        id_set = set(session_ids)
        sessions = [s for s in sessions if s.session_id in id_set]

    if not sessions:
        click.echo("No matching sessions found.", err=True)
        raise SystemExit(1)

    if out_dir is None:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        out_dir = str(Path.home() / "Downloads" / f"codex_export_{ts}")

    out_path = Path(out_dir)

    def progress(title: str, cur: int, total: int) -> None:
        click.echo(f"  [{cur}/{total}] {title[:60]}", err=True)

    results = export_claude_to_codex(sessions, get_transcript_root(), out_path, progress_cb=progress)
    ok = sum(1 for r in results if r["status"] == "ok")
    skipped = sum(1 for r in results if r["status"] == "skipped")
    click.echo(f"\n  ✓ Codex export: {ok} JSON files → {out_path}")
    if skipped:
        click.echo(f"     {skipped} session(s) skipped (no transcript)")

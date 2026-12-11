"""Polished TUI for Claude XFR — Textual 8.x compatible."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.reactive import reactive
from textual.widgets import Button, DataTable, Footer, Label, Static

from claude_xfr import __version__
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
from claude_xfr.core.transfer import undo_move

BANNER = """\
 ██████╗██╗      █████╗ ██╗   ██╗██████╗ ███████╗   ██╗  ██╗███████╗██████╗
██╔════╝██║     ██╔══██╗██║   ██║██╔══██╗██╔════╝   ╚██╗██╔╝██╔════╝██╔══██╗
██║     ██║     ███████║██║   ██║██║  ██║█████╗      ╚███╔╝ █████╗  ██████╔╝
██║     ██║     ██╔══██║██║   ██║██║  ██║██╔══╝      ██╔██╗ ██╔══╝  ██╔══██╗
╚██████╗███████╗██║  ██║╚██████╔╝██████╔╝███████╗   ██╔╝ ██╗██║     ██║  ██║
 ╚═════╝╚══════╝╚═╝  ╚═╝ ╚═════╝ ╚═════╝ ╚══════╝   ╚═╝  ╚═╝╚═╝     ╚═╝  ╚═╝"""

BYLINE = f"by cyberzik  v{__version__}"


class ClaudeXFRApp(App):
    CSS_PATH = Path(__file__).parent / "app.tcss"
    TITLE = "Claude XFR"
    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("r", "refresh_data", "Refresh"),
        Binding("a", "select_all", "All"),
        Binding("n", "deselect_all", "None"),
        Binding("space", "toggle_cursor_row", "Toggle", show=False),
    ]

    # Simple reactive values (not sets/dicts — those live as instance vars)
    source_account: reactive[str | None] = reactive(None)
    dest_account: reactive[str | None] = reactive(None)
    status_msg: reactive[str] = reactive("Ready")
    claude_running: reactive[bool] = reactive(False)
    _mounted: bool = False

    def __init__(self) -> None:
        super().__init__()
        self._roots: list[Path] = []
        self._sessions: list[Session] = []
        self._selected_ids: set[str] = set()
        self._show_archived: bool = False
        self._current_account: str | None = None
        self._last_jobs_dir: Path | None = None
        # Column keys for session table
        self._col_check = "chk"
        self._col_title = "ttl"
        self._col_date = "dt"
        self._col_cwd = "cwd"
        self._col_warn = "wrn"

    # ── Compose ───────────────────────────────────────────────────────────────

    def compose(self) -> ComposeResult:
        with Horizontal(id="banner-container"):
            yield Static(BANNER, id="banner-art")
            yield Static(BYLINE, id="byline")

        yield Static(
            "⚠  Claude Desktop is running — close it before transferring sessions",
            id="warning-bar",
        )

        with Horizontal(id="main-content"):
            with Vertical(id="source-panel", classes="account-panel"):
                yield Static("  SOURCE ACCOUNT", classes="panel-title")
                yield Static("", id="src-root-label", classes="root-name")
                yield DataTable(id="src-account-table", show_header=False, cursor_type="row")

            with Vertical(id="session-panel"):
                with Horizontal(id="session-toolbar"):
                    yield Static("", id="session-count")
                    yield Button("☑ All", id="select-all-btn")
                    yield Button("☐ None", id="deselect-all-btn")
                    yield Button("⊙ Archived", id="show-archived-btn")
                yield DataTable(
                    id="session-table",
                    cursor_type="row",
                    show_row_labels=False,
                )

            with Vertical(id="dest-panel", classes="account-panel"):
                yield Static("  DESTINATION", classes="panel-title")
                yield Static("", id="dst-root-label", classes="root-name")
                yield DataTable(id="dst-account-table", show_header=False, cursor_type="row")

        with Horizontal(id="action-bar"):
            with Horizontal(id="action-buttons"):
                yield Button("⬦  COPY", id="copy-btn", disabled=True)
                yield Button("⇄  MOVE", id="move-btn", disabled=True)
                yield Button("⬇  EXPORT ZIP", id="export-btn", disabled=True)
                yield Button("⬆  IMPORT ZIP", id="import-btn")
                yield Button("↩ UNDO", id="undo-btn", disabled=True)
            yield Static("● Ready", id="status-label")

        yield Footer()

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def on_mount(self) -> None:
        self._setup_tables()
        self._mounted = True
        self.set_interval(5.0, self._poll_claude)
        self._do_refresh()

    def _setup_tables(self) -> None:
        # Account tables: marker | uuid short | count
        for tid in ("src-account-table", "dst-account-table"):
            t: DataTable = self.query_one(f"#{tid}", DataTable)
            t.add_column("", key="mk", width=3)
            t.add_column("Account UUID", key="uuid")
            t.add_column("#", key="cnt", width=5)

        # Session table
        st: DataTable = self.query_one("#session-table", DataTable)
        st.add_column("", key=self._col_check, width=3)
        st.add_column("Title", key=self._col_title, width=42)
        st.add_column("Last Active", key=self._col_date, width=12)
        st.add_column("Working Dir", key=self._col_cwd)
        st.add_column("", key=self._col_warn, width=3)

    def _poll_claude(self) -> None:
        self.claude_running = is_claude_running()

    # ── Reactive watchers ─────────────────────────────────────────────────────

    def watch_claude_running(self, running: bool) -> None:
        bar = self.query_one("#warning-bar", Static)
        if running:
            bar.add_class("visible")
        else:
            bar.remove_class("visible")

    def watch_status_msg(self, msg: str) -> None:
        label = self.query_one("#status-label", Static)
        if msg.startswith("✓"):
            label.update(Text(msg, style="#3fb950 bold"))
        elif msg.startswith("✗") or "error" in msg.lower():
            label.update(Text(msg, style="#f85149"))
        elif msg.startswith("…"):
            label.update(Text(msg, style="#f0883e"))
        else:
            label.update(Text("● " + msg, style="#8b949e"))

    def watch_source_account(self, account: str | None) -> None:
        if not self._mounted:
            return
        self._selected_ids.clear()
        self._do_load_sessions()
        self._update_action_buttons()

    def watch_dest_account(self, _: str | None) -> None:
        if self._mounted:
            self._update_action_buttons()

    # ── Data loading ──────────────────────────────────────────────────────────

    @work(thread=True)
    def _do_refresh(self) -> None:
        """Load roots + accounts from disk (background thread)."""
        self._roots = find_cards_roots()
        self._current_account = read_current_account(get_account_json())
        self.call_from_thread(self._populate_account_tables)

    def _populate_account_tables(self) -> None:
        if not self._roots:
            self.status_msg = "No Claude session storage found"
            return

        for side in ("src", "dst"):
            root = self._roots[0]  # single root on Windows Win32
            tid = f"{side}-account-table"
            label_id = f"{side}-root-label"

            self.query_one(f"#{label_id}", Static).update(
                Text("  " + self._short_root(root), style="#484f58 dim")
            )
            t: DataTable = self.query_one(f"#{tid}", DataTable)
            t.clear()

            accounts = list_accounts(root)
            if not accounts:
                t.add_row("○", "(no accounts)", "", key="_none")
                continue

            for acc in accounts:
                is_current = acc["uuid"] == self._current_account
                marker = Text("●", style="#3fb950 bold") if is_current else Text("○", style="#484f58")
                label = acc["uuid"][:8] + "… (you)" if is_current else acc["uuid"][:8] + "…"
                label_text = Text(label, style="#3fb950" if is_current else "#c9d1d9")
                cnt = Text(str(acc["session_count"]), style="#484f58")
                t.add_row(marker, label_text, cnt, key=acc["uuid"])

        n = len(list_accounts(self._roots[0])) if self._roots else 0
        self.status_msg = f"Found {n} account(s)"

    @work(thread=True)
    def _do_load_sessions(self) -> None:
        """Load sessions for the selected source account (background thread)."""
        if not self.source_account or not self._roots:
            self.call_from_thread(self._clear_session_table)
            return

        root = self._roots[0]
        all_sessions = discover_sessions(root)
        filtered = [
            s for s in all_sessions
            if s.account_uuid == self.source_account
            and (self._show_archived or not s.is_archived)
        ]
        self._sessions = filtered
        self.call_from_thread(self._populate_session_table)

    def _clear_session_table(self) -> None:
        self.query_one("#session-table", DataTable).clear()
        self.query_one("#session-count", Static).update("")

    def _populate_session_table(self) -> None:
        t: DataTable = self.query_one("#session-table", DataTable)
        t.clear()
        for s in self._sessions:
            sel = s.session_id in self._selected_ids
            check = Text("☑", style="#58a6ff bold") if sel else Text("☐", style="#484f58")
            title = Text(s.title[:40] if len(s.title) > 40 else s.title)
            if s.is_archived:
                title.append(" [archived]", style="#484f58 dim")
            date = Text(
                s.last_activity_at.strftime("%Y-%m-%d") if s.last_activity_at else "—",
                style="#8b949e",
            )
            cwd = Text(str(s.cwd)[-32:] if s.cwd else "—", style="#484f58")
            warn = Text("⚠", style="#d29922") if not s.is_transferable else Text("")
            t.add_row(check, title, date, cwd, warn, key=s.session_id)

        n = len(self._sessions)
        sel_n = len(self._selected_ids)
        self.query_one("#session-count", Static).update(
            Text(f"  {n} session{'s' if n != 1 else ''}", style="#8b949e")
            + Text(f"  {sel_n} selected", style="#58a6ff" if sel_n else "#484f58")
        )
        self._update_action_buttons()

    def _refresh_session_checks(self) -> None:
        """Update just the checkbox column without full re-populate."""
        t: DataTable = self.query_one("#session-table", DataTable)
        for s in self._sessions:
            sel = s.session_id in self._selected_ids
            check = Text("☑", style="#58a6ff bold") if sel else Text("☐", style="#484f58")
            try:
                t.update_cell(s.session_id, self._col_check, check, update_width=False)
            except Exception:
                pass

        sel_n = len(self._selected_ids)
        n = len(self._sessions)
        self.query_one("#session-count", Static).update(
            Text(f"  {n} session{'s' if n != 1 else ''}", style="#8b949e")
            + Text(f"  {sel_n} selected", style="#58a6ff" if sel_n else "#484f58")
        )
        self._update_action_buttons()

    # ── Account selection ─────────────────────────────────────────────────────

    @on(DataTable.RowSelected, "#src-account-table")
    def _on_src_account_selected(self, event: DataTable.RowSelected) -> None:
        uuid = event.row_key.value
        if uuid and uuid != "_none":
            self.source_account = uuid
            # Highlight selected row
            t: DataTable = self.query_one("#src-account-table", DataTable)
            t.border_title = f"← {uuid[:8]}…"

    @on(DataTable.RowSelected, "#dst-account-table")
    def _on_dst_account_selected(self, event: DataTable.RowSelected) -> None:
        uuid = event.row_key.value
        if uuid and uuid != "_none":
            self.dest_account = uuid
            t: DataTable = self.query_one("#dst-account-table", DataTable)
            t.border_title = f"→ {uuid[:8]}…"

    # ── Session table ─────────────────────────────────────────────────────────

    @on(DataTable.RowSelected, "#session-table")
    def _on_session_row_selected(self, event: DataTable.RowSelected) -> None:
        sid = event.row_key.value
        if sid:
            if sid in self._selected_ids:
                self._selected_ids.discard(sid)
            else:
                self._selected_ids.add(sid)
            self._refresh_session_checks()

    # ── Toolbar buttons ───────────────────────────────────────────────────────

    @on(Button.Pressed, "#select-all-btn")
    def action_select_all(self) -> None:
        self._selected_ids = {s.session_id for s in self._sessions}
        self._refresh_session_checks()

    @on(Button.Pressed, "#deselect-all-btn")
    def action_deselect_all(self) -> None:
        self._selected_ids.clear()
        self._refresh_session_checks()

    @on(Button.Pressed, "#show-archived-btn")
    def _toggle_archived(self) -> None:
        self._show_archived = not self._show_archived
        btn = self.query_one("#show-archived-btn", Button)
        if self._show_archived:
            btn.add_class("active")
        else:
            btn.remove_class("active")
        if self.source_account:
            self._do_load_sessions()

    # ── Action buttons ────────────────────────────────────────────────────────

    def _update_action_buttons(self) -> None:
        has_sel = bool(self._selected_ids)
        can_transfer = (
            has_sel
            and bool(self.source_account)
            and bool(self.dest_account)
            and self.source_account != self.dest_account
        )
        self.query_one("#copy-btn", Button).disabled = not can_transfer
        self.query_one("#move-btn", Button).disabled = not can_transfer
        self.query_one("#export-btn", Button).disabled = not has_sel

    @on(Button.Pressed, "#copy-btn")
    def _on_copy(self) -> None:
        self._do_transfer("copy")

    @on(Button.Pressed, "#move-btn")
    def _on_move(self) -> None:
        self._do_transfer("move")

    @on(Button.Pressed, "#export-btn")
    def _on_export(self) -> None:
        self._do_export()

    @on(Button.Pressed, "#import-btn")
    def _on_import(self) -> None:
        self._do_import()

    @on(Button.Pressed, "#undo-btn")
    def _on_undo(self) -> None:
        self._do_undo()

    # ── Transfer workers ──────────────────────────────────────────────────────

    @work(thread=True)
    def _do_transfer(self, mode: str) -> None:
        sessions = [s for s in self._sessions if s.session_id in self._selected_ids]
        if not sessions:
            return

        if self.claude_running:
            self.call_from_thread(self._set_status, "✗ Close Claude Desktop first")
            return

        dest_root = self._roots[0]
        dest_account = self.dest_account
        dest_org = self._resolve_dest_org(dest_root, dest_account)
        jobs_dir = get_jobs_dir()
        jobs_dir.mkdir(parents=True, exist_ok=True)

        def progress(title: str, cur: int, total: int) -> None:
            self.call_from_thread(
                self._set_status, f"… {mode.title()} {cur}/{total}: {title[:28]}"
            )

        try:
            if mode == "copy":
                results = copy_sessions(sessions, dest_root, dest_account, dest_org, jobs_dir, progress_cb=progress)
            else:
                results = move_sessions(sessions, dest_root, dest_account, dest_org, jobs_dir, progress_cb=progress)
                self.call_from_thread(lambda: self._selected_ids.clear())
            ok = sum(1 for r in results if r["status"] == "ok")
            err = sum(1 for r in results if r["status"] == "error")
            skipped = sum(1 for r in results if r["status"] == "skipped")
            msg = f"✓ {mode.title()}: {ok} ok"
            if skipped:
                msg += f", {skipped} skipped"
            if err:
                msg += f", {err} failed"
            self._last_jobs_dir = jobs_dir
            self.call_from_thread(self._set_status, msg)
            self.call_from_thread(self._do_load_sessions)
            self.call_from_thread(lambda: self.query_one("#undo-btn", Button).__setattr__("disabled", False))
        except Exception as exc:
            self.call_from_thread(self._set_status, f"✗ {exc}")

    @work(thread=True)
    def _do_export(self) -> None:
        sessions = [s for s in self._sessions if s.session_id in self._selected_ids]
        if not sessions:
            return

        from datetime import datetime, timezone
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        out_path = Path.home() / "Downloads" / f"claude_sessions_{ts}.claudexfr.zip"
        out_path.parent.mkdir(parents=True, exist_ok=True)

        def progress(title: str, cur: int, total: int) -> None:
            self.call_from_thread(self._set_status, f"… Export {cur}/{total}: {title[:28]}")

        try:
            export_package(sessions, get_transcript_root(), out_path, progress_cb=progress)
            self.call_from_thread(self._set_status, f"✓ Saved: {out_path.name}")
        except Exception as exc:
            self.call_from_thread(self._set_status, f"✗ Export failed: {exc}")

    @work(thread=True)
    def _do_import(self) -> None:
        downloads = Path.home() / "Downloads"
        zips = sorted(downloads.glob("*.claudexfr.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not zips:
            self.call_from_thread(self._set_status, "✗ No .claudexfr.zip in ~/Downloads")
            return
        if not self.dest_account:
            self.call_from_thread(self._set_status, "✗ Select destination account first")
            return

        dest_root = self._roots[0]
        dest_org = self._resolve_dest_org(dest_root, self.dest_account)

        def progress(title: str, cur: int, total: int) -> None:
            self.call_from_thread(self._set_status, f"… Import {cur}/{total}: {title[:28]}")

        try:
            results = import_package(
                zips[0], dest_root, self.dest_account, dest_org,
                get_transcript_root(), get_jobs_dir(), progress_cb=progress,
            )
            ok = sum(1 for r in results if r["status"] == "ok")
            self.call_from_thread(self._set_status, f"✓ Imported {ok} sessions from {zips[0].name}")
            self.call_from_thread(self._do_load_sessions)
        except Exception as exc:
            self.call_from_thread(self._set_status, f"✗ Import failed: {exc}")

    @work(thread=True)
    def _do_undo(self) -> None:
        if not self._last_jobs_dir or not self._last_jobs_dir.is_dir():
            self.call_from_thread(self._set_status, "✗ No operation to undo")
            return
        try:
            undo_move(self._last_jobs_dir)
            self.call_from_thread(self._set_status, "✓ Undo complete")
            self.call_from_thread(self._do_load_sessions)
        except Exception as exc:
            self.call_from_thread(self._set_status, f"✗ Undo failed: {exc}")

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _resolve_dest_org(self, dest_root: Path, dest_account: str | None) -> str:
        if not dest_account:
            return "00000000-0000-0000-0000-000000000000"
        accounts = list_accounts(dest_root)
        for acc in accounts:
            if acc["uuid"] == dest_account and acc["orgs"]:
                return acc["orgs"][0]
        # Fallback: use same org as source
        if self._sessions:
            return self._sessions[0].org_uuid
        return "00000000-0000-0000-0000-000000000000"

    def _short_root(self, root: Path) -> str:
        try:
            return "~/" + str(root.relative_to(Path.home()))[:22]
        except ValueError:
            return str(root)[-24:]

    def _set_status(self, msg: str) -> None:
        self.status_msg = msg

    # ── Action bindings (keyboard) ────────────────────────────────────────────

    def action_refresh_data(self) -> None:
        self._do_refresh()

    def action_toggle_cursor_row(self) -> None:
        t: DataTable = self.query_one("#session-table", DataTable)
        if t.has_focus and t.cursor_row is not None and 0 <= t.cursor_row < len(self._sessions):
            sid = self._sessions[t.cursor_row].session_id
            if sid in self._selected_ids:
                self._selected_ids.discard(sid)
            else:
                self._selected_ids.add(sid)
            self._refresh_session_checks()

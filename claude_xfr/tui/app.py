"""Polished TUI for Claude XFR — built with Textual."""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Optional

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical
from textual.reactive import reactive
from textual.widget import Widget
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Label,
    ListItem,
    ListView,
    Static,
)

from claude_xfr import __version__
from claude_xfr.core import (
    Session,
    SafetyError,
    TransferError,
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

# ── ASCII art banner (CLAUDE XFR) ────────────────────────────────────────────
BANNER = """\
 ██████╗██╗      █████╗ ██╗   ██╗██████╗ ███████╗   ██╗  ██╗███████╗██████╗
██╔════╝██║     ██╔══██╗██║   ██║██╔══██╗██╔════╝   ╚██╗██╔╝██╔════╝██╔══██╗
██║     ██║     ███████║██║   ██║██║  ██║█████╗      ╚███╔╝ █████╗  ██████╔╝
██║     ██║     ██╔══██║██║   ██║██║  ██║██╔══╝      ██╔██╗ ██╔══╝  ██╔══██╗
╚██████╗███████╗██║  ██║╚██████╔╝██████╔╝███████╗   ██╔╝ ██╗██║     ██║  ██║
 ╚═════╝╚══════╝╚═╝  ╚═╝ ╚═════╝ ╚═════╝ ╚══════╝   ╚═╝  ╚═╝╚═╝     ╚═╝  ╚═╝"""

BYLINE = f"by cyberzik  v{__version__}"


# ── Custom widgets ────────────────────────────────────────────────────────────

class AccountItem(ListItem):
    """A clickable account row in the account list."""

    DEFAULT_CSS = ""

    def __init__(self, uuid: str, is_current: bool, session_count: int) -> None:
        super().__init__()
        self.uuid = uuid
        self.is_current = is_current
        self.session_count = session_count

    def render(self) -> Text:
        t = Text()
        marker = "●" if self.has_class("selected") else "○"
        color = "#3fb950" if self.is_current else "#c9d1d9"
        label = self.uuid[:8] + "…"
        if self.is_current:
            label += " (you)"
        t.append(f" {marker} ", style="bold " + color)
        t.append(label, style=color)
        t.append(f"  {self.session_count}", style="#484f58")
        return t


class SessionRow:
    """Data holder for a session in the DataTable."""
    __slots__ = ("session", "selected")

    def __init__(self, session: Session, selected: bool = False) -> None:
        self.session = session
        self.selected = selected


# ── Main App ──────────────────────────────────────────────────────────────────

class ClaudeXFRApp(App):
    CSS_PATH = Path(__file__).parent / "app.tcss"
    TITLE = "Claude XFR"
    BINDINGS = [
        Binding("q", "quit", "Quit", show=True),
        Binding("r", "refresh_data", "Refresh", show=True),
        Binding("space", "toggle_selected", "Toggle", show=False),
        Binding("a", "select_all", "All", show=False),
        Binding("n", "deselect_all", "None", show=False),
        Binding("c", "do_copy", "Copy", show=False),
        Binding("m", "do_move", "Move", show=False),
        Binding("e", "do_export", "Export", show=False),
        Binding("i", "do_import", "Import", show=False),
    ]

    # ── Reactive state ──────────────────────────────────────────────────────
    source_root_idx: reactive[int] = reactive(0)
    dest_root_idx: reactive[int] = reactive(0)
    source_account: reactive[Optional[str]] = reactive(None)
    dest_account: reactive[Optional[str]] = reactive(None)
    status_msg: reactive[str] = reactive("Ready")
    claude_running: reactive[bool] = reactive(False)
    show_archived: reactive[bool] = reactive(False)

    def __init__(self) -> None:
        super().__init__()
        self._roots: list[Path] = []
        self._sessions: list[SessionRow] = []
        self._current_account: Optional[str] = None
        self._last_jobs_dir: Optional[Path] = None

    # ── Compose ──────────────────────────────────────────────────────────────

    def compose(self) -> ComposeResult:
        # Banner
        with Horizontal(id="banner-container"):
            yield Static(BANNER, id="banner-art")
            yield Static(BYLINE, id="byline")

        # Claude-running warning
        yield Static(
            "⚠  Claude Desktop is running — close it before transferring sessions",
            id="warning-bar",
        )

        # Main three-column layout
        with Horizontal(id="main-content"):
            # Left: source account panel
            with Vertical(id="source-panel", classes="account-panel"):
                yield Static("  SOURCE ACCOUNT", classes="panel-title")
                yield Static("", id="src-root-label", classes="root-name")
                yield ListView(id="src-account-list", classes="account-list")

            # Center: session list
            with Vertical(id="session-panel"):
                with Horizontal(id="session-toolbar"):
                    yield Static("", id="session-count")
                    yield Button("☑ All", id="select-all-btn")
                    yield Button("☐ None", id="deselect-all-btn")
                    yield Button("⊙ Archived", id="show-archived-btn")
                yield DataTable(id="session-table", cursor_type="row")

            # Right: destination account panel
            with Vertical(id="dest-panel", classes="account-panel"):
                yield Static("  DESTINATION ACCOUNT", classes="panel-title")
                yield Static("", id="dst-root-label", classes="root-name")
                yield ListView(id="dst-account-list", classes="account-list")

        # Action bar
        with Horizontal(id="action-bar"):
            with Horizontal(id="action-buttons"):
                yield Button("⬦  COPY", id="copy-btn", disabled=True)
                yield Button("⇄  MOVE", id="move-btn", disabled=True)
                yield Button("⬇  EXPORT ZIP", id="export-btn", disabled=True)
                yield Button("⬆  IMPORT ZIP", id="import-btn")
                yield Button("↩ UNDO", id="undo-btn", disabled=True)
            yield Static("● Ready", id="status-label")

        yield Footer()

    # ── Lifecycle ────────────────────────────────────────────────────────────

    def on_mount(self) -> None:
        self._setup_table()
        self.refresh_data()
        self._check_claude_running()

    def _setup_table(self) -> None:
        t: DataTable = self.query_one("#session-table", DataTable)
        t.add_columns("", "Title", "Date", "Working Dir", "!")
        t.cursor_type = "row"

    def _check_claude_running(self) -> None:
        self.claude_running = is_claude_running()
        self.set_interval(5, self._poll_claude)

    def _poll_claude(self) -> None:
        self.claude_running = is_claude_running()

    # ── Reactive watchers ────────────────────────────────────────────────────

    def watch_claude_running(self, running: bool) -> None:
        bar = self.query_one("#warning-bar", Static)
        if running:
            bar.add_class("visible")
        else:
            bar.remove_class("visible")

    def watch_status_msg(self, msg: str) -> None:
        label = self.query_one("#status-label", Static)
        if msg.startswith("✓"):
            label.update(Text(msg, style="#3fb950"))
        elif msg.startswith("✗") or "error" in msg.lower():
            label.update(Text(msg, style="#f85149"))
        elif msg.startswith("…"):
            label.update(Text(msg, style="#f0883e"))
        else:
            label.update(Text("● " + msg, style="#8b949e"))

    def watch_source_account(self, account: Optional[str]) -> None:
        self._load_sessions()
        self._update_action_buttons()

    def watch_dest_account(self, account: Optional[str]) -> None:
        self._update_action_buttons()

    # ── Data loading ──────────────────────────────────────────────────────────

    @work(thread=True)
    def refresh_data(self) -> None:
        self._roots = find_cards_roots()
        self._current_account = read_current_account(get_account_json())
        self.call_from_thread(self._populate_account_lists)

    def _populate_account_lists(self) -> None:
        if not self._roots:
            self.status_msg = "No Claude session storage found"
            return

        for panel_id, attr in [("src-account-list", "source"), ("dst-account-list", "dest")]:
            root_idx = self.source_root_idx if attr == "source" else self.dest_root_idx
            root_idx = min(root_idx, len(self._roots) - 1)
            root = self._roots[root_idx]

            label_id = "src-root-label" if attr == "source" else "dst-root-label"
            self.query_one(f"#{label_id}", Static).update(
                Text(f"  {self._short_root(root)}", style="#484f58")
            )

            lv: ListView = self.query_one(f"#{panel_id}", ListView)
            lv.clear()
            accounts = list_accounts(root)
            for acc in accounts:
                is_current = acc["uuid"] == self._current_account
                item = AccountItem(acc["uuid"], is_current, acc["session_count"])
                if is_current:
                    item.add_class("current")
                lv.append(item)

        self.status_msg = f"Found {len(self._roots)} root(s)"

    def _short_root(self, root: Path) -> str:
        home = Path.home()
        try:
            rel = root.relative_to(home)
            return "~/" + str(rel)[:20]
        except ValueError:
            return str(root)[-22:]

    @work(thread=True)
    def _load_sessions(self) -> None:
        if not self.source_account or not self._roots:
            self.call_from_thread(self._clear_session_table)
            return
        root = self._roots[min(self.source_root_idx, len(self._roots) - 1)]
        sessions = discover_sessions(root)
        rows = [
            SessionRow(s)
            for s in sessions
            if s.account_uuid == self.source_account
            and (self.show_archived or not s.is_archived)
        ]
        self._sessions = rows
        self.call_from_thread(self._populate_session_table)

    def _clear_session_table(self) -> None:
        t: DataTable = self.query_one("#session-table", DataTable)
        t.clear()
        self.query_one("#session-count", Static).update("")

    def _populate_session_table(self) -> None:
        t: DataTable = self.query_one("#session-table", DataTable)
        t.clear()
        for row in self._sessions:
            s = row.session
            check = "☑" if row.selected else "☐"
            title = s.title[:38] if len(s.title) > 38 else s.title
            date = (
                s.last_activity_at.strftime("%Y-%m-%d") if s.last_activity_at else "—"
            )
            cwd = str(s.cwd)[-30:] if s.cwd else "—"
            warn = "⚠" if not s.is_transferable else ""
            t.add_row(check, title, date, cwd, warn, key=s.session_id)
        n = len(self._sessions)
        self.query_one("#session-count", Static).update(
            Text(f"  {n} session{'s' if n != 1 else ''}  ", style="#8b949e")
        )

    # ── Account selection ──────────────────────────────────────────────────────

    @on(ListView.Selected, "#src-account-list")
    def on_src_account_selected(self, event: ListView.Selected) -> None:
        item = event.item
        if isinstance(item, AccountItem):
            # Deselect others
            lv = self.query_one("#src-account-list", ListView)
            for child in lv.children:
                child.remove_class("selected")
            item.add_class("selected")
            self.source_account = item.uuid

    @on(ListView.Selected, "#dst-account-list")
    def on_dst_account_selected(self, event: ListView.Selected) -> None:
        item = event.item
        if isinstance(item, AccountItem):
            lv = self.query_one("#dst-account-list", ListView)
            for child in lv.children:
                child.remove_class("selected")
            item.add_class("selected")
            self.dest_account = item.uuid
            self._update_action_buttons()

    # ── Session table interaction ─────────────────────────────────────────────

    @on(DataTable.RowSelected, "#session-table")
    def on_row_selected(self, event: DataTable.RowSelected) -> None:
        self._toggle_row(event.row_key.value)

    def _toggle_row(self, session_id: Optional[str]) -> None:
        if session_id is None:
            return
        for row in self._sessions:
            if row.session.session_id == session_id:
                row.selected = not row.selected
                break
        self._refresh_table_checks()
        self._update_action_buttons()

    def _refresh_table_checks(self) -> None:
        t: DataTable = self.query_one("#session-table", DataTable)
        for row in self._sessions:
            check = "☑" if row.selected else "☐"
            try:
                t.update_cell(row.session.session_id, t.columns[0].key, check)
            except Exception:
                pass

    def _selected_sessions(self) -> list[Session]:
        return [r.session for r in self._sessions if r.selected]

    # ── Toolbar buttons ───────────────────────────────────────────────────────

    @on(Button.Pressed, "#select-all-btn")
    def action_select_all(self) -> None:
        for row in self._sessions:
            row.selected = True
        self._refresh_table_checks()
        self._update_action_buttons()

    @on(Button.Pressed, "#deselect-all-btn")
    def action_deselect_all(self) -> None:
        for row in self._sessions:
            row.selected = False
        self._refresh_table_checks()
        self._update_action_buttons()

    @on(Button.Pressed, "#show-archived-btn")
    def _toggle_archived(self) -> None:
        self.show_archived = not self.show_archived
        btn = self.query_one("#show-archived-btn", Button)
        if self.show_archived:
            btn.add_class("active")
        else:
            btn.remove_class("active")
        self._load_sessions()

    # ── Action buttons ────────────────────────────────────────────────────────

    def _update_action_buttons(self) -> None:
        selected = self._selected_sessions()
        has_sel = bool(selected)
        has_dest = bool(self.dest_account)
        can_transfer = has_sel and has_dest and self.source_account != self.dest_account

        self.query_one("#copy-btn", Button).disabled = not can_transfer
        self.query_one("#move-btn", Button).disabled = not can_transfer
        self.query_one("#export-btn", Button).disabled = not has_sel

    @on(Button.Pressed, "#copy-btn")
    def action_do_copy(self) -> None:
        self._run_transfer("copy")

    @on(Button.Pressed, "#move-btn")
    def action_do_move(self) -> None:
        self._run_transfer("move")

    @on(Button.Pressed, "#export-btn")
    def action_do_export(self) -> None:
        self._run_export()

    @on(Button.Pressed, "#import-btn")
    def action_do_import(self) -> None:
        self._run_import()

    @on(Button.Pressed, "#undo-btn")
    def action_do_undo(self) -> None:
        self._run_undo()

    # ── Transfer workers ──────────────────────────────────────────────────────

    @work(thread=True)
    def _run_transfer(self, mode: str) -> None:
        sessions = self._selected_sessions()
        if not sessions:
            return

        if self.claude_running:
            self.call_from_thread(
                self._set_status,
                "✗ Close Claude Desktop first",
            )
            return

        dest_root = self._roots[min(self.dest_root_idx, len(self._roots) - 1)]
        dest_account = self.dest_account
        dest_org = self._get_dest_org(dest_root, dest_account)
        jobs_dir = get_jobs_dir()
        jobs_dir.mkdir(parents=True, exist_ok=True)

        def progress(title: str, cur: int, total: int) -> None:
            self.call_from_thread(
                self._set_status, f"… {mode.title()} {cur}/{total}: {title[:30]}"
            )

        try:
            if mode == "copy":
                results = copy_sessions(
                    sessions, dest_root, dest_account, dest_org, jobs_dir,
                    progress_cb=progress,
                )
            else:
                results = move_sessions(
                    sessions, dest_root, dest_account, dest_org, jobs_dir,
                    progress_cb=progress,
                )
            ok = sum(1 for r in results if r["status"] == "ok")
            skipped = sum(1 for r in results if r["status"] == "skipped")
            errors = sum(1 for r in results if r["status"] == "error")
            msg = f"✓ {mode.title()}: {ok} ok"
            if skipped:
                msg += f", {skipped} skipped"
            if errors:
                msg += f", {errors} failed"
            self._last_jobs_dir = jobs_dir
            self.call_from_thread(self._set_status, msg)
            self.call_from_thread(self._post_transfer)
        except Exception as exc:
            self.call_from_thread(self._set_status, f"✗ {exc}")

    def _get_dest_org(self, dest_root: Path, dest_account: str) -> str:
        from claude_xfr.core import list_accounts
        accounts = list_accounts(dest_root)
        for acc in accounts:
            if acc["uuid"] == dest_account and acc["orgs"]:
                return acc["orgs"][0]
        # Fallback: use same org as source
        if self._sessions:
            return self._sessions[0].session.org_uuid
        return "00000000-0000-0000-0000-000000000000"

    def _post_transfer(self) -> None:
        self._load_sessions()
        btn = self.query_one("#undo-btn", Button)
        btn.disabled = False

    @work(thread=True)
    def _run_export(self) -> None:
        sessions = self._selected_sessions()
        if not sessions:
            return

        from datetime import datetime, timezone

        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        out_path = Path.home() / "Downloads" / f"claude_sessions_{ts}.claudexfr.zip"
        out_path.parent.mkdir(parents=True, exist_ok=True)

        def progress(title: str, cur: int, total: int) -> None:
            self.call_from_thread(
                self._set_status, f"… Export {cur}/{total}: {title[:30]}"
            )

        try:
            export_package(
                sessions,
                get_transcript_root(),
                out_path,
                progress_cb=progress,
            )
            self.call_from_thread(
                self._set_status, f"✓ Exported to {out_path.name}"
            )
        except Exception as exc:
            self.call_from_thread(self._set_status, f"✗ Export failed: {exc}")

    @work(thread=True)
    def _run_import(self) -> None:
        # Minimal import: looks for *.claudexfr.zip in ~/Downloads
        downloads = Path.home() / "Downloads"
        zips = sorted(downloads.glob("*.claudexfr.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not zips:
            self.call_from_thread(
                self._set_status, "✗ No .claudexfr.zip found in ~/Downloads"
            )
            return

        zip_path = zips[0]
        if not self.dest_account:
            self.call_from_thread(self._set_status, "✗ Select a destination account first")
            return

        dest_root = self._roots[min(self.dest_root_idx, len(self._roots) - 1)]
        dest_org = self._get_dest_org(dest_root, self.dest_account)

        def progress(title: str, cur: int, total: int) -> None:
            self.call_from_thread(
                self._set_status, f"… Import {cur}/{total}: {title[:30]}"
            )

        try:
            results = import_package(
                zip_path,
                dest_root,
                self.dest_account,
                dest_org,
                get_transcript_root(),
                get_jobs_dir(),
                progress_cb=progress,
            )
            ok = sum(1 for r in results if r["status"] == "ok")
            self.call_from_thread(
                self._set_status, f"✓ Imported {ok} session(s) from {zip_path.name}"
            )
            self.call_from_thread(self._post_transfer)
        except Exception as exc:
            self.call_from_thread(self._set_status, f"✗ Import failed: {exc}")

    @work(thread=True)
    def _run_undo(self) -> None:
        from claude_xfr.core.transfer import undo_move
        jobs_dir = self._last_jobs_dir
        if not jobs_dir or not jobs_dir.is_dir():
            self.call_from_thread(self._set_status, "✗ No operation to undo")
            return
        try:
            undo_move(jobs_dir)
            self.call_from_thread(self._set_status, "✓ Undo complete")
            self.call_from_thread(self._load_sessions)
        except Exception as exc:
            self.call_from_thread(self._set_status, f"✗ Undo failed: {exc}")

    def _set_status(self, msg: str) -> None:
        self.status_msg = msg

    # ── Action bindings ───────────────────────────────────────────────────────

    def action_refresh_data(self) -> None:
        self.refresh_data()

    def action_toggle_selected(self) -> None:
        t: DataTable = self.query_one("#session-table", DataTable)
        if t.cursor_row is not None and self._sessions:
            idx = t.cursor_row
            if 0 <= idx < len(self._sessions):
                self._sessions[idx].selected = not self._sessions[idx].selected
                self._refresh_table_checks()
                self._update_action_buttons()

"""Textual app: a Home screen (paste an address or name a saved API) and a workspace (sidebar + tabs Report / Data / Query / Snippets).
Network and database work runs in workers."""

import asyncio
import functools
import threading
from dataclasses import replace
from pathlib import Path

from textual import events, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.theme import Theme
from textual.widgets import Button, ContentSwitcher, DataTable, Input, Label, ListItem, ListView, Markdown, RadioButton, RadioSet, Static, TabbedContent, TabPane

from lakepull import __version__, config, engine
from lakepull.config import Config, Settings
from lakepull.errors import LakepullError
from lakepull.text import plural
from lakepull.tui import simple
from lakepull.tui.simple import ago  # noqa: F401 - the tests import it from here

EXAMPLE_URL = "https://api.postalpincode.in/pincode/110001"  # needs no key
MAX_ROWS = 50
TABS = {"developer": ["report", "data", "query", "snippets"], "simple": ["report", "data", "snippets"]}  # key 1, 2, ... open these tabs
LABELS = {
    "developer": {"report": "1 Report", "data": "2 Data", "query": "3 Query", "snippets": "4 Snippets"},
    "simple": {"report": "1 Overview", "data": "2 Data", "snippets": "3 Code"},
}
HOME_ITEM = "@home"  # the sidebar's Home entry; cannot be an API name
LANG_NAMES = {"python": "Python", "javascript": "JavaScript", "curl": "curl"}
COMPACT_BELOW = 30  # rows: under this the logo and Recent are hidden
TAGLINE = "See what an API really returns."
PICK = "Pick an API on the left (arrow keys, then Enter). Esc or h goes Home."
NEXT_HOME = "Next: paste an API address in the box and press Enter, or press Try the example."
NEXT_HOME_SAVED = "Next: type a saved name, or paste a new address, and press Enter."

ACCENT = "#5eead4"
THEME = Theme(
    name="lakepull",
    primary=ACCENT,
    secondary=ACCENT,
    accent=ACCENT,
    background="#13161b",
    surface="#13161b",
    panel="#13161b",
    foreground="#d6dbe3",
    dark=True,
)

HELP = """\
Home
  Enter        open what is in the box: an address is probed, a saved name opens
  Up / Down    pick a saved name that matches what you typed
  Esc          leave the box (then q quits and / comes back to it)
Workspace
  1 2 3 4      the tabs from left to right (Simple mode has 3)
  r            check again
  Esc          back to the sidebar; Esc again goes Home
  h            Home
Everywhere
  s            settings (mode, code language)
  Tab, Shift+Tab   move between the parts of the screen
  ?  or F1     this help (? types a question mark when the box has text)
  q            quit (Ctrl+Q works even inside the box)

Esc, q or ? closes this help.
"""

WELCOME = [
    "lakepull shows you what an API sends back, and keeps a copy of the data on your computer.\n\nAn API is a website address that answers with data instead of a web page.\n\nPress Next to go on, or Skip.",
    "Want to see it work? lakepull can look at a real example: the places that share one Indian postal code.\n\nPress Try an example, or Next to go on without it.",
    "Are you new to APIs?\n\nSimple mode explains everything in plain words. Developer mode shows every detail.\n\nChoose one (you can change it any time in Settings).",
]


def _plain(err: Exception) -> str:
    """The same sentence the CLI prints for an expected error; anything else is still a sentence, never a traceback."""
    return str(err) if isinstance(err, LakepullError) else f"Something went wrong: {err}"


def _cell(value) -> str:
    text = "" if value is None else str(value).replace("\n", " ")
    return text if len(text) <= 40 else text[:39] + "…"


def _short(path: Path) -> str:
    text, home = str(path), str(Path.home())
    return "~" + text[len(home):] if text.startswith(home + "/") else text


class HomeInput(Input):
    """The big box. Up / Down walk through the saved names that match what was typed."""

    BINDINGS = [Binding("up", "suggest(-1)", show=False), Binding("down", "suggest(1)", show=False)]

    def __init__(self, **kw):
        super().__init__(**kw)
        self._matches: list[str] = []
        self._at = -1
        self._set_by_us = False

    def matching(self, text: str) -> list[str]:
        names = [a.name for a in self.app.apis]
        text = text.strip().lower()
        return [n for n in names if text in n] if text and not text.startswith("http") else []

    def action_suggest(self, step: int) -> None:
        if not self._matches:  # a new walk starts from what the user typed
            self._matches = self.matching(self.value) if self.value.strip() else [a.name for a in self.app.apis]
            self._at = -1 if step > 0 else 0
        if not self._matches:
            return
        self._at = (self._at + step) % len(self._matches)
        self._set_by_us = self.value != self._matches[self._at]  # an unchanged value posts no Changed message to clear it
        self.value = self._matches[self._at]
        self.cursor_position = len(self.value)

    def on_input_changed(self, event: Input.Changed) -> None:
        if self._set_by_us:
            self._set_by_us = False
        else:
            self._matches, self._at = [], -1  # the user typed: the walk starts over
            self.app.show_matches(event.value)

    async def _on_key(self, event: events.Key) -> None:
        if event.character == "?" and not self.value:  # an empty box has nothing to lose
            event.stop()
            event.prevent_default()
            self.app.action_help()  # prevent_default keeps Input's own handler (which runs after this one) from typing it


class HelpScreen(ModalScreen):
    BINDINGS = [Binding("escape", "dismiss", show=False), Binding("q", "dismiss", show=False), Binding("question_mark", "dismiss", show=False)]
    DEFAULT_CSS = """
    HelpScreen { align: center middle; background: $background 80%; }
    HelpScreen > Vertical { width: 72; max-width: 100%; height: auto; max-height: 100%; padding: 0 2; border: round $primary; background: $background; }
    HelpScreen VerticalScroll { height: auto; max-height: 100%; }
    """

    def compose(self) -> ComposeResult:
        with Vertical():
            with VerticalScroll():
                yield Static(HELP, markup=False)
            yield Button("Show the welcome again", id="h_welcome", compact=True)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss()
        self.app.show_welcome()


class WelcomeScreen(ModalScreen):
    """Three steps, shown on the first launch (and again from Help or Settings). Skip is on every step."""

    BINDINGS = [Binding("escape", "skip", show=False)]
    DEFAULT_CSS = """
    WelcomeScreen { align: center middle; background: $background 80%; }
    WelcomeScreen > Vertical { width: 64; max-width: 100%; height: auto; max-height: 100%; padding: 0 2; border: round $primary; background: $background; }
    #w_step { color: $text-muted; }
    #w_text { height: auto; margin: 1 0; }
    #w_buttons { height: auto; }
    #w_buttons Button { margin-right: 1; }
    """
    SHOWN = {0: ("w_next", "w_skip"), 1: ("w_example", "w_next", "w_skip"), 2: ("w_simple", "w_dev", "w_skip")}

    def __init__(self):
        super().__init__()
        self.step = 0

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static("", id="w_step", markup=False)
            yield Static("", id="w_text", markup=False)
            with Horizontal(id="w_buttons"):
                yield Button("Next", id="w_next", variant="primary")
                yield Button("Try an example", id="w_example", variant="primary")
                yield Button("Yes, keep it simple", id="w_simple", variant="primary")
                yield Button("No, show me everything", id="w_dev")
                yield Button("Skip", id="w_skip")

    def on_mount(self) -> None:
        self.show_step()

    def show_step(self) -> None:
        self.query_one("#w_step", Static).update(f"Welcome  ·  step {self.step + 1} of {len(WELCOME)}")
        self.query_one("#w_text", Static).update(WELCOME[self.step])
        for button in self.query("#w_buttons Button"):
            button.display = button.id in self.SHOWN[self.step]
        self.query_one(f"#{self.SHOWN[self.step][0]}", Button).focus()

    def action_skip(self) -> None:
        self.dismiss()
        self.app.finish_welcome(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        which = event.button.id
        if which == "w_skip":
            self.action_skip()
        elif which == "w_next":
            self.step += 1
            self.show_step()
        elif which == "w_example":
            self.app.try_example()  # it loads behind this window while step 3 asks
            self.step = 2
            self.show_step()
        else:
            self.dismiss()
            self.app.finish_welcome("simple" if which == "w_simple" else "developer")


class SettingsScreen(ModalScreen):
    BINDINGS = [Binding("escape", "dismiss", show=False)]
    DEFAULT_CSS = """
    SettingsScreen { align: center middle; background: $background 80%; }
    SettingsScreen > VerticalScroll { width: 64; max-width: 100%; height: auto; max-height: 100%; padding: 0 2; border: round $primary; background: $background; }
    SettingsScreen .title { text-style: bold; color: $primary; }
    SettingsScreen RadioSet { height: auto; border: none; background: transparent; padding: 0; }
    SettingsScreen Button { margin-right: 1; }
    """

    def compose(self) -> ComposeResult:
        cur: Settings = self.app.settings
        with VerticalScroll():
            yield Static("Settings", classes="title", markup=False)
            yield Static("How much to show", markup=False)
            with RadioSet(id="mode_set"):
                yield RadioButton("Simple: plain words", id="m_simple", value=cur.mode == "simple")
                yield RadioButton("Developer: every detail", id="m_developer", value=cur.mode == "developer")
            yield Static("Code language", markup=False)
            with RadioSet(id="lang_set"):
                for lang, name in LANG_NAMES.items():
                    yield RadioButton(name, id=f"l_{lang}", value=cur.language == lang)
            with Horizontal(classes="row", id="s_buttons"):
                yield Button("Show the welcome again", id="s_welcome", compact=True)
                yield Button("Close", id="s_close", compact=True, variant="primary")
            yield Static("Changes apply right away. Press Close when you are done.", markup=False)

    def on_radio_set_changed(self, event: RadioSet.Changed) -> None:
        event.stop()
        kind, _, value = (event.pressed.id or "").partition("_")
        cur: Settings = self.app.settings
        new = replace(cur, mode=value) if kind == "m" else replace(cur, language=value)
        if new != cur:
            self.app.apply_settings(new)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss()
        if event.button.id == "s_welcome":
            self.app.show_welcome()


class SaveDialog(ModalScreen):
    BINDINGS = [Binding("escape", "dismiss", show=False)]
    DEFAULT_CSS = """
    SaveDialog { align: center middle; background: $background 80%; }
    SaveDialog > Vertical { width: 60; max-width: 100%; height: auto; padding: 0 2; border: round $primary; background: $background; }
    SaveDialog .title { text-style: bold; color: $primary; }
    #save_err { color: $error; height: auto; }
    SaveDialog Button { margin-right: 1; }
    """

    def __init__(self, suggestion: str):
        super().__init__()
        self.suggestion = suggestion

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static("Save this API", classes="title", markup=False)
            yield Static("Pick a short name for it: small letters, numbers and _ only. You will use the name to find it again.", markup=False)
            yield Input(value=self.suggestion, id="save_name")
            yield Static("", id="save_err", markup=False)
            with Horizontal(id="save_buttons"):
                yield Button("Save", id="save_ok", variant="primary", compact=True)
                yield Button("Cancel", id="save_cancel", compact=True)

    def on_mount(self) -> None:
        self.query_one("#save_name", Input).focus()

    async def try_save(self) -> None:
        name = self.query_one("#save_name", Input).value.strip().lower()
        problem = await self.app.save_named(name)
        if problem:
            self.query_one("#save_err", Static).update(problem)
        else:
            self.dismiss(name)

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        await self.try_save()

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "save_ok":
            await self.try_save()
        else:
            self.dismiss(None)


class LakepullApp(App):
    CSS = """
    Screen { background: $background; }
    #home { padding: 0 2; }
    #logo { height: 2; color: $primary; text-style: bold; }
    #datadir, #summary, #hint, #try, #next { height: auto; }
    #datadir, #tagline, .dim { color: $text-muted; }
    #attention { height: auto; color: $primary; }
    #recent { height: auto; margin-top: 1; }
    #recent_title { text-style: bold; }
    #recent_rows { height: auto; }
    #gap { height: 1fr; }
    #box { height: 3; border: round $primary 60%; background: transparent; padding: 0 1; }
    #box:focus { border: round $primary; background: transparent; }
    #hint { color: $text-muted; }
    #try { color: $text-muted; }
    #home_buttons { height: auto; }
    #home_buttons Button { margin-right: 1; }
    #home.compact #logo, #home.compact #recent, #recent.none { display: none; }

    #sidebar { width: 24; background: transparent; border-right: solid $primary 40%; }
    #sidebar > ListItem { background: transparent; color: $foreground; }
    #sidebar > ListItem.heading { color: $text-muted; text-style: bold; margin-top: 1; }
    #sidebar > ListItem.-highlight { background: transparent; color: $primary; text-style: bold; }
    #sidebar:focus > ListItem.-highlight { background: transparent; color: $primary; text-style: bold; }
    TabbedContent, TabPane, Tabs, ContentTabs { background: transparent; }
    #tabs { width: 1fr; }
    Tab { color: $text-muted; }
    Tab.-active { color: $primary; text-style: bold; background: transparent; }
    Tabs:focus Tab.-active { color: $background; background: $primary; text-style: bold; }
    #status { padding: 0 1; height: auto; }
    #status.empty { display: none; }
    #rowcount { padding: 0 1; height: auto; }
    .soon { padding: 1 2; }

    #verdict { padding: 0 1; height: auto; text-style: bold; border-left: thick $primary; margin-bottom: 1; }
    #verdict.works { color: $success; border-left: thick $success; }
    #verdict.key { color: $warning; border-left: thick $warning; }
    #verdict.broken { color: $error; border-left: thick $error; }
    #ov_text, #ov_more, #ov_warn, #ov_checked, #ov_note { padding: 0 1; height: auto; }
    #ov_more, #ov_checked { color: $text-muted; }
    #ov_warn { color: $warning; margin-top: 1; }
    #ov_note { color: $success; }
    #buttons { layout: grid; grid-size: 2; grid-gutter: 0 1; height: auto; padding: 1 1 0 1; }
    #buttons.wide { grid-size: 4; }
    #buttons Button { width: auto; }
    #preview { margin: 1 1 0 1; height: 6; }
    #full_back { margin: 0 1; }
    #langs { height: auto; padding: 0 1; }
    #langs Button { margin-right: 1; }
    #code, #code_note { padding: 0 1; height: auto; }
    #code_note { color: $text-muted; margin-top: 1; }

    #footer { dock: bottom; height: auto; }
    #next { color: $primary; padding: 0 1; }
    #bar { height: auto; border-top: none; color: $text-muted; padding: 0 1; }
    #where { width: 1fr; height: auto; }
    #keys { width: auto; }
    """
    BINDINGS = [
        Binding("q", "quit_key", "quit"),
        Binding("question_mark", "help", "help"),
        Binding("f1", "help", "help"),
        Binding("h", "home", "home"),
        Binding("s", "settings", "settings"),
        Binding("slash", "focus_box", "box"),
        Binding("r", "refresh", "refresh"),
        Binding("escape", "back", "back"),
        *[Binding(str(n), f"tab({n})", f"tab {n}") for n in range(1, 5)],
    ]

    def __init__(self, cfg: Config, probe_view=None):
        super().__init__()
        self.cfg = cfg
        self.probe_view = probe_view or engine.probe_view  # tests pass a stub only when they need a slow or failing probe
        self.settings, self.first_launch = config.load_settings()
        self.lang = self.settings.language
        self.mode = "home"
        self.current: str | None = None  # a saved API name
        self.tried: str | None = None  # the last address typed on Home
        self.apis: list[engine.ApiSummary] = []
        self.info = engine.HomeInfo()
        self.key_text = ""
        self.where = "Home"
        self.result = None  # the ProbeResult on screen (a fresh probe, or the saved one)
        self.report_md = ""
        self.problem = ""  # the engine's plain sentence for a missing key
        self.note = ""  # "Loaded 5 rows." and the like
        self.busy = False
        self.full_report = False  # Simple mode showing the developer report for this one API
        self.rows: engine.Rows | None = None
        self._ticket = 0
        self._lock = threading.Lock()  # DuckDB: one connection at a time (a load writes, the screens read)

    @property
    def simple(self) -> bool:
        return self.settings.mode == "simple"

    # ---------- layout ----------

    def compose(self) -> ComposeResult:
        with ContentSwitcher(initial="home", id="switch"):
            with Vertical(id="home"):
                yield Static(f"≈≈≈≈ lakepull\n╰──╯ {__version__}", id="logo", markup=False)
                yield Static(f"data folder  {_short(self.cfg.data_dir)}", id="datadir", markup=False)
                yield Static(TAGLINE, id="tagline", markup=False)
                yield Static("", id="summary", markup=False)
                yield Static("", id="attention", markup=False)
                with Vertical(id="recent"):
                    yield Static("Recent", id="recent_title", markup=False)
                    yield Static("", id="recent_rows", markup=False)
                yield Static("", id="gap")
                yield Static("", id="hint", markup=False)
                with Horizontal(id="home_buttons"):
                    yield Button("Try the example", id="try_example", variant="primary")
                    yield Button("Settings", id="open_settings")
                yield HomeInput(placeholder="Paste an API URL, or type a saved API's name", id="box")
                yield Static(f"Try: {EXAMPLE_URL}", id="try", markup=False)
            with Horizontal(id="workspace"):
                yield ListView(id="sidebar")
                with TabbedContent(id="tabs", initial="report"):
                    with TabPane("1 Report", id="report"):
                        with VerticalScroll(id="report_scroll"):
                            yield Static("", id="status", markup=False)
                            with Vertical(id="overview"):
                                yield Static("", id="verdict", markup=False)
                                yield Static("", id="ov_text", markup=False)
                                with Vertical(id="buttons"):
                                    yield Button("Save this API", id="b_save", variant="primary", compact=True)
                                    yield Button("Load data now", id="b_load", variant="primary", compact=True)
                                    yield Button("See the data", id="b_see", compact=True)
                                    yield Button("Get the code", id="b_code", compact=True)
                                    yield Button("Full report", id="b_full", compact=True)
                                yield Static("", id="ov_note", markup=False)
                                yield DataTable(id="preview", show_cursor=False)
                                yield Static("", id="ov_more", markup=False)
                                yield Static("", id="ov_warn", markup=False)
                                yield Static("", id="ov_checked", markup=False)
                            with Vertical(id="full"):
                                yield Button("Back to the simple view", id="b_back", compact=True)
                                yield Markdown("", id="report_text")
                    with TabPane("2 Data", id="data"):
                        yield Static("", id="rowcount", markup=False)
                        yield DataTable(id="table")
                    with TabPane("3 Query", id="query"):
                        yield Static("Coming soon", classes="soon", markup=False)
                    with TabPane("4 Snippets", id="snippets"):
                        with VerticalScroll(id="code_scroll"):
                            with Horizontal(id="langs"):
                                for lang, name in LANG_NAMES.items():
                                    yield Button(name, id=f"lang_{lang}", compact=True)
                            yield Static("", id="code", markup=False)
                            yield Static("", id="code_note", markup=False)
        with Vertical(id="footer"):
            yield Static("", id="next", markup=False)
            with Horizontal(id="bar"):
                yield Static("", id="where", markup=False)
                yield Static("? help  q quit", id="keys", markup=False)

    def on_mount(self) -> None:
        self.register_theme(THEME)
        self.theme = "lakepull"
        self.query_one("#table", DataTable).cursor_type = "row"
        self.set_compact(self.size.height)
        self.refresh_view()
        self.go_home()
        if self.first_launch:
            self.show_welcome()

    def on_resize(self, event: events.Resize) -> None:
        self.set_compact(event.size.height)
        self.query_one("#buttons").set_class(event.size.width >= 100, "wide")
        if self.is_mounted and self.simple:
            self.refresh_view()

    def set_compact(self, height: int) -> None:
        self.query_one("#home").set_class(height < COMPACT_BELOW, "compact")

    # ---------- small helpers ----------

    def set_status(self, text: str) -> None:
        status = self.query_one("#status", Static)
        status.update(text)
        status.set_class(not text, "empty")

    def set_next(self, text: str) -> None:
        self.query_one("#next", Static).update(text)

    def set_bar(self, where: str, details: str = "") -> None:
        self.where = where
        self.query_one("#where", Static).update(f"{where}  ·  {details}" if details else where)

    def refresh_keys(self) -> None:
        quit_key = "ctrl+q" if isinstance(self.focused, Input) else "q"
        self.query_one("#keys", Static).update(f"? help  {quit_key} quit")

    def on_descendant_focus(self, event) -> None:
        self.refresh_keys()

    def on_descendant_blur(self, event) -> None:
        self.refresh_keys()

    def bar_for_api(self, name: str) -> None:
        api = next((a for a in self.apis if a.name == name), None)
        rows = plural(api.rows, "row") if api and api.rows is not None else "no data yet"
        self.set_bar(name, f"{rows}  ·  last run {ago(api.last_run) if api and api.last_run else 'never'}  ·  {self.key_text}")

    async def set_report(self, markdown: str) -> None:
        self.report_md = markdown
        await self.query_one("#report_text", Markdown).update(markdown)

    def set_data(self, rows: engine.Rows | None, message: str = "") -> None:
        self.rows = rows
        table = self.query_one("#table", DataTable)
        table.clear(columns=True)
        if rows:
            table.add_columns(*rows.columns)
            for row in rows.rows:
                table.add_row(*[_cell(v) for v in row])
            self.query_one("#rowcount", Static).update(f"{'Showing' if self.simple else 'showing'} {len(rows.rows)} of {rows.total} rows")
        else:
            self.query_one("#rowcount", Static).update(message)

    def show_matches(self, text: str) -> None:
        hint = self.query_one("#hint", Static)
        found = self.query_one("#box", HomeInput).matching(text)
        hint.update(f"saved: {', '.join(found[:6])}  (Up / Down to pick)" if found else "")

    def _locked(self, fn):
        with self._lock:
            return fn()

    async def db(self, fn, *args, **kw):
        """Run engine work that touches the database in a thread, one at a time."""
        return await asyncio.to_thread(self._locked, functools.partial(fn, *args, **kw))

    # ---------- what the workspace shows (one place, so a mode change can redraw without probing again) ----------

    def tab_order(self) -> list[str]:
        return TABS[self.settings.mode]

    def refresh_view(self) -> None:
        simple_mode = self.simple
        tabs = self.query_one("#tabs", TabbedContent)
        if simple_mode and tabs.active == "query":
            tabs.active = "report"
        for tab_id, label in LABELS[self.settings.mode].items():
            tabs.get_tab(tab_id).label = label
        (tabs.hide_tab if simple_mode else tabs.show_tab)("query")
        self.query_one("#overview").display = simple_mode and not self.full_report and not self.busy
        self.query_one("#full").display = not simple_mode or self.full_report
        self.query_one("#b_back").display = simple_mode
        if simple_mode:
            self.render_overview()
        self.render_code()
        self.refresh_next()

    def saved_rows(self) -> int:
        api = next((a for a in self.apis if a.name == self.current), None)
        return api.rows or 0 if api else 0

    def refresh_next(self) -> None:
        if self.mode != "workspace":
            return
        if self.busy:
            self.set_next("Next: wait a moment, lakepull is working on it.")
        elif self.simple:
            self.set_next("Next: press Back to the simple view to see the summary again." if self.full_report else simple.next_step(self.result, bool(self.current), self.saved_rows() > 0))
        else:
            self.set_next("Next: press 2 to see the data, 4 for code, or r to probe again." if self.current else "Next: press r to probe again, or h to go Home.")

    def render_overview(self) -> None:
        q = self.query_one
        r, saved = self.result, bool(self.current)
        for widget in ("#ov_more", "#ov_warn", "#ov_checked", "#preview"):
            q(widget).display = bool(r)
        show = {"b_save": simple.saveable(r) and not saved, "b_load": saved, "b_see": saved and self.saved_rows() > 0, "b_code": bool(r and r.snippets), "b_full": bool(self.report_md)}
        for button_id, on in show.items():
            q(f"#{button_id}").display = on
        q("#ov_note").update(self.note)
        if r is None:
            q("#verdict").update("")
            q("#ov_text").update("This API has not been checked yet. Press r to check it." if saved else "")
            return
        kind, line = simple.verdict(r)
        verdict = q("#verdict", Static)
        verdict.update(line)
        for k in ("works", "key", "broken"):
            verdict.set_class(k == kind, k)
        q("#ov_text").update(simple.why(r, self.problem))
        width = max(30, self.size.width - 24 - 8)
        cols, rows, hidden = simple.preview(r, width)
        table = q("#preview", DataTable)
        table.clear(columns=True)
        if cols:
            table.add_columns(*cols)
            table.add_rows(rows)
        table.display = bool(cols)
        table.styles.height = len(rows) + 1
        q("#ov_more").update(simple.more_line(r, len(rows), hidden))
        q("#ov_warn").update("\n".join(f"Heads up: {w}" for w in simple.warnings(r)))
        q("#ov_checked").update(simple.checked(r))

    def render_code(self) -> None:
        q = self.query_one
        r = self.result
        for lang in LANG_NAMES:
            q(f"#lang_{lang}", Button).variant = "primary" if lang == self.lang else "default"
        if r and r.snippets:
            q("#code").update(r.snippets[self.lang])
            q("#code_note").update("Copy this into a file and run it. Pick another language with the buttons above.")
        else:
            q("#code").update("")
            q("#code_note").update("No code yet. Check an API first: paste its address on Home, or press r when one is open.")

    # ---------- Home ----------

    def go_home(self) -> None:
        self.mode = "home"
        self.query_one("#switch", ContentSwitcher).current = "home"
        self.set_bar("Home")
        self.set_next(NEXT_HOME)
        self.query_one("#box", HomeInput).focus()
        self.refresh_keys()
        self.load_home()

    @work(exclusive=True, group="home")
    async def load_home(self) -> None:
        try:
            apis, info = await self.db(lambda: (engine.list_apis(self.cfg), engine.home_info(self.cfg)))
            problem = ""
        except Exception as err:  # noqa: BLE001 - Home shows a sentence, not a traceback
            apis, info, problem = [], engine.HomeInfo(), _plain(err)
        self.apis, self.info = apis, info
        summary = self.query_one("#summary", Static)
        if problem:
            summary.update(problem)
        elif not info.saved:
            summary.update("No saved APIs yet. Paste an address below to see what it returns.")
        else:
            attention = f"{len(info.attention)} need{'s' if len(info.attention) == 1 else ''} attention" if info.attention else "nothing needs attention"
            summary.update(f"{plural(info.saved, 'saved API')}  ·  {plural(info.rows, 'row')}  ·  {attention}")
        if self.mode == "home":
            self.set_next(NEXT_HOME_SAVED if info.saved else NEXT_HOME)
        self.query_one("#attention", Static).update("\n".join(f"! {n}: {why}" for n, why in info.attention[:3]))
        self.query_one("#recent").set_class(not info.recent, "none")  # a class, not .display: an inline style would beat the compact rule
        self.query_one("#recent_rows", Static).update("\n".join(f"{r.name:<16}{r.what:<34}{ago(r.when)}" for r in info.recent))

    def submit_home(self, value: str) -> None:
        value = value.strip()
        hint = self.query_one("#hint", Static)
        if not value:
            return
        if value.lower().startswith(("http://", "https://")):
            self.enter_workspace(None, value)
        elif value.lower() in {a.name for a in self.apis}:
            self.enter_workspace(value.lower(), None)
        else:
            names = ", ".join(a.name for a in self.apis)
            hint.update(f"Not an address or a saved name. Paste a URL that starts with http:// or https://" + (f", or type one of: {names}." if names else "."))

    def try_example(self) -> None:
        self.enter_workspace(None, EXAMPLE_URL)

    @work(exclusive=True, group="enter")
    async def enter_workspace(self, name: str | None, url: str | None) -> None:
        self.mode = "workspace"
        self.current, self.tried = name, url
        self.result, self.note, self.full_report = None, "", False
        self.query_one("#hint", Static).update("")
        self.query_one("#switch", ContentSwitcher).current = "workspace"
        self.query_one("#tabs", TabbedContent).active = "report"
        await self.fill_sidebar(name)
        self.query_one("#sidebar", ListView).focus()
        if name:
            self.open_api(name)
        else:
            self.set_data(None, "Select a saved API to see its rows.")
            self.probe(url, None)

    async def fill_sidebar(self, selected: str | None) -> None:
        box = self.query_one("#sidebar", ListView)
        await box.clear()
        items = [ListItem(Label("Home", markup=False), name=HOME_ITEM), ListItem(Label("Saved APIs", markup=False), classes="heading", disabled=True)]
        items += [ListItem(Label(a.name, markup=False), name=a.name) for a in self.apis] or [ListItem(Label("none yet", markup=False), classes="heading", disabled=True)]
        await box.extend(items)
        names = [a.name for a in self.apis]
        box.index = 2 + names.index(selected) if selected in names else None

    # ---------- actions ----------

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        if isinstance(self.screen, ModalScreen):  # a window is open: only Ctrl+Q reaches the app
            return action == "quit"
        if action == "tab":
            return self.mode == "workspace" and parameters[0] <= len(self.tab_order())
        if action == "refresh":
            return self.mode == "workspace"
        if action == "home":
            return self.mode == "workspace"
        if action == "focus_box":
            return self.mode == "home"
        return True

    def action_quit_key(self) -> None:
        self.exit()

    def action_help(self) -> None:
        if not isinstance(self.screen, ModalScreen):
            self.push_screen(HelpScreen())

    def action_settings(self) -> None:
        if not isinstance(self.screen, ModalScreen):
            self.push_screen(SettingsScreen())

    def show_welcome(self) -> None:
        if not isinstance(self.screen, WelcomeScreen):
            self.push_screen(WelcomeScreen())

    def finish_welcome(self, mode: str | None) -> None:
        """The welcome ended (answered or skipped): write settings.toml, so it is not shown again."""
        self.first_launch = False
        self.apply_settings(replace(self.settings, mode=mode or self.settings.mode))

    def apply_settings(self, new: Settings) -> None:
        """Save and show at once: no probing again, the screens redraw from what is already loaded."""
        self.settings = new
        self.lang = new.language
        config.save_settings(new)
        self.refresh_view()

    def action_home(self) -> None:
        self.go_home()

    def action_focus_box(self) -> None:
        self.query_one("#box", HomeInput).focus()

    def action_back(self) -> None:
        if self.mode == "home":
            self.set_focus(None)  # leaves the box, so q and ? work
        elif self.query_one("#sidebar", ListView).has_focus:
            self.go_home()
        else:
            self.query_one("#sidebar", ListView).focus()

    def action_tab(self, n: int) -> None:
        tab = self.tab_order()[n - 1]
        self.query_one("#tabs", TabbedContent).active = tab
        target = {"report": "#report_scroll", "data": "#table", "snippets": "#code_scroll"}.get(tab)
        if target:
            self.query_one(target).focus()

    def action_refresh(self) -> None:
        if self.current:
            self.probe(None, self.current)
        elif self.tried:
            self.probe(self.tried, None)

    # ---------- events ----------

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        name = event.item.name
        if name == HOME_ITEM:
            self.go_home()
        elif name:
            self.current, self.tried = name, None
            self.query_one("#tabs", TabbedContent).active = "report"
            self.open_api(name)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "box":
            self.submit_home(event.value)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        which = event.button.id or ""
        if which == "try_example":
            self.try_example()
        elif which == "open_settings":
            self.action_settings()
        elif which == "b_save":
            self.push_screen(SaveDialog(engine.suggest_name(self.tried or "")), self.after_save)
        elif which == "b_load":
            self.load_data()
        elif which == "b_see":
            self.action_tab(2)
        elif which == "b_code":
            self.query_one("#tabs", TabbedContent).active = "snippets"
            self.query_one("#code_scroll").focus()
        elif which in ("b_full", "b_back"):
            self.full_report = which == "b_full"
            self.refresh_view()
        elif which.startswith("lang_"):
            self.lang = which.removeprefix("lang_")
            self.render_code()

    # ---------- workers (nothing slow runs on the screen's own thread) ----------

    @work(exclusive=True, group="probe")
    async def probe(self, url: str | None, name: str | None) -> None:
        ticket = self._ticket = self._ticket + 1
        shown = name or url
        if name:
            self.bar_for_api(name)
        else:
            self.set_bar(f"trying {engine.url_host(url)}", "not saved")
        self.busy, self.result, self.note, self.problem = True, None, "", ""
        self.set_status(f"{'Checking' if self.simple else 'Probing'} {shown} ...")
        await self.set_report("")
        self.refresh_view()
        try:
            view = await asyncio.to_thread(self.probe_view, self.cfg, url or "", name)
        except Exception as err:  # noqa: BLE001 - the screen shows a sentence, not a traceback
            if ticket == self._ticket:
                self.busy = False
                self.set_status(_plain(err))
                self.refresh_view()
            return
        if ticket != self._ticket:
            return
        self.busy, self.result, self.problem = False, view.result, view.problem
        self.set_status("" if self.simple else view.problem)
        await self.set_report(view.markdown)
        self.refresh_view()

    @work(exclusive=True, group="open")
    async def open_api(self, name: str, note: str = "") -> None:
        ticket = self._ticket = self._ticket + 1
        self.key_text = ""
        self.bar_for_api(name)
        self.busy, self.result, self.note, self.problem, self.full_report = True, None, note, "", False
        self.set_status("Fetching ...")
        self.set_data(None, "Fetching ...")
        await self.set_report("")
        self.refresh_view()
        try:
            text = await asyncio.to_thread(engine.saved_report, self.cfg, name)
        except Exception as err:  # noqa: BLE001
            text, report_problem = None, _plain(err)
        else:
            report_problem = "" if text else "No report yet, press r to probe"
        saved_probe = await asyncio.to_thread(engine.saved_probe, self.cfg, name)
        try:
            rows = await self.db(engine.get_rows, self.cfg, name, MAX_ROWS)
            data_problem = ""
        except Exception as err:  # noqa: BLE001
            rows, data_problem = None, _plain(err)
        try:
            key_text = await asyncio.to_thread(engine.key_state, name)
        except Exception:  # noqa: BLE001 - the key line is a convenience
            key_text = "key unknown"
        if ticket != self._ticket:
            return
        self.busy, self.result, self.key_text = False, saved_probe, key_text
        self.bar_for_api(name)
        self.set_status("" if self.simple and not report_problem.startswith("Something") else report_problem)
        await self.set_report(text or "")
        self.set_data(rows, data_problem)
        self.refresh_view()

    async def save_named(self, name: str) -> str:
        """Called by the Save dialog. Returns a plain sentence when the save did not happen, "" when it did."""
        result, url = self.result, self.tried
        if not name:
            return "Type a name first."
        if name in {a.name for a in self.apis}:
            return "You already have an API with that name. Pick another name."
        try:
            await self.db(engine.save_api, self.cfg, name, url or "", probe_fn=lambda *a, **k: result)  # the probe the user is looking at, not another request
        except Exception as err:  # noqa: BLE001
            return _plain(err)
        return ""

    def after_save(self, name: str | None) -> None:
        if name:
            self.finish_save(name)

    @work(exclusive=True, group="enter")
    async def finish_save(self, name: str) -> None:
        self.apis = await self.db(engine.list_apis, self.cfg)
        self.current, self.tried = name, None
        await self.fill_sidebar(name)
        self.open_api(name, f"Saved as {name}.")

    @work(exclusive=True, group="load")
    async def load_data(self) -> None:
        name = self.current
        if not name:
            return
        self.note = ""
        self.set_status(f"Loading {name} ...")
        try:
            done = await self.db(engine.run_api, self.cfg, name, quiet=True)
            self.apis = await self.db(engine.list_apis, self.cfg)
            rows = await self.db(engine.get_rows, self.cfg, name, MAX_ROWS)
        except Exception as err:  # noqa: BLE001
            self.set_status("")
            self.note = _plain(err)
        else:
            self.set_status("")
            self.note = f"Loaded {plural(done.new + done.updated, 'row')}."
            self.set_data(rows)
            self.bar_for_api(name)
        self.refresh_view()

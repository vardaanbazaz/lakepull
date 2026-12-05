"""Textual app: a Home dashboard (one card per saved API, and a box for an address or a name) and a workspace (sidebar + tabs Report / Data / Query / Snippets).
Network and database work runs in workers."""

import asyncio
import functools
import math
import threading
from decimal import Decimal
from dataclasses import replace
from pathlib import Path

from textual import events, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, ScrollableContainer, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.theme import Theme
from rich.text import Text
from textual.widgets import Button, ContentSwitcher, DataTable, Input, Label, ListItem, ListView, Markdown, OptionList, RadioButton, RadioSet, SelectionList, Static, TabbedContent, TabPane

from lakepull import ask, config, engine, keys
from lakepull.config import Config, Settings
from lakepull.errors import LakepullError
from lakepull.redact import scrub
from lakepull.text import plural
from lakepull.tui import simple
from lakepull.tui.simple import ago  # noqa: F401 - the tests import it from here

EXAMPLE_URL = "https://api.postalpincode.in/pincode/110001"  # needs no key
MAX_ROWS = 50
MAX_COLS = 6  # the Data tab shows at most this many columns at once
TABS = ["report", "data", "query", "snippets"]  # key 1, 2, 3, 4 open these tabs, in both modes
LABELS = {
    "developer": {"report": "1 Report", "data": "2 Data", "query": "3 Query", "snippets": "4 Snippets"},
    "simple": {"report": "1 Overview", "data": "2 Data", "query": "3 Ask", "snippets": "4 Code"},
}
HOME_ITEM = "@home"  # the sidebar's Home entry; cannot be an API name
LANG_NAMES = {"python": "Python", "javascript": "JavaScript", "curl": "curl"}
NEXT_HOME = "Next: paste an API address and press Enter, or press Try the example."
NEXT_HOME_SAVED = "Next: press Open on a card, or type a name or an address and press Enter."
# card status word -> (mark, colour class); the colour classes are the verdict's, so the same state has the same colour everywhere
STATUS = {"Working": ("✓", "works"), "Not working": ("✗", "broken"), "Needs a key": ("!", "key"), "Not checked": ("!", "unchecked")}
EMPTY_CARD = (
    "Paste the address of an API in the box below and press Enter to see what it sends back. "
    "Save it from there and it gets a card here.\n\nNever used an API? Press Try the example."
)

ACCENT = "#5eead4"
# Three shades: the screen, a panel on it (windows, cards, the verdict), and a raised block (secondary buttons, boxes, lists) that shows on both
# ($raised and friends are set at the top of the style sheet).
THEME = Theme(
    name="lakepull",
    primary=ACCENT,
    secondary=ACCENT,
    accent=ACCENT,
    success="#86d97a",  # Working / works: green, set so it is not the accent
    warning="#f2c14e",  # Needs a key
    error="#f07a7a",  # Not working
    background="#13161b",
    surface="#13161b",
    panel="#1c2129",
    foreground="#d6dbe3",
    dark=True,
)
NOTHING = "nothing (all rows together)"  # the "Grouped by?" choice that groups nothing

HELP = [  # (heading, [(keys, what they do)]): one line each, so the help reads as two columns at 80 columns
    ("Home", [
        ("Enter", "open what is in the box: an address or a saved name"),
        ("Up / Down", "in the box: pick a saved name that matches"),
        ("Up", "with an empty box: go to the cards"),
        ("arrow keys", "on the cards: move between them and their buttons"),
        ("Esc", "leave the box (then q quits and / comes back)"),
    ]),
    ("Workspace", [
        ("1 2 3 4", "the tabs, from left to right"),
        ("r", "check the API again"),
        ("Esc", "back to the sidebar; Esc again goes Home"),
        ("h", "Home"),
    ]),
    ("Data tab", [
        ("Up / Down", "move between rows"),
        ("Enter", "show the whole row"),
        ("Left / Right", "show the next or the previous column"),
        ("c", "choose which columns to show"),
    ]),
    ("Ask / Query tab", [
        ("Enter", "pick a question; in the SQL box, run it"),
    ]),
    ("Everywhere", [
        ("arrow keys", "on a button: move to the next one; Enter presses"),
        ("PgUp / PgDn", "scroll long pages (also Home, End, the wheel)"),
        ("Tab", "the next part of the screen (Shift+Tab: back)"),
        ("s", "settings: mode and code language"),
        ("? or F1", "this help (? is typed when the box has text)"),
        ("q", "quit (Ctrl+Q works inside a box too)"),
    ]),
]
KEY_WIDTH = 14


def help_text() -> Text:
    out = Text()
    for i, (heading, lines) in enumerate(HELP):
        out.append(("\n" if i else "") + heading + "\n", style=f"bold {ACCENT}")
        for key, what in lines:
            out.append(f"{key:<{KEY_WIDTH}}{what}\n")
    out.rstrip()
    return out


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


def _shown(value) -> str:
    """An answer's cell: numbers with decimals rounded to 2 for reading (the SQL and the data keep every digit)."""
    return f"{value:.2f}" if isinstance(value, (float, Decimal)) and math.isfinite(value) else _cell(value)


def _short(path: Path) -> str:
    text, home = str(path), str(Path.home())
    return "~" + text[len(home):] if text.startswith(home + "/") else text


class Line(Static):
    """A message line that takes no room while it is empty (an empty Static still takes a line, which left double gaps)."""

    def __init__(self, content="", **kw):
        super().__init__(content, markup=False, **kw)
        self.set_class(not content, "-empty")

    def update(self, content="", **kw) -> None:
        super().update(content, **kw)
        self.set_class(not str(content), "-empty")


def fill_table(table: DataTable, cols: list[str], rows: list[list[str]]) -> None:
    """A small read-only preview: column widths set from the text, so nothing is cut while the table is still being laid out."""
    table.clear(columns=True)
    for i, c in enumerate(cols):
        table.add_column(c, width=max([len(c)] + [len(r[i]) for r in rows]))
    table.add_rows(rows)
    table.styles.height = len(rows) + 1


class Btn(Button):
    """Every button: arrow keys move to the nearest button or widget that way (app.action_move), Enter presses."""

    BINDINGS = [Binding(k, f"app.move('{k}')", show=False) for k in ("left", "right", "up", "down")]


class DataView(DataTable):
    """The Data tab's table: Left / Right show the next or previous column instead of moving a cell cursor."""

    BINDINGS = [Binding("left", "app.shift_cols(-1)", show=False), Binding("right", "app.shift_cols(1)", show=False)]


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
        if step < 0 and not self.value.strip() and not self._matches:  # nothing to walk through: go up to the cards
            self.app.focus_last_card()
            return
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

    def compose(self) -> ComposeResult:
        with Vertical(classes="window wide"):
            with VerticalScroll(id="help_scroll"):
                yield Static(help_text(), id="help_text")
            yield Static("Esc, q or ? closes this help.", classes="dim gap", markup=False)
            with Horizontal(classes="row"):
                yield Btn("Show the welcome again", id="h_welcome")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss()
        self.app.show_welcome()


class WelcomeScreen(ModalScreen):
    """Three steps, shown on the first launch (and again from Help or Settings). Skip is on every step; every way out lands on the dashboard.
    Step 2 probes the example right here and shows its verdict and 3 rows; Save this example makes it a card."""

    BINDINGS = [Binding("escape", "skip", show=False)]
    SHOWN = {0: ("w_next", "w_skip"), 1: ("w_example", "w_save", "w_next", "w_skip"), 2: ("w_simple", "w_dev", "w_skip")}

    def __init__(self):
        super().__init__()
        self.step = 0
        self.result = None  # the example's ProbeResult, once tried
        self.saved = False

    def compose(self) -> ComposeResult:
        with Vertical(classes="window"):
            yield Static("", id="w_step", classes="dim", markup=False)
            yield Static("", id="w_text", markup=False)
            yield Static("", id="w_verdict", classes="verdict", markup=False)
            yield DataTable(id="w_preview", show_cursor=False)
            yield Line(id="w_note")
            with Horizontal(id="w_buttons", classes="row"):
                yield Btn("Next", id="w_next", variant="primary")
                yield Btn("Try an example", id="w_example", variant="primary")
                yield Btn("Save this example", id="w_save", variant="primary")
                yield Btn("Yes, keep it simple", id="w_simple", variant="primary")
                yield Btn("No, show me all", id="w_dev")
                yield Btn("Skip", id="w_skip")

    def on_mount(self) -> None:
        self.show_step()

    def show_step(self) -> None:
        q = self.query_one
        tried = self.step == 1 and self.result is not None
        hide = {"w_example"} if tried else {"w_save"}
        if tried and (self.saved or not simple.saveable(self.result)):
            hide.add("w_save")
        q("#w_step", Static).update(f"Welcome  ·  step {self.step + 1} of {len(WELCOME)}")
        q("#w_text", Static).update(WELCOME[self.step])
        for button in self.query("#w_buttons Button"):
            button.display = button.id in self.SHOWN[self.step] and button.id not in hide
        q("#w_verdict").display = self.step == 1 and bool(str(q("#w_verdict", Static).render()))
        q("#w_preview").display = tried and q("#w_preview", DataTable).row_count > 0
        first = next(b for b in self.SHOWN[self.step] if b not in hide)
        q(f"#{first}", Button).focus()

    def action_skip(self) -> None:
        self.dismiss()
        self.app.finish_welcome(None)

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        which = event.button.id
        if which == "w_skip":
            self.action_skip()
        elif which == "w_next":
            self.step += 1
            self.show_step()
        elif which == "w_example":
            self.try_example()
        elif which == "w_save":
            await self.save_example()
        else:
            self.dismiss()
            self.app.finish_welcome("simple" if which == "w_simple" else "developer")

    @work(exclusive=True)
    async def try_example(self) -> None:
        verdict = self.query_one("#w_verdict", Static)
        verdict.update("Checking the example ...")
        self.show_step()
        try:
            view = await asyncio.to_thread(self.app.probe_view, self.app.cfg, EXAMPLE_URL, None)
        except Exception as err:  # noqa: BLE001 - the window shows a sentence, not a traceback
            verdict.update(_plain(err))
            return
        self.result = r = view.result
        kind, line = simple.verdict(r)
        verdict.update(line)
        for k in ("works", "key", "broken"):
            verdict.set_class(k == kind, k)
        cols, rows, _ = simple.preview(r, 56)
        fill_table(self.query_one("#w_preview", DataTable), cols, rows[:3])
        self.show_step()

    async def save_example(self) -> None:
        name = engine.suggest_name(EXAMPLE_URL)
        problem = await self.app.save_named(name, self.result, EXAMPLE_URL)
        self.saved = not problem
        note = self.query_one("#w_note", Static)
        note.update(problem or f"Saved as {name}. It will be on your dashboard.")
        note.set_class(bool(problem), "bad")
        self.show_step()


class SettingsScreen(ModalScreen):
    BINDINGS = [Binding("escape", "dismiss", show=False)]

    def compose(self) -> ComposeResult:
        cur: Settings = self.app.settings
        with VerticalScroll(classes="window"):
            yield Static("Settings", classes="title", markup=False)
            yield Static("How much to show", markup=False)
            with RadioSet(id="mode_set"):
                yield RadioButton("Simple: plain words", id="m_simple", value=cur.mode == "simple")
                yield RadioButton("Developer: every detail", id="m_developer", value=cur.mode == "developer")
            yield Static("Code language", markup=False)
            with RadioSet(id="lang_set"):
                for lang, name in LANG_NAMES.items():
                    yield RadioButton(name, id=f"l_{lang}", value=cur.language == lang)
            yield Static(f"Data folder: {_short(self.app.cfg.data_dir)}", classes="dim", markup=False)
            with Horizontal(classes="row", id="s_buttons"):
                yield Btn("Close", id="s_close", variant="primary")
                yield Btn("Show the welcome again", id="s_welcome")
            yield Static("Changes apply right away. Press Close when you are done.", classes="dim gap", markup=False)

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

    def __init__(self, suggestion: str):
        super().__init__()
        self.suggestion = suggestion

    def compose(self) -> ComposeResult:
        with Vertical(classes="window"):
            yield Static("Save this API", classes="title", markup=False)
            yield Static("Pick a short name for it: small letters, numbers and _ only. You will use the name to find it again.", classes="para", markup=False)
            yield Input(value=self.suggestion, id="save_name")
            yield Line(id="save_err")
            with Horizontal(id="save_buttons", classes="row"):
                yield Btn("Save", id="save_ok", variant="primary")
                yield Btn("Cancel", id="save_cancel")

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


class KeyDialog(ModalScreen):
    """Add a key: what a key is, a hidden box, Save key / Cancel. The key goes straight to app.add_key and is never shown or kept here."""

    BINDINGS = [Binding("escape", "dismiss", show=False)]

    def __init__(self, host: str, keychain: bool, title: str = "Add a key"):
        super().__init__()
        self.host, self.keychain, self.title_text = host, keychain, title
        self.working = False

    def compose(self) -> ComposeResult:
        var = keys.env_var(self.host)
        site = self.host or "the API's website"
        with VerticalScroll(classes="window"):
            yield Static(self.title_text, classes="title", markup=False)
            yield Static("A key is a private password that an API gives you, so it knows who is asking.", classes="para", markup=False)
            yield Static(f"Most APIs give one for free when you sign up on their website. Look for \"API\", \"Developers\" or \"Get a key\" on {site}.", classes="para", markup=False)
            if self.keychain:
                yield Static(f"lakepull keeps it in your computer's keychain, for every API on {self.host}. It is never shown or written to a file.", classes="dim para", markup=False)
            else:
                yield Static(
                    f"This computer has no keychain, so lakepull cannot keep a key. It can still try the key once. To use it every time, set the environment variable {var} before you start lakepull, for example: export {var}=your-key",
                    classes="dim para",
                    markup=False,
                )
            yield Input(password=True, placeholder="Paste the key here", id="key_value")
            yield Line(id="key_wait", classes="dim")
            yield Line(id="key_err")
            with Horizontal(classes="row", id="key_buttons"):
                yield Btn("Save key" if self.keychain else "Use key once", id="key_ok", variant="primary")
                yield Btn("Cancel", id="key_cancel")

    def on_mount(self) -> None:
        self.query_one("#key_value", Input).focus()

    async def try_save(self) -> None:
        if self.working:
            return
        box = self.query_one("#key_value", Input)
        self.working = True
        self.query_one("#key_err", Static).update("")
        self.query_one("#key_wait", Static).update("Checking the key with the server ...")
        problem = await self.app.add_key(box.value)
        self.working = False
        self.query_one("#key_wait", Static).update("")
        if problem:
            self.query_one("#key_err", Static).update(problem)
        else:
            box.value = ""
            self.dismiss(True)

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        await self.try_save()

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "key_ok":
            await self.try_save()
        else:
            self.dismiss(False)


class AskDialog(ModalScreen):
    """A ready-made question's choices, one step at a time: a list to pick from (Enter picks), or a box for some text.
    A step is (question, [(label, value)]) or (question, None) for text. Returns the answers in order, or None."""

    BINDINGS = [Binding("escape", "dismiss", show=False)]

    def __init__(self, steps: list[tuple[str, list[tuple[str, str | None]] | None]]):
        super().__init__()
        self.steps, self.answers = steps, []

    def compose(self) -> ComposeResult:
        with Vertical(classes="window"):
            yield Static("", id="ask_step", classes="dim", markup=False)
            yield Static("", id="ask_q", classes="title", markup=False)
            yield OptionList(id="ask_list")
            yield Input(id="ask_text")
            yield Line(id="ask_err")
            with Horizontal(classes="row", id="ask_buttons"):
                yield Btn("Next", id="ask_ok", variant="primary")
                yield Btn("Cancel", id="ask_cancel")

    def on_mount(self) -> None:
        self.show_step()

    def show_step(self) -> None:
        q, at = self.query_one, len(self.answers)
        question, options = self.steps[at]
        q("#ask_step", Static).update(f"Step {at + 1} of {len(self.steps)}")
        q("#ask_step").display = len(self.steps) > 1
        q("#ask_q", Static).update(question)
        q("#ask_err", Static).update("")
        q("#ask_ok", Button).label = "Ask" if at == len(self.steps) - 1 else "Next"
        choices, box = q("#ask_list", OptionList), q("#ask_text", Input)
        choices.display, box.display = options is not None, options is None
        if options is None:
            box.value = ""
            box.focus()
        else:
            choices.clear_options()
            choices.add_options([label for label, _ in options])
            choices.highlighted = 0
            choices.focus()

    def go(self) -> None:
        _, options = self.steps[len(self.answers)]
        if options is None:
            text = self.query_one("#ask_text", Input).value.strip()
            if not text:
                self.query_one("#ask_err", Static).update("Type what to look for.")
                return
            self.answers.append(text)
        else:
            self.answers.append(options[self.query_one("#ask_list", OptionList).highlighted or 0][1])
        if len(self.answers) == len(self.steps):
            self.dismiss(self.answers)
        else:
            self.show_step()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.go()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.go()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.go() if event.button.id == "ask_ok" else self.dismiss(None)


class RemoveKeyDialog(ModalScreen):
    """Ask before deleting a host's key: every saved API on that website shares it. Returns True to remove."""

    BINDINGS = [Binding("escape", "dismiss", show=False)]

    def __init__(self, host: str, others: list[str]):
        super().__init__()
        self.host, self.others = host, others

    def compose(self) -> ComposeResult:
        if self.others:
            names = ", ".join(self.others[:5]) + (f" and {len(self.others) - 5} more" if len(self.others) > 5 else "")
            shared = f"Every saved API on {self.host} shares this one key, so {names} will lose it too."
        else:
            shared = f"No other saved API uses the key of {self.host}."
        with Vertical(classes="window"):
            yield Static("Remove the key?", classes="title", markup=False)
            yield Static(f"lakepull deletes the key for {self.host} from your keychain. You can add it again later.", classes="para", markup=False)
            yield Static(shared, markup=False)
            with Horizontal(classes="row", id="rk_buttons"):
                yield Btn("Remove key", id="rk_ok", variant="primary")
                yield Btn("Cancel", id="rk_cancel")

    def on_mount(self) -> None:
        self.query_one("#rk_cancel").focus()  # removing is one more key press away

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "rk_ok")


class RecordDialog(ModalScreen):
    """One row of the Data tab as a "field: value" list. Esc closes."""

    BINDINGS = [Binding("escape", "dismiss", show=False)]

    def __init__(self, title: str, columns: list[str], values: tuple):
        super().__init__()
        self.title_text = title
        width = min(24, max(map(len, columns)))
        self.lines = "\n".join(f"{c:<{width}}  {'' if v is None else v}" for c, v in zip(columns, values))

    def compose(self) -> ComposeResult:
        with Vertical(classes="window wide"):
            yield Static(self.title_text, classes="title", markup=False)
            with ScrollableContainer(id="record_scroll"):
                yield Static(self.lines, id="record_text", markup=False)  # long values scroll sideways, a line never wraps
            yield Static("Arrow keys or PgUp / PgDn scroll. Esc closes.", classes="dim", markup=False)

    def on_mount(self) -> None:
        self.query_one("#record_scroll").focus()


class ColumnsDialog(ModalScreen):
    """A checklist of the Data tab's columns. Space or Enter turns one on or off; Esc or Done applies."""

    BINDINGS = [Binding("escape", "done", show=False)]

    def __init__(self, columns: list[str], chosen: list[str]):
        super().__init__()
        self.columns, self.chosen = columns, chosen

    def compose(self) -> ComposeResult:
        with Vertical(classes="window"):
            yield Static("Columns to show", classes="title", markup=False)
            yield SelectionList[str](*[(c, c, c in self.chosen) for c in self.columns], id="col_list")
            yield Line(id="col_err")
            yield Static("Space or Enter turns a column on or off. Esc or Done when finished.", classes="dim", markup=False)
            with Horizontal(classes="row"):
                yield Btn("Done", id="col_done", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#col_list").focus()

    def action_done(self) -> None:
        picked = self.query_one("#col_list", SelectionList).selected
        if not picked:
            self.query_one("#col_err", Static).update("Pick at least one column.")
            return
        self.dismiss([c for c in self.columns if c in picked])

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_done()


class LakepullApp(App):
    # The one style sheet. Boxes are background colour and spaces, never line characters; the only line is the sidebar's edge.
    # Buttons: one line, 2 spaces each side (padding 1 + line-pad 1), 1 space apart. Primary = accent block, dark text; secondary = raised block; focus = light block, dark text.
    # Panels (windows, cards, the verdict) = $panel block with 1 line / 2 columns of padding.
    CSS = """
    $raised: #2a313c;
    $raised-hover: #343c49;
    $panel-focus: #222833;
    $scrim: #0b0d11;
    $muted-bar: #3a4250;
    Screen { background: $background; }
    * { scrollbar-size-vertical: 1; scrollbar-size-horizontal: 1; scrollbar-color: $muted-bar; scrollbar-color-hover: $text-muted; scrollbar-color-active: $text-muted; scrollbar-background: $background; scrollbar-background-hover: $background; scrollbar-background-active: $background; scrollbar-corner-color: $background; }
    .window, .window * { scrollbar-background: $panel; scrollbar-background-hover: $panel; scrollbar-background-active: $panel; scrollbar-corner-color: $panel; }
    .dim { color: $text-muted; }
    Line.-empty { display: none; }
    .title { text-style: bold; color: $accent; height: auto; margin-bottom: 1; }
    .row { height: auto; }
    .gap { margin-top: 1; height: auto; }
    .para { margin-bottom: 1; height: auto; }

    Button, Button.-style-default, Button.-style-default.-textual-compact {
        height: 1; min-width: 0; width: auto; padding: 0 1; line-pad: 1; margin: 0 1 0 0; border: none; text-style: bold;
        background: $raised; color: $foreground; background-tint: transparent; tint: transparent;
    }
    Button:hover, Button.-style-default:hover { background: $raised-hover; border: none; }
    Button.-primary, Button.-style-default.-primary { background: $accent; color: $background; border: none; }
    Button.-primary:hover, Button.-style-default.-primary:hover { background: $accent 85%; }
    Button.-active, Button.-style-default.-active, Button.-style-default.-primary.-active { tint: transparent; border: none; }
    Button:focus, Button.-style-default:focus, Button.-style-default.-primary:focus { background: $foreground; color: $background; text-style: bold; background-tint: transparent; }

    Input, Input:focus { height: 1; border: none; background: $raised; padding: 0 1; background-tint: transparent; }
    Input:focus { background: $raised-hover; }
    Input > .input--placeholder { color: $text-muted; }
    #box { height: 3; padding: 1 2; }

    ListView { background: transparent; }
    ListView > ListItem { background: transparent; color: $foreground; }
    ListView > ListItem.heading { color: $text-muted; text-style: bold; margin-top: 1; }
    ListView > ListItem.-highlight { background: transparent; color: $accent; text-style: bold; }
    ListView:focus > ListItem.-highlight { background: $foreground; color: $background; text-style: bold; }

    #ask_list, #ask_list:focus { background: $raised; border: none; height: auto; max-height: 10; padding: 0; background-tint: transparent; }
    #ask_list > .option-list--option { padding: 0 1; }
    #ask_list > .option-list--option-highlighted { background: $raised-hover; color: $accent; text-style: bold; }
    #ask_list:focus > .option-list--option-highlighted { background: $foreground; color: $background; text-style: bold; }
    #ask_list > .option-list--option-hover { background: $raised-hover; }

    TabbedContent, TabPane, Tabs, ContentTabs { background: transparent; }
    Tab { color: $text-muted; }
    Tab:hover { color: $foreground; }
    Tab.-active { color: $accent; text-style: bold; background: transparent; }
    Tabs:focus Tab.-active { color: $background; background: $foreground; text-style: bold; }
    Underline > .underline--bar { color: $accent; background: transparent; }

    DataTable { background: transparent; }
    DataTable > .datatable--header { background: transparent; color: $accent; text-style: bold; }
    DataTable > .datatable--cursor { background: $raised; color: $foreground; text-style: none; }
    DataTable:focus > .datatable--cursor { background: $foreground; color: $background; text-style: bold; }
    DataTable > .datatable--hover { background: $raised 50%; }
    DataTable > .datatable--header-hover { background: transparent; }

    SelectionList, SelectionList:focus { background: transparent; border: none; height: auto; max-height: 14; padding: 0; background-tint: transparent; }
    SelectionList > .option-list--option-highlighted { background: transparent; color: $accent; text-style: bold; }
    SelectionList:focus > .option-list--option-highlighted { background: $foreground; color: $background; text-style: bold; }
    SelectionList > .selection-list--button { background: $raised; color: $raised; }
    SelectionList > .selection-list--button-selected { background: $raised; color: $accent; text-style: bold; }
    SelectionList > .selection-list--button-highlighted { background: $raised; color: $raised; }
    SelectionList > .selection-list--button-selected-highlighted { background: $raised; color: $accent; }

    RadioSet { height: auto; border: none; background: transparent; padding: 0; margin-bottom: 1; }
    RadioSet:focus { border: none; background-tint: transparent; }
    ToggleButton > .toggle--button { color: $raised; background: $raised; }
    ToggleButton.-on > .toggle--button { color: $accent; background: $raised; }
    RadioSet:focus > RadioButton.-selected > .toggle--label { background: $foreground; color: $background; text-style: bold; }
    RadioSet > RadioButton.-selected > .toggle--label { color: $foreground; background: transparent; }

    ModalScreen { align: center middle; background: $scrim; padding: 1 2; }
    .window { width: 64; max-width: 100%; height: auto; max-height: 100%; padding: 1 2; border: none; background: $panel; }
    .window.wide { width: 76; }
    #help_scroll, #record_scroll { height: auto; max-height: 70vh; }
    #record_text { width: auto; text-wrap: nowrap; }
    #record_scroll, #col_list { margin-bottom: 1; }
    #w_text { height: auto; margin: 1 0; }
    #w_preview { height: 4; margin-bottom: 1; }
    #w_note { color: $success; height: auto; }
    #w_note.bad { color: $error; }
    #save_err, #col_err { color: $error; height: auto; }
    .window .row { margin-top: 1; }
    #ask_err { height: auto; color: $error; }
    #ask_err, #save_err, #col_err, #key_err, #key_wait { margin-top: 1; }

    .verdict { height: auto; text-style: bold; }
    .verdict.works, .card .works { color: $success; }
    .verdict.key, .card .key { color: $warning; }
    .verdict.broken, .card .broken { color: $error; }
    .card .unchecked { color: $text-muted; }

    #home { padding: 1 2 0 2; }
    #summary, #hint { height: auto; }
    #hint { color: $text-muted; }
    #cards { layout: grid; grid-size: 1; grid-gutter: 1 2; grid-rows: 7; height: 1fr; margin: 1 0; }
    #cards.cols2 { grid-size: 2; }
    #cards.cols3 { grid-size: 3; }
    .card { background: $panel; padding: 1 2; height: 7; }
    .card:focus-within { background: $panel-focus; }
    .card Static { height: 1; text-wrap: nowrap; text-overflow: ellipsis; }
    .card .c_name { text-style: bold; }
    .card .c_more { color: $text-muted; }
    #cards.none { layout: vertical; }
    .card.empty { height: auto; }
    .card.empty .c_more { height: auto; text-wrap: wrap; margin: 1 0; color: $foreground; }
    #home_buttons { height: auto; margin: 1 0; }

    #workspace { padding-top: 1; }
    #sidebar { width: 24; border-right: solid $raised; padding: 0 1 0 2; }
    #tabs { width: 1fr; height: 1fr; }
    #tabs > ContentSwitcher, #tabs TabPane { height: 1fr; }
    #tabs TabPane { padding: 1 2 0 2; }
    #report_scroll, #code_scroll { height: 1fr; }
    #code_scroll { overflow-x: auto; }
    #code { width: auto; text-wrap: nowrap; }
    MarkdownHorizontalRule { border-bottom: none; }
    MarkdownBlockQuote { border-left: none; background: $panel; padding: 0 2; }
    #overview, #full { height: auto; }
    #table { height: 1fr; }
    #status { height: auto; margin-bottom: 1; }
    #status.empty { display: none; }
    #rowcount { height: auto; margin-bottom: 1; }

    #verdict_box { background: $panel; padding: 1 2; height: auto; }
    #ov_text, #ov_more, #ov_warn, #ov_checked, #ov_note { height: auto; }
    #ov_text { margin-top: 1; }
    #ov_more, #ov_checked { color: $text-muted; }
    #ov_checked { margin-top: 1; }
    #ov_warn { color: $warning; margin-top: 1; }
    #ov_note { color: $success; margin-top: 1; }
    #buttons1, #buttons2, .key_box { height: auto; margin-top: 1; }
    .key_line { height: 1; margin-bottom: 1; text-wrap: nowrap; text-overflow: ellipsis; }
    #preview { margin-top: 1; height: 6; }
    #full .key_box { margin: 0 0 1 0; }
    #b_back, #b_key_dev { margin-bottom: 1; }
    #key_wait, #key_err { height: auto; }
    #key_err { color: $error; }
    #export_row { height: auto; margin-bottom: 1; }
    #export_note { height: auto; color: $success; margin-bottom: 1; text-wrap: nowrap; text-overflow: ellipsis; }
    #q_pane { height: 1fr; }
    #q_intro, #q_said, #q_err { height: auto; }
    #q_err { color: $error; }
    #q_box { margin-top: 1; }
    #q_presets { layout: vertical; height: auto; margin: 1 0; }
    #q_presets Button { width: 24; margin: 0; text-align: left; content-align: left middle; }
    #q_presets.wide { layout: horizontal; }
    #q_presets.wide Button { width: auto; margin: 0 1 0 0; }
    #q_said { margin-bottom: 1; }
    #q_table { height: 1fr; }
    #langs { height: auto; margin-bottom: 1; }
    #code, #code_note { height: auto; }
    #code_note { color: $text-muted; margin-top: 1; }

    #footer { dock: bottom; height: auto; padding: 0 2; }
    #next { color: $accent; height: auto; }
    #bar { height: auto; color: $text-muted; }
    #where { width: 1fr; height: 1; text-wrap: nowrap; text-overflow: ellipsis; }
    #keys { width: auto; padding-left: 2; }
    """
    BINDINGS = [
        Binding("q", "quit_key", "quit"),
        Binding("question_mark", "help", "help"),
        Binding("f1", "help", "help"),
        Binding("h", "home", "home"),
        Binding("s", "settings", "settings"),
        Binding("slash", "focus_box", "box"),
        Binding("r", "refresh", "refresh"),
        Binding("c", "columns", "columns"),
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
        self.cards: list[engine.Card] = []
        self.key_text = ""
        self.key_where = ""  # engine.key_where of the open API: "" (no key needed), "missing", "keychain" or an environment variable
        self.status_text = ""  # the line above the report in both modes: "Checking ...", an error
        self.dev_status = ""  # shown there in Developer mode only: the report's own sentence (Simple says it in plain words)
        self.where = "Home"
        self.result = None  # the ProbeResult on screen (a fresh probe, or the saved one)
        self.report_md = ""
        self.problem = ""  # the engine's plain sentence for a missing key
        self.note = ""  # "Loaded 5 rows." and the like
        self.busy = False
        self.full_report = False  # Simple mode showing the developer report for this one API
        self.rows: engine.Rows | None = None
        self.cols: engine.TableColumns | None = None  # the open API's columns by kind (None: no data yet)
        self.key_place: keys.Placement | None = None  # where the key goes, found by Add a key on an address that is not saved yet
        self.chosen: list[str] = []  # Data tab: the columns picked with c (empty = all)
        self.col_at = 0  # Data tab: the first column shown (Left / Right move it)
        self._ticket = 0
        self._lock = threading.Lock()  # DuckDB: one connection at a time (a load writes, the screens read)

    @property
    def simple(self) -> bool:
        return self.settings.mode == "simple"

    # ---------- layout ----------

    def compose(self) -> ComposeResult:
        with ContentSwitcher(initial="home", id="switch"):
            with Vertical(id="home"):
                yield Static("", id="summary", markup=False)
                yield VerticalScroll(id="cards")
                yield Line(id="hint")
                yield HomeInput(placeholder="Paste an API URL, or type a saved API's name", id="box")
                with Horizontal(id="home_buttons"):
                    yield Btn("Try the example", id="try_example", variant="primary")
                    yield Btn("Settings", id="open_settings")
            with Horizontal(id="workspace"):
                yield ListView(id="sidebar")
                with TabbedContent(id="tabs", initial="report"):
                    with TabPane("1 Report", id="report"):
                        with VerticalScroll(id="report_scroll"):
                            yield Static("", id="status", markup=False)
                            with Vertical(id="overview"):
                                with Vertical(id="verdict_box"):
                                    yield Static("", id="verdict", classes="verdict", markup=False)
                                    yield Static("", id="ov_text", markup=False)
                                yield from self.key_box("")
                                with Horizontal(id="buttons1"):
                                    yield Btn("Add a key", id="b_key", variant="primary")
                                    yield Btn("Save this API", id="b_save", variant="primary")
                                    yield Btn("Load data now", id="b_load", variant="primary")
                                with Horizontal(id="buttons2"):
                                    yield Btn("See the data", id="b_see")
                                    yield Btn("Get the code", id="b_code")
                                    yield Btn("Full report", id="b_full")
                                yield Line(id="ov_note")
                                yield DataTable(id="preview", show_cursor=False)
                                yield Line(id="ov_more")
                                yield Line(id="ov_warn")
                                yield Static("", id="ov_checked", markup=False)
                            with Vertical(id="full"):
                                yield from self.key_box("_dev")
                                yield Btn("Add a key", id="b_key_dev", variant="primary")
                                yield Btn("Back to the simple view", id="b_back")
                                yield Markdown("", id="report_text")
                    with TabPane("2 Data", id="data"):
                        with Horizontal(id="export_row"):
                            yield Btn("Save as CSV", id="x_csv")
                            yield Btn("Save as JSON", id="x_json")
                        yield Static("", id="export_note", markup=False)
                        yield Static("", id="rowcount", markup=False)
                        yield DataView(id="table")
                    with TabPane("3 Query", id="query"):
                        with Vertical(id="q_pane"):
                            yield Static("", id="q_intro", markup=False)
                            yield Input(placeholder="SELECT ...   (press Enter to run it)", id="q_box", select_on_focus=False)
                            with Vertical(id="q_presets"):
                                yield Btn("How many rows", id="p_count")
                                yield Btn("Newest 20", id="p_new")
                                yield Btn("Count by …", id="p_by")
                                yield Btn("Average of …", id="p_avg")
                                yield Btn("Find …", id="p_find")
                            yield Line(id="q_said")
                            yield Line(id="q_err")
                            yield DataTable(id="q_table")
                    with TabPane("4 Snippets", id="snippets"):
                        with VerticalScroll(id="code_scroll"):
                            with Horizontal(id="langs"):
                                for lang, name in LANG_NAMES.items():
                                    yield Btn(name, id=f"lang_{lang}")
                            yield Static("", id="code", markup=False)
                            yield Static("", id="code_note", markup=False)
        with Vertical(id="footer"):
            yield Static("", id="next", markup=False)
            with Horizontal(id="bar"):
                yield Static("", id="where", markup=False)
                yield Static("? help  q quit", id="keys", markup=False)

    @staticmethod
    def key_box(suffix: str):
        """"Key: stored in your keychain" with Change key / Remove key; once in the overview, once above the developer report."""
        with Vertical(id=f"key_box{suffix}", classes="key_box"):
            yield Static("", id=f"key_line{suffix}", classes="key_line", markup=False)
            with Horizontal(id=f"key_buttons{suffix}", classes="row"):
                yield Btn("Change key", id=f"b_kchange{suffix}")
                yield Btn("Remove key", id=f"b_kremove{suffix}")

    def on_mount(self) -> None:
        self.register_theme(THEME)
        self.theme = "lakepull"
        self.query_one("#table", DataTable).cursor_type = "row"
        self.query_one("#q_table", DataTable).cursor_type = "row"
        self.fit_width(self.size.width)
        self.refresh_view()
        self.go_home()
        if self.first_launch:
            self.show_welcome()

    def on_resize(self, event: events.Resize) -> None:
        self.fit_width(event.size.width)
        if self.is_mounted and self.simple:
            self.refresh_view()
        if self.rows:
            self.render_table()

    def fit_width(self, width: int) -> None:
        self.query_one("#q_presets").set_class(width >= 104, "wide")  # the five questions fit one row from 104 columns, else a list
        cards = self.query_one("#cards")
        cards.set_class(100 <= width < 140, "cols2")
        cards.set_class(width >= 140, "cols3")

    # ---------- small helpers ----------

    def set_status(self, text: str = "", dev: str = "") -> None:
        """`text` shows in both modes; `dev` in Developer mode only. A mode change redraws it (show_status), so nothing stale is left."""
        self.status_text, self.dev_status = text, dev
        self.show_status()

    def show_status(self) -> None:
        text = self.status_text or ("" if self.simple else self.dev_status)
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
        self.set_bar(name, f"{rows}  ·  ran {ago(api.last_run) if api and api.last_run else 'never'}  ·  {self.key_text}")

    async def set_report(self, markdown: str) -> None:
        self.report_md = markdown
        await self.query_one("#report_text", Markdown).update(markdown)

    def set_data(self, rows: engine.Rows | None, message: str = "") -> None:
        self.rows, self.chosen, self.col_at = rows, [], 0
        self.query_one("#export_row").display = bool(rows)
        self.set_export_note("")
        if rows:
            self.render_table()
        else:
            self.query_one("#table", DataTable).clear(columns=True)
            self.query_one("#rowcount", Static).update(message)

    def set_export_note(self, text: str) -> None:
        note = self.query_one("#export_note", Static)
        note.update(text)
        note.display = bool(text)

    def render_table(self, keep_row: int = 0) -> None:
        """The Data tab: from the chosen columns (all when none were chosen), at most MAX_COLS that fit, starting at col_at."""
        rows, table = self.rows, self.query_one("#table", DataTable)
        cols = self.chosen or list(rows.columns)
        self.col_at = max(0, min(self.col_at, len(cols) - 1))
        room, used, shown = max(30, self.size.width - 28), 0, []
        for c in cols[self.col_at:]:
            i = rows.columns.index(c)
            width = max([len(c)] + [len(_cell(r[i])) for r in rows.rows]) + 2
            if len(shown) == MAX_COLS or (shown and used + width > room):
                break
            shown.append(c)
            used += width
        at = [rows.columns.index(c) for c in shown]
        table.clear(columns=True)
        table.add_columns(*shown)
        table.add_rows([[_cell(r[i]) for i in at] for r in rows.rows])
        table.move_cursor(row=max(0, min(keep_row, len(rows.rows) - 1)))
        line = f"{'Showing' if self.simple else 'showing'} {len(rows.rows)} of {rows.total} rows"
        if len(rows.columns) > len(shown):
            line += f"  ·  columns {self.col_at + 1}-{self.col_at + len(shown)} of {len(cols)}"
            if len(line) + 14 <= self.size.width - 28:  # the hint only when the line still fits (← → are in the help)
                line += "  ·  c: choose"
        self.query_one("#rowcount", Static).update(line)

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
        return TABS

    def refresh_view(self) -> None:
        simple_mode = self.simple
        tabs = self.query_one("#tabs", TabbedContent)
        for tab_id, label in LABELS[self.settings.mode].items():
            tabs.get_tab(tab_id).label = label
        # one rule, so Add a key and Change / Remove never show together: the server asked for a key, or a saved API's key is missing
        needs_key = bool(self.result and not self.result.ok and self.result.outcome == "auth") or (bool(self.current) and self.key_where == "missing")
        for button_id in ("b_key", "b_key_dev"):
            self.query_one(f"#{button_id}").display = needs_key
        has_key = bool(self.current) and self.key_where not in ("", "missing") and not needs_key
        line = "Key: stored in your keychain" if self.key_where == "keychain" else f"Key: from the variable {self.key_where}"
        for suffix in ("", "_dev"):
            self.query_one(f"#key_box{suffix}").display = has_key
            self.query_one(f"#key_line{suffix}", Static).update(line)
            self.query_one(f"#key_buttons{suffix}").display = self.key_where == "keychain"  # a variable wins over the keychain: changing it here would do nothing
        self.show_status()
        self.query_one("#overview").display = simple_mode and not self.full_report and not self.busy
        self.query_one("#full").display = not simple_mode or self.full_report
        self.query_one("#b_back").display = simple_mode
        if simple_mode:
            self.render_overview()
        self.render_code()
        self.render_query()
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
            self.set_next("Next: press 2 for the data, 3 to query it, 4 for code, r to probe again." if self.current else "Next: press r to probe again, or h to go Home.")

    def render_overview(self) -> None:
        q = self.query_one
        r, saved = self.result, bool(self.current)
        for widget in ("#ov_checked", "#preview"):
            q(widget).display = bool(r)
        show = {"b_save": simple.saveable(r) and not saved, "b_load": saved, "b_see": saved and self.saved_rows() > 0, "b_code": bool(r and r.snippets), "b_full": bool(self.report_md)}
        for button_id, on in show.items():
            q(f"#{button_id}").display = on
        q("#buttons1").display = show["b_save"] or show["b_load"] or q("#b_key").display
        q("#ov_note").update(self.note)
        if r is None:
            q("#ov_more").update("")
            q("#ov_warn").update("")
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
        fill_table(table, cols, rows)
        table.display = bool(cols)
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

    def render_query(self) -> None:
        """The Query tab: Simple = ready-made questions that run at once; Developer = the SQL box, and the same questions fill it."""
        q = self.query_one
        q("#q_box").display = not self.simple
        q("#q_presets").display = self.cols is not None
        if self.cols is None:
            q("#q_intro").update("Open a saved API that has data, and you can ask questions about it here." if self.simple else "Type a SELECT. Press Enter to run it. Only SELECT works: nothing here can change your data.")
        else:
            q("#q_intro").update(
                f"Pick a question to ask about {self.current}. The answer comes as a table." if self.simple else f"Type a SELECT and press Enter, or pick a question to fill the box with its SQL. The table is called {self.current}."
            )

    def clear_query(self) -> None:
        q = self.query_one
        q("#q_said").update("")
        q("#q_err").update("")
        q("#q_table", DataTable).clear(columns=True)

    def preset(self, which: str) -> None:
        cols, table = self.cols, self.current
        err = self.query_one("#q_err", Static)
        err.update("")
        if not cols or not table:
            return
        if which == "p_count":
            self.use_sql(*ask.how_many(table))
        elif which == "p_new":
            self.use_sql(*ask.newest(table, cols.every))
        elif which == "p_by":
            if not cols.text:
                err.update("This table has no text columns to count by.")
                return
            self.push_screen(AskDialog([("Count by which column?", [(c, c) for c in cols.text])]), lambda a: a and self.use_sql(*ask.count_by(table, a[0])))
        elif which == "p_avg":
            if not cols.number:
                err.update("This table has no columns of numbers to average.")
                return
            steps = [("Average of which number?", [(c, c) for c in cols.number])]
            if cols.text:
                steps.append(("Grouped by?", [(NOTHING, None)] + [(c, c) for c in cols.text]))
            self.push_screen(AskDialog(steps), lambda a: a and self.use_sql(*ask.average_by(table, a[0], a[1] if len(a) > 1 else None)))
        elif which == "p_find":
            steps = [("Find in which column?", [(c, c) for c in cols.every]), ("Containing what text?", None)]
            self.push_screen(AskDialog(steps), lambda a: a and self.use_sql(*ask.find(table, a[0], a[1], cols.every)))

    def use_sql(self, sql: str, said: str) -> None:
        """Simple: run it. Developer: put it in the box for the user to read, change and run."""
        if self.simple:
            self.run_sql(sql, said)
            return
        box = self.query_one("#q_box", Input)
        box.value = sql
        box.cursor_position = len(sql)
        box.focus()
        self.query_one("#q_said").update(f"The box now holds {said} Press Enter to run it.")

    @work(exclusive=True, group="query")
    async def run_sql(self, sql: str, said: str = "") -> None:
        q = self.query_one
        self.clear_query()
        if not sql.strip():
            q("#q_err").update("Type a SELECT first.")
            return
        q("#q_said").update("Running ...")
        try:
            res = await self.db(engine.run_query, self.cfg, sql, True)
        except Exception as err:  # noqa: BLE001 - the tab shows the engine's sentence, not a traceback
            q("#q_said").update("")
            q("#q_err").update(_plain(err))
            return
        table = q("#q_table", DataTable)
        table.add_columns(*(res.columns or ["(no result)"]))
        table.add_rows([[_shown(v) for v in row] for row in res.rows])
        more = f", the first {len(res.rows)} are shown: add a LIMIT" if res.truncated else ""
        q("#q_said").update((f"You asked: {said}\n" if said else "") + plural(len(res.rows), "row") + more)  # the answer's size on its own line, never wrapped onto the question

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
            apis, cards = await self.db(lambda: (engine.list_apis(self.cfg), engine.dashboard(self.cfg)))
            problem = ""
        except Exception as err:  # noqa: BLE001 - Home shows a sentence, not a traceback
            apis, cards, problem = [], [], _plain(err)
        self.apis, self.cards = apis, cards
        bad = sum(c.status in ("Needs a key", "Not working") for c in cards)
        attention = f"{bad} need{'s' if bad == 1 else ''} attention" if bad else "nothing needs attention"
        self.query_one("#summary", Static).update(
            problem or (f"{plural(len(cards), 'saved API')}  ·  {plural(sum(c.rows or 0 for c in cards), 'row')}  ·  {attention}" if cards else "No saved APIs yet.")
        )
        if self.mode == "home":
            self.set_next(NEXT_HOME_SAVED if cards else NEXT_HOME)
        await self.fill_cards()

    async def fill_cards(self) -> None:
        grid = self.query_one("#cards")
        was = self.focused if isinstance(self.focused, Button) and self.focused.name and grid in self.focused.ancestors else None
        again = (was.name, "c_open" if was.has_class("c_open") else "c_refresh") if was else None
        await grid.remove_children()
        grid.set_class(not self.cards, "none")
        if not self.cards:
            await grid.mount(
                Vertical(
                    Static("Welcome! You have no saved APIs yet.", classes="c_name", markup=False),
                    Static(EMPTY_CARD, classes="c_more", markup=False),
                    Horizontal(Btn("Try the example", id="card_try", variant="primary"), classes="row"),
                    classes="card empty",
                )
            )
            return
        await grid.mount_all(self.card(c) for c in self.cards)
        if again:
            for b in grid.query(f".{again[1]}"):
                if b.name == again[0]:
                    b.focus()

    @staticmethod
    def card(c: engine.Card) -> Vertical:
        mark, kind = STATUS[c.status]
        stored = f"{plural(c.rows, 'row')} stored" if c.rows else "no rows stored yet"
        return Vertical(
            Static(c.name, classes="c_name", markup=False),
            Static(f"{mark} {c.status}", classes=f"c_status {kind}", markup=False),
            Static(c.returns or "returns: not known yet", classes="c_more", markup=False),
            Static(f"{stored}  ·  updated {ago(c.updated)}", classes="c_more", markup=False),
            Horizontal(Btn("Open", classes="c_open", name=c.name, variant="primary"), Btn("Refresh", classes="c_refresh", name=c.name), classes="row"),
            id=f"card_{c.name}",
            classes="card",
        )

    @work(group="card")
    async def refresh_card(self, name: str) -> None:
        """A card's Refresh: check the saved API again (a new probe, saved like r does), then redraw the cards."""
        self.query_one(f"#card_{name} .c_status", Static).update("… Checking")
        try:
            await asyncio.to_thread(self.probe_view, self.cfg, "", name)
        except Exception as err:  # noqa: BLE001
            self.query_one("#hint", Static).update(f"{name}: {_plain(err)}")
        self.load_home()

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

    def focus_last_card(self) -> None:
        """Up from an empty box: the first button of the last row of cards (or the empty card's button)."""
        buttons = list(self.query("#cards .c_open")) or list(self.query("#cards Button"))
        if buttons:
            row = max(b.region.y for b in buttons)
            min((b for b in buttons if b.region.y == row), key=lambda b: b.region.x).focus()

    @work(exclusive=True, group="enter")
    async def enter_workspace(self, name: str | None, url: str | None) -> None:
        self.mode = "workspace"
        self.current, self.tried = name, url
        self.result, self.note, self.full_report, self.key_place = None, "", False, None
        self.query_one("#hint", Static).update("")
        self.clear_query()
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
        if action == "move":
            return True
        if isinstance(self.screen, ModalScreen):  # a window is open: only Ctrl+Q reaches the app
            return action == "quit"
        if action == "tab":
            return self.mode == "workspace" and parameters[0] <= len(self.tab_order())
        if action in ("refresh", "home"):
            return self.mode == "workspace"
        if action in ("columns", "shift_cols"):
            return self.mode == "workspace" and self.query_one("#tabs", TabbedContent).active == "data" and bool(self.rows)
        if action == "focus_box":
            return self.mode == "home"
        return True

    def action_move(self, way: str) -> None:
        """Arrow keys on a button: focus the nearest focusable widget that way on this screen (a button beside it, the next row, a card);
        Up / Down with nothing that way scroll the page the button is on."""
        here = self.focused
        if here is None:
            return
        a = here.region

        def gap(b):
            if way in ("left", "right"):
                if b.y >= a.bottom or b.bottom <= a.y:  # not on the same line
                    return None
                d = b.x - a.right if way == "right" else a.x - b.right
                return (d, 0) if d >= 0 else None
            d = b.y - a.bottom if way == "down" else a.y - b.bottom
            return (d, abs(b.x + b.width // 2 - a.x - a.width // 2)) if d >= 0 else None

        found = [(g, w) for w in self.screen.focus_chain if w is not here and w not in here.ancestors and w.region.area and (g := gap(w.region)) is not None]
        if found:
            min(found, key=lambda t: t[0])[1].focus()
        elif way in ("up", "down"):
            page = next((w for w in here.ancestors if isinstance(w, ScrollableContainer)), None)
            if page:
                (page.scroll_up if way == "up" else page.scroll_down)()

    def action_quit_key(self) -> None:
        self.exit()

    def action_help(self) -> None:
        if not isinstance(self.screen, ModalScreen):
            self.push_screen(HelpScreen())

    def action_settings(self) -> None:
        if not isinstance(self.screen, ModalScreen):
            self.push_screen(SettingsScreen())

    def action_columns(self) -> None:
        self.push_screen(ColumnsDialog(list(self.rows.columns), self.chosen or list(self.rows.columns)), self.after_columns)

    def after_columns(self, picked: list[str] | None) -> None:
        if picked:
            self.chosen = [] if picked == list(self.rows.columns) else picked
            self.col_at = 0
            self.render_table(self.query_one("#table", DataTable).cursor_row)

    def action_shift_cols(self, step: int) -> None:
        self.col_at += step
        self.render_table(self.query_one("#table", DataTable).cursor_row)

    def show_welcome(self) -> None:
        if not isinstance(self.screen, WelcomeScreen):
            self.push_screen(WelcomeScreen())

    def finish_welcome(self, mode: str | None) -> None:
        """The welcome ended (answered or skipped): write settings.toml, so it is not shown again, and show the dashboard."""
        self.first_launch = False
        self.apply_settings(replace(self.settings, mode=mode or self.settings.mode))
        self.go_home()

    def apply_settings(self, new: Settings) -> None:
        """Save and show at once: no probing again, the screens redraw from what is already loaded."""
        self.settings = new
        self.lang = new.language
        config.save_settings(new)
        self.refresh_view()
        if self.rows:
            self.render_table()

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
        target = {"report": "#report_scroll", "data": "#table", "snippets": "#code_scroll", "query": "#p_count"}.get(tab)  # not the SQL box: it would swallow the number keys.get(tab)
        if target and self.query_one(target).display:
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

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.data_table.id == "table" and self.rows:
            i = event.cursor_row
            self.push_screen(RecordDialog(f"Row {i + 1} of {len(self.rows.rows)}", list(self.rows.columns), self.rows.rows[i]))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "box":
            self.submit_home(event.value)
        elif event.input.id == "q_box":
            self.run_sql(event.value)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        which = event.button.id or ""
        if which in ("try_example", "card_try"):
            self.try_example()
        elif which == "open_settings":
            self.action_settings()
        elif event.button.has_class("c_open"):
            self.enter_workspace(event.button.name, None)
        elif event.button.has_class("c_refresh"):
            self.refresh_card(event.button.name)
        elif which in ("b_key", "b_key_dev"):
            self.ask_for_key()
        elif which.startswith("b_kchange"):
            self.ask_for_key("Change the key")
        elif which.startswith("b_kremove"):
            self.ask_remove_key()
        elif which in ("x_csv", "x_json"):
            self.export_data(which.removeprefix("x_"))
        elif which.startswith("p_"):
            self.preset(which)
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
            self.query_one("#report_scroll").focus()  # arrow keys scroll the report (or the summary) at once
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
        self.busy, self.result, self.note, self.problem, self.key_place = True, None, "", "", None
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
        self.set_status("", view.problem)
        await self.set_report(view.markdown)
        self.refresh_view()

    @work(exclusive=True, group="open")
    async def open_api(self, name: str, note: str = "") -> None:
        ticket = self._ticket = self._ticket + 1
        self.key_text, self.key_where = "", ""
        self.bar_for_api(name)
        self.busy, self.result, self.note, self.problem, self.full_report, self.cols = True, None, note, "", False, None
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
            cols = await self.db(engine.table_columns, self.cfg, name)
        except Exception:  # noqa: BLE001 - no table yet: the Query tab says so
            cols = None
        try:
            key_text, key_where = await asyncio.to_thread(self.key_states, name)
        except Exception:  # noqa: BLE001 - the key line is a convenience
            key_text, key_where = "key unknown", ""
        if ticket != self._ticket:
            return
        self.busy, self.result, self.key_text, self.key_where, self.cols = False, saved_probe, key_text, key_where, cols
        self.clear_query()
        self.bar_for_api(name)
        self.set_status(report_problem if report_problem.startswith("Something") else "", report_problem)
        await self.set_report(text or "")
        self.set_data(rows, data_problem)
        self.refresh_view()

    async def save_named(self, name: str, result=None, url: str | None = None) -> str:
        """Called by the Save dialog (the probe on screen) and the welcome (its example). Returns a plain sentence when the save did not happen, "" when it did."""
        place = None if result else self.key_place  # the example in the welcome window has no key
        result, url = (result, url) if result else (self.result, self.tried)
        if not name:
            return "Type a name first."
        if name in {a.name for a in self.apis}:
            return "You already have an API with that name. Pick another name."
        try:
            await self.db(engine.save_api, self.cfg, name, url or "", probe_fn=lambda *a, **k: result, place=place)  # the probe the user is looking at, not another request
        except Exception as err:  # noqa: BLE001
            return _plain(err)
        self.apis = await self.db(engine.list_apis, self.cfg)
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
            self.cols = await self.db(engine.table_columns, self.cfg, name)
        except Exception as err:  # noqa: BLE001
            self.set_status("")
            self.note = _plain(err)
        else:
            self.set_status("")
            self.note = f"Loaded {plural(done.new + done.updated, 'row')}."
            self.set_data(rows)
            self.bar_for_api(name)
        self.refresh_view()

    # ---------- Add a key, export ----------

    @staticmethod
    def key_states(name: str) -> tuple[str, str]:
        return engine.key_state(name), engine.key_where(name)

    @work(exclusive=True, group="key")
    async def ask_for_key(self, title: str = "Add a key") -> None:
        host = engine.url_host(self.tried or "") if self.tried else engine.api_host(self.current or "")
        keychain = (await asyncio.to_thread(keys.backend)).usable  # may talk to the desktop's secret service
        self.push_screen(KeyDialog(host, keychain, title))

    @work(exclusive=True, group="key")
    async def ask_remove_key(self) -> None:
        name = self.current
        if not name:
            return
        host = engine.api_host(name)
        others = [a.name for a in await asyncio.to_thread(engine.apis_on_host, host) if a.name != name]
        self.push_screen(RemoveKeyDialog(host, others), lambda ok: ok and self.remove_key(name))

    @work(exclusive=True, group="key")
    async def remove_key(self, name: str) -> None:
        try:
            done = await asyncio.to_thread(engine.remove_key, name)  # may talk to the desktop's secret service
        except Exception as err:  # noqa: BLE001
            self.note = _plain(err)
        else:
            self.note = "Key removed from your keychain." if done.removed else "There was no key in your keychain."
            if done.env:
                self.note += f" The variable {done.env} still holds one; unset it to stop using it."
        self.key_text, self.key_where = await asyncio.to_thread(self.key_states, name)
        self.bar_for_api(name)
        self.set_status("", self.note)
        self.refresh_view()

    async def add_key(self, value: str) -> str:
        """Called by the Add a key window. Returns a plain sentence when the key did not work, "" when the server accepted it (and it was kept, if a keychain exists).
        Then the screens show the probe made with the key. The key is only passed on to the engine, never shown or stored here."""
        if not value.strip():
            return "Paste the key first."
        try:
            done = await asyncio.to_thread(engine.add_key, self.cfg, value, self.current, self.tried or "")
        except keys.KeyNotAccepted as err:
            if str(err).startswith("the server refused the key"):
                return "The server did not accept that key. Check that you copied all of it, then try again. If the API's guide says where the key goes, run `lakepull key set <name> --key-in header:<Name>` in a terminal."
            return scrub(str(err), value.strip())
        except Exception as err:  # noqa: BLE001
            return scrub(_plain(err), value.strip())
        view = done.view
        self._ticket += 1
        self.busy, self.result, self.problem = False, view.result, view.problem
        self.key_place = None if self.current else done.place
        if done.stored.where == "keychain":
            self.note = f"Key saved in your keychain, for every API on {done.host}."
        else:
            var = done.stored.env
            self.note = f"The key worked, but it was not kept: {done.stored.reason}. To use it every time, set the environment variable {var} before you start lakepull."
        self.set_status("", self.problem or self.note)
        await self.set_report(view.markdown)
        if self.current:
            self.key_text, self.key_where = await asyncio.to_thread(self.key_states, self.current)
            self.bar_for_api(self.current)
        self.refresh_view()
        return ""

    @work(exclusive=True, group="export")
    async def export_data(self, fmt: str) -> None:
        """Data tab: the whole table as CSV or JSON, into ~/Downloads when it exists, else the data folder's exports/."""
        name = self.current
        if not name:
            return
        downloads = Path.home() / "Downloads"
        try:
            if downloads.is_dir():
                target = next(p for i in range(1, 1000) if not (p := downloads / (f"{name}.{fmt}" if i == 1 else f"{name}-{i}.{fmt}")).exists())
                done = await self.db(engine.export_api, self.cfg, name, fmt, target)
            else:
                done = await self.db(engine.export_api, self.cfg, name, fmt)
        except Exception as err:  # noqa: BLE001
            self.set_export_note(_plain(err))
            return
        self.set_export_note(f"Saved {plural(done.rows, 'row')}: {_short(done.path)}\nOpen the folder: {_short(done.path.parent)}")

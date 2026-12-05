"""The Textual screens, driven headless with Textual's pilot (100x30 and 80x24). A real local server answers; nothing leaves the machine."""

import asyncio
import os
import threading
from datetime import datetime, timedelta

import keyring
import pytest
from textual import events
from textual.widgets import DataTable, Input, ListView, Markdown, Static

from lakepull import apis, cli, config, engine
from lakepull.errors import LakepullError
from lakepull.tui.app import EXAMPLE_URL, KEY_WIDTH, HelpScreen, LakepullApp, ago
from conftest import Resp, item, paged

SIZES = pytest.mark.parametrize("size", [(100, 30), (80, 24)], ids=["100x30", "80x24"])


def drive(cfg, script, size=(100, 30), mode="developer", **kw):
    """Run `script(app, pilot)` inside a headless app and return what it returns. `mode` is written to settings.toml first
    (the older tests below check the developer report); mode=None leaves no settings file: a first launch; "keep" leaves what the test wrote."""
    if mode and mode != "keep":
        config.save_settings(config.Settings(mode=mode))

    async def go():
        app = LakepullApp(cfg, **kw)
        async with app.run_test(size=size) as pilot:
            await settle(app, pilot)
            return await script(app, pilot)

    return asyncio.run(go())


async def settle(app, pilot):
    for _ in range(3):  # a worker may start another worker
        await app.workers.wait_for_complete()
        await pilot.pause()


def _state(app):
    """What the app was doing when a wait timed out: screen, Save dialog error, workers, whether the DB lock is held."""
    try:
        err = text(app.screen, "#save_err")
    except Exception:  # noqa: BLE001 - no Save dialog on this screen
        err = "(no #save_err on this screen)"
    workers = [f"{w.group}/{w.name}: {w.state.name}" for w in app.workers]
    return f"  screen: {type(app.screen).__name__}\n  #save_err: {err!r}\n  workers: {workers}\n  db lock held: {app._lock.locked()}  current: {app.current!r}"


async def until(pilot, condition, timeout=10, what=""):
    """Pause in short steps until condition() is true; fail with a clear message on timeout. Never rely on one pilot.pause() for timing."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not condition():
        if loop.time() > end:
            pytest.fail(f"timed out after {timeout}s waiting for: {what or getattr(condition, '__name__', 'condition')}\n{_state(pilot.app)}")
        await pilot.pause(0.05)
    await settle(pilot.app, pilot)


async def click_stable(pilot, selector, timeout=10):
    """Click a widget only once its screen region stopped moving (text above it may still be re-wrapping), so the click can't land on the old position."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    last = None
    while True:
        await pilot.pause(0.05)
        region = pilot.app.screen.query_one(selector).region
        if region == last:
            break
        last = region
        if loop.time() > end:
            pytest.fail(f"timed out after {timeout}s waiting for {selector} to stop moving\n{_state(pilot.app)}")
    await pilot.click(selector)


def text(app, query):
    return str(app.query_one(query, Static).render())


def saved(site, names=("cats",), run=True):
    site.route = paged([item(i) for i in range(1, 6)], per_page=2)
    for n in names:
        assert cli.main(["save", n, site.url("/items")]) == 0
        if run:
            assert cli.main(["run", n, "--pages", "3"]) == 0


def need_key(name):
    api = apis.load(name)
    api.auth["needed"] = "yes"
    apis.write(api)


def write_report(cfg, name, verdict):
    folder = cfg.data_dir / "reports" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "x_20260101-000000-000.md").write_text(f"# Probe: x\n\n_Probed._\n\n## Verdict\n\n{verdict}\n", encoding="utf-8")


async def type_in_box(app, pilot, value):
    app.query_one("#box", Input).value = value
    await pilot.press("enter")
    await settle(app, pilot)


# ---------- engine: Home data ----------


def test_home_info_empty(cfg_ready):
    info = engine.home_info(cfg_ready)
    assert (info.saved, info.rows, info.attention, info.recent) == (0, 0, [], [])


def test_home_info_counts_attention_and_recent(cfg_ready, site, capsys):
    saved(site, ("bees",), run=True)
    saved(site, ("cats",), run=False)
    saved(site, ("dogs",), run=False)
    need_key("cats")  # no key stored
    write_report(cfg_ready, "dogs", "Could not reach it. The server did not answer in time. Try again.")
    info = engine.home_info(cfg_ready)
    assert (info.saved, info.rows) == (3, 5)
    assert dict(info.attention) == {"cats": "key missing", "dogs": "last probe failed: Could not reach it"}
    assert {r.name for r in info.recent} == {"bees", "cats", "dogs"} and len(info.recent) <= 5
    what = {r.name: r.what for r in info.recent}
    assert what["dogs"] == "probe failed: Could not reach it"
    assert [r.when for r in info.recent] == sorted((r.when for r in info.recent), reverse=True)


def test_home_info_recent_is_last_five_and_run_beats_older_probe(cfg_ready, site, capsys):
    saved(site, ("a1", "a2", "a3", "a4", "a5", "a6"), run=False)
    assert len(engine.home_info(cfg_ready).recent) == 5
    assert cli.main(["run", "a1", "--pages", "3"]) == 0
    first = engine.home_info(cfg_ready).recent[0]
    assert first.name == "a1" and first.what == "ran, 5 rows"


def test_key_state(cfg_ready, site, capsys):
    saved(site, run=False)
    assert engine.key_state("cats") == "no key needed"
    need_key("cats")
    assert engine.key_state("cats") == "key missing"
    keyring.set_password("lakepull", "127.0.0.1", "secret")
    assert engine.key_state("cats") == "key stored"


def test_ago():
    now = datetime.now().astimezone()
    assert ago(None) == "never" and ago(now) == "just now"
    assert ago(now - timedelta(minutes=5), now) == "5 min ago"
    assert ago(now - timedelta(hours=3), now) == "3 h ago"
    assert ago(now - timedelta(days=2), now) == "2 d ago"


# ---------- Home ----------


@SIZES
def test_home_shows_on_open(cfg_ready, size):
    async def script(app, pilot):
        assert app.mode == "home" and app.focused is app.query_one("#box")
        box = app.query_one("#box", Input)
        assert box.placeholder == "Paste an API URL, or type a saved API's name"
        assert EXAMPLE_URL == "https://api.postalpincode.in/pincode/110001"
        assert text(app, "#summary") == "No saved APIs yet."
        cards = app.query(".card")
        assert len(cards) == 1 and cards.first().has_class("empty") and app.query_one("#card_try").display  # one friendly card
        assert text(app, "#where") == "Home" and text(app, "#keys") == "? help  ctrl+q quit"
        assert box.region.height >= 3 and box.region.y + box.region.height <= size[1]  # the box fits on screen

    drive(cfg_ready, script, size)


def card_texts(app):
    return {c.id.removeprefix("card_"): [str(s.render()) for s in c.query(Static)] for c in app.query(".card")}


@SIZES
def test_dashboard_cards_count_and_status_words(cfg_ready, site, capsys, size):
    saved(site, ("bees", "cats", "dogs"), run=False)
    assert cli.main(["run", "bees", "--pages", "3"]) == 0
    need_key("cats")  # no key stored
    for f in (cfg_ready.data_dir / "reports" / "dogs").glob("*"):
        f.unlink()

    async def script(app, pilot):
        cards = card_texts(app)
        assert sorted(cards) == ["bees", "cats", "dogs"]
        assert cards["bees"][:2] == ["bees", "✓ Working"] and cards["bees"][2] == "2 items, data"  # the first page of the probe
        assert cards["bees"][3] == "5 rows stored  ·  updated just now"
        assert cards["cats"][1] == "! Needs a key" and cards["dogs"][1] == "! Not checked"
        assert cards["dogs"][3].startswith("no rows stored yet")
        assert text(app, "#summary") == "3 saved APIs  ·  5 rows  ·  1 needs attention"
        assert len(app.query(".c_open")) == len(app.query(".c_refresh")) == 3
        columns = app.query_one("#cards").styles.grid_size_columns
        assert columns == (1 if size[0] < 100 else 2)

    drive(cfg_ready, script, size)


def test_dashboard_arrow_keys_move_between_cards_and_open(cfg_ready, site, capsys):
    saved(site, ("bees", "cats", "dogs"), run=False)

    async def script(app, pilot):
        opens = list(app.query(".c_open"))
        opens[0].focus()
        await pilot.press("right")
        assert app.focused.has_class("c_refresh") and app.focused.name == "bees"
        await pilot.press("right")  # 2 cards a row at 120 columns: the next card on the same row
        assert app.focused.has_class("c_open") and app.focused.name == "cats"
        await pilot.press("down")  # the row below
        assert app.focused.name == "dogs"
        await pilot.press("left")
        assert app.focused.name == "dogs" or app.focused.has_class("c_open")
        await pilot.press("down")  # below the last card: the box
        assert app.focused is app.query_one("#box")
        app.query(".c_open").first().focus()
        await pilot.press("enter")
        await settle(app, pilot)
        assert app.mode == "workspace" and app.current == "bees"

    drive(cfg_ready, script, (120, 35))


def test_dashboard_refresh_checks_the_api_again(cfg_ready, site, capsys):
    saved(site, ("dogs",), run=False)
    for f in (cfg_ready.data_dir / "reports" / "dogs").glob("*"):
        f.unlink()

    async def script(app, pilot):
        assert card_texts(app)["dogs"][1] == "! Not checked"
        app.query(".c_refresh").first().focus()
        await pilot.press("enter")
        await settle(app, pilot)
        assert card_texts(app)["dogs"][1] == "✓ Working" and app.mode == "home"
        assert app.focused.has_class("c_refresh")  # focus stays on the card after the redraw

    drive(cfg_ready, script)


@SIZES
def test_pasted_url_opens_the_report(cfg_ready, site, size):
    site.route = paged([item(i) for i in range(1, 4)], per_page=2)

    async def script(app, pilot):
        await type_in_box(app, pilot, site.url("/items"))
        assert app.mode == "workspace" and app.query_one("#tabs").active == "report"
        md = app.query_one("#report_text", Markdown).source
        assert md.index("## Verdict") < md.index("## Fields") < md.index("## What these terms mean")
        assert "Works" in md and text(app, "#status") == ""
        assert text(app, "#where").startswith("trying 127.0.0.1")
        assert list((cfg_ready.data_dir / "reports").glob("*.md"))  # saved like `probe` does

    drive(cfg_ready, script, size)


@SIZES
def test_typed_name_opens_the_workspace(cfg_ready, site, capsys, size):
    saved(site)

    async def script(app, pilot):
        await pilot.press(*"cats")  # real typing into the focused box
        await pilot.press("enter")
        await settle(app, pilot)
        assert app.mode == "workspace" and app.current == "cats"
        assert text(app, "#rowcount").startswith("showing 5 of 5 rows") and app.query_one("#table", DataTable).row_count == 5
        assert "record_hash" not in [str(c.label) for c in app.query_one("#table", DataTable).columns.values()]
        assert "Verdict" in app.query_one("#report_text", Markdown).source
        assert app.query_one("#sidebar", ListView).highlighted_child.name == "cats"
        bar = text(app, "#where")
        assert bar.startswith("cats  ·  5 rows  ·  ran just now  ·  no key needed")

    drive(cfg_ready, script, size)


def test_status_line_says_key_stored_or_missing(cfg_ready, site, capsys):
    saved(site)
    need_key("cats")

    async def script(app, pilot):
        await type_in_box(app, pilot, "cats")
        assert text(app, "#where").endswith("key missing")
        keyring.set_password("lakepull", "127.0.0.1", "secret")
        await pilot.press("r")  # probes again; the key is looked up again when the API is opened
        await pilot.press("h")
        await settle(app, pilot)
        await type_in_box(app, pilot, "cats")
        assert text(app, "#where").endswith("key stored")

    drive(cfg_ready, script)


def test_unknown_text_shows_a_plain_hint(cfg_ready, site, capsys):
    saved(site)

    async def script(app, pilot):
        await type_in_box(app, pilot, "dogs")
        assert app.mode == "home"
        hint = text(app, "#hint")
        assert "http://" in hint and "cats" in hint and "Traceback" not in hint
        await type_in_box(app, pilot, "ftp://x")
        assert app.mode == "home"

    drive(cfg_ready, script)


def test_up_down_suggest_saved_names(cfg_ready, site, capsys):
    saved(site, ("bees", "bears", "cats"), run=False)

    async def script(app, pilot):
        box = app.query_one("#box", Input)
        await pilot.press(*"be")
        assert "bees" in text(app, "#hint") and "cats" not in text(app, "#hint")
        await pilot.press("down")
        assert box.value == "bears" or box.value == "bees"
        first = box.value
        await pilot.press("down")
        assert box.value != first and box.value in ("bees", "bears")
        await pilot.press("up")
        assert box.value == first
        await pilot.press("enter")
        await settle(app, pilot)
        assert app.mode == "workspace" and app.current == first

    drive(cfg_ready, script)


def test_down_on_empty_box_walks_all_names(cfg_ready, site, capsys):
    saved(site, ("bees", "cats"), run=False)

    async def script(app, pilot):
        await pilot.press("down")
        assert app.query_one("#box", Input).value == "bees"
        await pilot.press("down")
        assert app.query_one("#box", Input).value == "cats"
        await pilot.press("x")  # typing starts a new walk from the typed text
        assert app.query_one("#box", Input).value == "catsx"

    drive(cfg_ready, script)


# ---------- workspace ----------


def test_h_and_escape_go_home(cfg_ready, site, capsys):
    saved(site)

    async def script(app, pilot):
        await type_in_box(app, pilot, "cats")
        await pilot.press("h")
        await settle(app, pilot)
        assert app.mode == "home" and app.focused is app.query_one("#box") and text(app, "#where") == "Home"
        await type_in_box(app, pilot, "cats")
        assert app.focused is app.query_one("#sidebar")
        await pilot.press("escape")  # from the sidebar
        await settle(app, pilot)
        assert app.mode == "home"
        await type_in_box(app, pilot, "cats")
        await pilot.press("tab")
        assert app.focused is not app.query_one("#sidebar")
        await pilot.press("escape")  # from elsewhere: first back to the sidebar
        assert app.mode == "workspace" and app.focused is app.query_one("#sidebar")

    drive(cfg_ready, script)


@SIZES
def test_number_keys_switch_tabs(cfg_ready, site, capsys, size):
    saved(site)

    async def script(app, pilot):
        await type_in_box(app, pilot, "cats")
        tabs = app.query_one("#tabs")
        for key, tab in (("2", "data"), ("3", "query"), ("4", "snippets"), ("1", "report")):
            await pilot.press(key)
            assert tabs.active == tab
        await pilot.press("2")
        assert app.focused is app.query_one("#table")

    drive(cfg_ready, script, size)


def test_number_keys_do_nothing_on_home(cfg_ready):
    async def script(app, pilot):
        await pilot.press("2")  # typed into the box
        assert app.query_one("#box", Input).value == "2" and app.mode == "home"

    drive(cfg_ready, script)


def test_tab_and_shift_tab_move_focus(cfg_ready, site, capsys):
    saved(site)

    async def script(app, pilot):
        await type_in_box(app, pilot, "cats")
        start = app.focused
        assert start is app.query_one("#sidebar")
        await pilot.press("tab")
        second = app.focused
        assert second is not start
        await pilot.press("tab")
        assert app.focused is not second
        await pilot.press("shift+tab", "shift+tab")
        assert app.focused is start
        assert app.query_one("#tabs").active == "report"  # Tab no longer switches tabs

    drive(cfg_ready, script)


def test_selecting_another_api_in_the_sidebar(cfg_ready, site, capsys):
    saved(site, ("bees", "cats"), run=True)

    async def script(app, pilot):
        await type_in_box(app, pilot, "bees")
        await pilot.press("down", "enter")
        await settle(app, pilot)
        assert app.current == "cats" and text(app, "#where").startswith("cats")

    drive(cfg_ready, script)


def test_data_shows_at_most_50_rows(cfg_ready, site, capsys):
    site.route = paged([item(i) for i in range(1, 121)], per_page=60)
    assert cli.main(["save", "big", site.url("/items")]) == 0
    assert cli.main(["run", "big", "--pages", "2"]) == 0

    async def script(app, pilot):
        await type_in_box(app, pilot, "big")
        assert app.query_one("#table", DataTable).row_count == 50
        assert text(app, "#rowcount").startswith("showing 50 of 120 rows")

    drive(cfg_ready, script)


def wide_api(site):
    """A saved, loaded API whose rows have 12 fields."""
    site.route = lambda req: Resp({"data": [{"id": i, **{f"field{n}": f"value {n} of {i}" for n in range(1, 12)}} for i in range(1, 4)]})
    assert cli.main(["save", "wide", site.url("/items")]) == 0
    assert cli.main(["run", "wide"]) == 0


def shown_columns(app):
    return [str(c.label) for c in app.query_one("#table", DataTable).columns.values()]


@SIZES
def test_data_tab_shows_at_most_six_columns_and_moves_one_at_a_time(cfg_ready, site, capsys, size):
    wide_api(site)

    async def script(app, pilot):
        await type_in_box(app, pilot, "wide")
        await pilot.press("2")
        first = shown_columns(app)
        assert 2 <= len(first) <= 6 and first[0] == "id"
        line = text(app, "#rowcount")
        assert f"columns 1-{len(first)} of 13" in line and len(line) <= size[0] - 28  # 12 fields + ingested_at; one line
        assert ("c: choose" in line) == (size[0] >= 100)  # the hint only where it fits
        await pilot.press("right")
        assert shown_columns(app)[0] == first[1]
        await pilot.press("left", "left")  # cannot go before the first
        assert shown_columns(app) == first

    drive(cfg_ready, script, size)


def test_column_chooser_hides_and_shows_columns(cfg_ready, site, capsys):
    from textual.widgets import SelectionList

    from lakepull.tui.app import ColumnsDialog

    wide_api(site)

    async def script(app, pilot):
        await type_in_box(app, pilot, "wide")
        await pilot.press("2", "c")
        assert isinstance(app.screen, ColumnsDialog)
        picks = app.screen.query_one(SelectionList)
        picks.deselect_all()
        picks.select("field5")
        picks.select("id")
        await pilot.press("escape")
        assert not isinstance(app.screen, ColumnsDialog)
        assert shown_columns(app) == ["id", "field5"]
        await pilot.press("c")
        app.screen.query_one(SelectionList).deselect_all()
        await pilot.press("escape")  # nothing picked: the dialog stays and says so
        assert isinstance(app.screen, ColumnsDialog) and "at least one" in text(app.screen, "#col_err")
        app.screen.query_one(SelectionList).select_all()
        await click_stable(pilot, "#col_done")
        assert shown_columns(app)[:2] == ["id", "field1"] and "c: choose" in text(app, "#rowcount")

    drive(cfg_ready, script, (120, 35))


def test_enter_on_a_row_opens_the_record_and_escape_closes_it(cfg_ready, site, capsys):
    from lakepull.tui.app import RecordDialog

    wide_api(site)

    async def script(app, pilot):
        await type_in_box(app, pilot, "wide")
        await pilot.press("2", "down", "enter")
        assert isinstance(app.screen, RecordDialog)
        body = text(app.screen, "#record_text")
        assert "Row 2 of 3" in text(app.screen, ".title")
        assert "field11" in body and "value 11 of 2" in body  # every field, not only the shown columns
        assert app.focused is app.screen.query_one("#record_scroll")
        await pilot.press("escape")
        assert not isinstance(app.screen, RecordDialog) and app.query_one("#tabs").active == "data"

    drive(cfg_ready, script, (80, 24))


@pytest.mark.parametrize("mode", ["developer", "simple"])
def test_full_report_scrolls_with_keys_and_wheel(cfg_ready, site, capsys, mode):
    saved(site, run=False)

    async def script(app, pilot):
        await type_in_box(app, pilot, "cats")
        if mode == "simple":
            app.query_one("#b_full").focus()
            await pilot.press("enter")
        else:
            await pilot.press("1")
        await settle(app, pilot)
        page = app.query_one("#report_scroll")
        assert app.focused is page and page.max_scroll_y > 0
        await pilot.press("down")
        assert page.scroll_y == 1
        await pilot.press("pagedown")
        assert page.scroll_y > 1
        await pilot.press("end")
        await pilot.pause()
        assert page.scroll_y == page.max_scroll_y
        await pilot.press("home")
        await pilot.pause()
        assert page.scroll_y == 0
        await pilot.press("pagedown")
        await pilot.press("pageup")
        await pilot.pause()
        assert page.scroll_y == 0
        page.post_message(events.MouseScrollDown(page, 1, 1, 0, 1, 0, False, False, False))
        await pilot.pause()
        assert page.scroll_y > 0  # the mouse wheel

    drive(cfg_ready, script, (80, 24), mode=mode)


def test_arrow_keys_move_along_a_row_of_buttons_and_enter_presses(cfg_ready, site, capsys):
    saved(site, run=False)

    async def script(app, pilot):
        await type_in_box(app, pilot, "cats")
        app.query_one("#b_load").focus()
        await pilot.press("right")
        assert app.focused.id == "b_load"  # alone on its row: nothing to the right
        await pilot.press("down")  # the second row: See the data is hidden until there are rows
        assert app.focused.id == "b_code"
        await pilot.press("right")
        assert app.focused.id == "b_full"
        await pilot.press("left")
        assert app.focused.id == "b_code"
        await pilot.press("up")
        assert app.focused.id == "b_load"
        await pilot.press("tab")
        assert app.focused is not None  # Tab still moves focus
        app.query_one("#b_code").focus()
        await pilot.press("enter")
        assert app.query_one("#tabs").active == "snippets"
        app.query_one("#lang_python").focus()
        await pilot.press("right", "right", "enter")
        assert app.lang == "curl"

    drive(cfg_ready, script, (80, 24), mode="simple")


def test_saved_api_without_report_or_data(cfg_ready, site, capsys):
    saved(site, run=False)
    for f in (cfg_ready.data_dir / "reports" / "cats").glob("*.md"):
        f.unlink()

    async def script(app, pilot):
        await type_in_box(app, pilot, "cats")
        assert text(app, "#status") == "No report yet, press r to probe"
        assert "has no data yet" in text(app, "#rowcount")
        await pilot.press("r")  # r probes it and shows the report
        await settle(app, pilot)
        assert "Verdict" in app.query_one("#report_text", Markdown).source and text(app, "#status") == ""

    drive(cfg_ready, script)


def test_probing_status_while_waiting(cfg_ready, site):
    gate = threading.Event()

    def slow(cfg, url, name=None):
        gate.wait(5)
        return engine.probe_view(cfg, url, name)

    site.route = lambda req: Resp([{"id": 1}])

    async def script(app, pilot):
        app.query_one("#box", Input).value = site.url("/items")
        await pilot.press("enter")
        await pilot.pause()
        await pilot.pause()
        assert text(app, "#status").startswith("Probing http://127.0.0.1")  # the screen is free while the probe waits
        gate.set()
        await settle(app, pilot)
        assert text(app, "#status") == ""

    drive(cfg_ready, script, probe_view=slow)


def test_engine_error_is_a_plain_message(cfg_ready):
    def failing(cfg, url, name=None):
        raise LakepullError("the address must start with http:// or https://.")

    async def script(app, pilot):
        await type_in_box(app, pilot, "http://x")
        assert text(app, "#status") == "the address must start with http:// or https://."

    drive(cfg_ready, script, probe_view=failing)


def test_missing_key_points_to_key_set(cfg_ready, site, capsys):
    saved(site)
    site.route = lambda req: Resp({"error": "unauthorized"}, status=401)

    async def script(app, pilot):
        await type_in_box(app, pilot, "cats")
        await pilot.press("r")
        await settle(app, pilot)
        assert "lakepull key set cats" in text(app, "#status")
        await pilot.press("h")
        await settle(app, pilot)
        await type_in_box(app, pilot, site.url("/items"))
        assert "needs a key" in text(app, "#status") and "lakepull save" in text(app, "#status")

    drive(cfg_ready, script)


# ---------- help and quit ----------


def test_help_lists_the_keys_everywhere(cfg_ready, site, capsys):
    saved(site)

    async def script(app, pilot):
        await pilot.press("question_mark")  # empty box: opens help instead of typing
        assert isinstance(app.screen, HelpScreen) and app.query_one("#box", Input).value == ""
        shown = str(app.screen.query_one("#help_text", Static).render())
        for word in ("Enter", "Up / Down", "1 2 3 4", "Tab", "Esc", "h ", "q ", "r "):
            assert word in shown
        await pilot.press("escape")
        assert not isinstance(app.screen, HelpScreen)
        await pilot.press(*"ab", "question_mark")  # text in the box: ? is typed
        assert not isinstance(app.screen, HelpScreen) and app.query_one("#box", Input).value == "ab?"
        await pilot.press("f1")
        assert isinstance(app.screen, HelpScreen)
        await pilot.press("q")  # closes the help, does not quit
        assert not isinstance(app.screen, HelpScreen)
        app.query_one("#box", Input).value = "cats"
        await pilot.press("enter")
        await settle(app, pilot)
        await pilot.press("question_mark")
        assert isinstance(app.screen, HelpScreen)

    drive(cfg_ready, script)


def test_help_fits_80x24(cfg_ready):
    async def script(app, pilot):
        await pilot.press("f1")
        window = app.screen.query_one(".window")
        assert window.region.y >= 0 and window.region.bottom <= 24 and window.region.width <= 80
        assert app.screen.query_one("#h_welcome").region.bottom <= 23  # the button is not pushed off the window

    drive(cfg_ready, script, (80, 24))


def test_help_is_two_columns_one_line_each_at_80_columns(cfg_ready):
    async def script(app, pilot):
        await pilot.press("f1")
        window, page = app.screen.query_one(".window").region, app.screen.query_one("#help_scroll")
        assert window.x >= 2 and window.right <= 78  # off both edges
        lines = str(app.screen.query_one("#help_text", Static).render()).splitlines()
        assert max(map(len, lines)) <= page.region.width - 1  # nothing wraps (1 column for the scrollbar)
        entries = [l for l in lines if l and not l[0].isupper() or l.startswith(("Up", "Enter", "Esc", "Left", "PgUp", "Tab"))]
        assert all(l[KEY_WIDTH] != " " and l[KEY_WIDTH - 1] == " " for l in entries if len(l) > KEY_WIDTH)  # descriptions start in one column

    drive(cfg_ready, script, (80, 24))


def test_help_scrolls_with_keys_on_a_small_screen(cfg_ready):
    async def script(app, pilot):
        await pilot.press("f1")
        page = app.screen.query_one("#help_scroll")
        assert app.focused is page and page.max_scroll_y > 0
        await pilot.press("pagedown")
        await pilot.press("end")
        await pilot.pause()
        assert page.scroll_y == page.max_scroll_y
        await pilot.press("home")
        await pilot.pause()
        assert page.scroll_y == 0

    drive(cfg_ready, script, (80, 24))


def test_q_quits_outside_the_box_and_escape_leaves_the_box(cfg_ready):
    async def script(app, pilot):
        await pilot.press("q")  # inside the box: typed
        assert app.query_one("#box", Input).value == "q"
        await pilot.press("escape")
        assert app.focused is None
        await pilot.press("q")
        await pilot.pause()
        assert not app.is_running or app._exit

    drive(cfg_ready, script)


def test_no_arguments_without_a_terminal_prints_help(capsys):
    assert cli.main([]) == 0  # pytest's stdout is not a terminal
    out = capsys.readouterr().out
    assert "usage: lakepull" in out and "probe" in out


def test_engine_probe_view_and_saved_report(cfg_ready, site, capsys):
    saved(site, run=False)
    assert engine.saved_report(cfg_ready, "cats").startswith("# Probe:")
    assert engine.saved_report(cfg_ready, "nope") is None
    assert engine.url_host("https://API.Example.com:8080/x") == "api.example.com"
    view = engine.probe_view(cfg_ready, "ignored", name="cats")  # a saved name wins over the address
    assert "## Verdict" in view.markdown and view.problem == "" and view.result.ok
    assert len(list((cfg_ready.data_dir / "reports" / "cats").glob("*.md"))) == 2

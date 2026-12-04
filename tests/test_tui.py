"""The Textual screens, driven headless with Textual's pilot (100x30 and 80x24). A real local server answers; nothing leaves the machine."""

import asyncio
import os
import threading
from datetime import datetime, timedelta

import keyring
import pytest
from textual.widgets import DataTable, Input, ListView, Markdown, Static

from lakepull import apis, cli, config, engine
from lakepull.errors import LakepullError
from lakepull.tui.app import EXAMPLE_URL, HelpScreen, LakepullApp, ago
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
        assert text(app, "#try") == f"Try: {EXAMPLE_URL}" and EXAMPLE_URL == "https://api.postalpincode.in/pincode/110001"
        assert text(app, "#tagline") == "See what an API really returns."
        assert str(cfg_ready.data_dir) in text(app, "#datadir") or "~" in text(app, "#datadir")
        assert "No saved APIs yet" in text(app, "#summary")
        assert text(app, "#where") == "Home" and text(app, "#keys") == "? help  ctrl+q quit"
        assert app.query_one("#logo").display is (size[1] >= 30)  # hidden under 30 rows
        assert "lakepull" in text(app, "#logo")
        assert box.region.height >= 3 and box.region.y + box.region.height <= size[1]  # the box fits on screen

    drive(cfg_ready, script, size)


@SIZES
def test_home_summary_and_recent(cfg_ready, site, capsys, size):
    saved(site, ("bees", "cats"), run=True)
    need_key("cats")

    async def script(app, pilot):
        assert text(app, "#summary") == "2 saved APIs  ·  10 rows  ·  1 needs attention"
        assert "! cats: key missing" in text(app, "#attention")
        recent = text(app, "#recent_rows")
        assert "bees" in recent and "ran, 5 rows" in recent and "just now" in recent
        assert app.query_one("#recent").styles.display == ("block" if size[1] >= 30 else "none")

    drive(cfg_ready, script, size)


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
        assert text(app, "#rowcount") == "showing 5 of 5 rows" and app.query_one("#table", DataTable).row_count == 5
        assert "record_hash" not in [str(c.label) for c in app.query_one("#table", DataTable).columns.values()]
        assert "Verdict" in app.query_one("#report_text", Markdown).source
        assert app.query_one("#sidebar", ListView).highlighted_child.name == "cats"
        bar = text(app, "#where")
        assert bar.startswith("cats  ·  5 rows  ·  last run just now  ·  no key needed")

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
        assert text(app, "#rowcount") == "showing 50 of 120 rows"

    drive(cfg_ready, script)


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
        shown = str(app.screen.query_one(Static).render())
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
        box = app.screen.query_one(Static)
        assert box.region.height <= 24 and box.region.width <= 80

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

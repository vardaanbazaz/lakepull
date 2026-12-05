"""Phase 4c: Simple and Developer modes, the welcome, Settings, the Save dialog and the plain overview. Headless, 100x30 and 80x24, local server only."""

import re

import pytest
from textual.widgets import Button, DataTable, ListView, Markdown, RadioButton, Static, Tabs

from lakepull import apis, cli, config, engine, probe
from lakepull.tui import app as tui_app
from lakepull.tui import simple
from lakepull.tui.app import HelpScreen, SaveDialog, SettingsScreen, WelcomeScreen
from conftest import Resp, item, paged
from test_tui import SIZES, click_stable, drive, need_key, saved, settle, text, type_in_box, until

JARGON = re.compile(r"\b(HTTP|JSON|CORS|null|string|[Cc]ontent[- ][Tt]ype|ISO|timestamp|404|401|429)\b")


def rows_route(n=8):
    """n records with 8 fields, long values and an empty value."""
    recs = [{"id": i, "name": f"Place {i}", "city": "Delhi", "long": "x" * 40, "a": "a", "b": "b", "c": "c", "empty": None} for i in range(1, n + 1)]
    return lambda req: Resp({"results": recs})


def overview_text(app) -> str:
    """Everything the Simple overview shows as words."""
    parts = [text(app, w) for w in ("#verdict", "#ov_text", "#ov_more", "#ov_warn", "#ov_checked", "#ov_note", "#next")]
    table = app.query_one("#preview", DataTable)
    parts += [str(c.label) for c in table.columns.values()]
    parts += [str(table.get_cell_at((r, c))) for r in range(table.row_count) for c in range(len(table.columns))]
    parts += [str(b.label) for b in app.query("#buttons Button") if b.display]
    return "\n".join(parts)


def inside(app, widget):
    reg, screen = widget.region, app.size
    return reg.x >= 0 and reg.y >= 0 and reg.x + reg.width <= screen.width and reg.y + reg.height <= screen.height


# ---------- settings.toml ----------


def test_settings_default_missing_and_bad_values(cfg_ready):
    assert config.load_settings() == (config.Settings(), True)  # no file: simple, python, first launch
    config.save_settings(config.Settings("developer", "curl"))
    assert config.load_settings() == (config.Settings("developer", "curl"), False)
    config.settings_file().write_text('mode = "expert"\nlanguage = 3\n', encoding="utf-8")
    assert config.load_settings() == (config.Settings(), False)  # wrong values: defaults, no error
    config.settings_file().write_text("mode = [", encoding="utf-8")
    assert config.load_settings() == (config.Settings(), False)


# ---------- engine pieces ----------


def test_preview_is_plain_text_and_hides_secrets(cfg_ready, site):
    site.route = lambda req: Resp({"data": [{"id": 1, "token": "abcdef", "ok": True, "gone": None, "box": {"x": 1}, "tags": ["a", "b"], "key_like": "A1" * 20, "name": "n\nm"}]})
    r = probe.probe(site.url("/x"))
    assert r.preview == [{"id": "1", "token": "***", "ok": "yes", "gone": "", "box": "…", "tags": "2 items", "key_like": "***", "name": "n m"}]


def test_saved_probe_round_trip_and_old_report(cfg_ready, site, capsys):
    saved(site, run=False)
    r = engine.saved_probe(cfg_ready, "cats")
    assert r.ok and r.records["count"] == 2 and len(r.preview) == 2
    for twin in (cfg_ready.data_dir / "reports" / "cats").glob("*.json"):
        twin.unlink()
    assert engine.saved_probe(cfg_ready, "cats") is None  # an old report has no .json


def test_suggest_name():
    assert engine.suggest_name("https://api.postalpincode.in/pincode/110001") == "postalpincode"
    assert engine.suggest_name("https://www.example.com/x") == "example"
    assert engine.suggest_name("http://127.0.0.1:8000/items") == "myapi"
    assert apis.check_name(engine.suggest_name("https://api.open-meteo.com/v1"))  # always a valid name


# ---------- onboarding ----------


def test_welcome_only_on_first_launch_and_writes_settings(cfg_ready):
    async def first(app, pilot):
        assert isinstance(app.screen, WelcomeScreen)
        assert not config.settings_file().exists()  # nothing written until it ends
        assert "lakepull shows you" in text(app.screen, "#w_text") and app.screen.query_one("#w_skip").display
        await pilot.click("#w_next")
        await until(pilot, lambda: app.screen.step == 1, what="welcome step 1")
        assert app.screen.query_one("#w_example").display and app.screen.query_one("#w_skip").display
        await pilot.click("#w_next")
        await until(pilot, lambda: app.screen.step == 2 and "Are you new to APIs?" in text(app.screen, "#w_text"), what="welcome step 2")
        assert app.screen.query_one("#w_skip").display
        await pilot.click("#w_dev")
        await until(pilot, lambda: not isinstance(app.screen, WelcomeScreen), what="welcome closed")
        assert config.load_settings() == (config.Settings("developer", "python"), False)

    drive(cfg_ready, first, mode=None)

    async def second(app, pilot):
        assert not isinstance(app.screen, WelcomeScreen) and app.settings.mode == "developer"

    drive(cfg_ready, second, mode=None)


@pytest.mark.parametrize("step", [0, 1, 2])
def test_skip_on_every_step_writes_the_default(cfg_ready, step):
    async def script(app, pilot):
        for _ in range(step):
            await pilot.click("#w_next")
        await pilot.click("#w_skip")
        await settle(app, pilot)
        assert not isinstance(app.screen, WelcomeScreen)
        assert config.load_settings() == (config.Settings("simple", "python"), False)

    drive(cfg_ready, script, mode=None)


@SIZES
def test_welcome_example_lands_on_its_overview(cfg_ready, site, monkeypatch, size):
    site.route = rows_route()
    monkeypatch.setattr(tui_app, "EXAMPLE_URL", site.url("/example"))

    async def script(app, pilot):
        await pilot.click("#w_next")
        await pilot.click("#w_example")
        await settle(app, pilot)
        w = app.screen
        assert isinstance(w, WelcomeScreen) and w.step == 1  # the preview shows inside the welcome
        assert text(w, "#w_verdict") == "✓ This API works." and w.query_one("#w_preview", DataTable).row_count == 3
        assert not w.query_one("#w_example").display and w.query_one("#w_save").display
        for b in ("#w_save", "#w_next", "#w_skip", "#w_preview"):
            assert inside(app, w.query_one(b)), b
        await pilot.click("#w_save")
        await settle(app, pilot)
        assert apis.exists("myapi") and "Saved as myapi" in text(w, "#w_note") and not w.query_one("#w_save").display
        await pilot.click("#w_next")
        assert w.step == 2 and inside(app, w.query_one("#w_simple")) and inside(app, w.query_one("#w_skip"))
        assert w.query_one("#w_skip").region.right <= w.query_one(".window").region.right - 1  # not cut off by the window
        await pilot.click("#w_simple")
        await settle(app, pilot)
        assert app.mode == "home" and not isinstance(app.screen, WelcomeScreen)  # lands on the dashboard
        assert [c.id for c in app.query(".card")] == ["card_myapi"]
        assert config.load_settings() == (config.Settings("simple", "python"), False)

    drive(cfg_ready, script, size, mode=None)


def test_welcome_skip_from_the_workspace_lands_on_the_dashboard(cfg_ready, site):
    site.route = rows_route()

    async def script(app, pilot):
        await type_in_box(app, pilot, site.url("/x"))
        assert app.mode == "workspace"
        await pilot.press("question_mark")
        await pilot.click("#h_welcome")
        await settle(app, pilot)
        await pilot.press("escape")  # Skip
        await settle(app, pilot)
        assert app.mode == "home" and app.focused is app.query_one("#box")

    drive(cfg_ready, script, mode="simple")


def test_help_and_settings_can_show_the_welcome_again(cfg_ready):
    async def script(app, pilot):
        await pilot.press("question_mark")
        assert isinstance(app.screen, HelpScreen)
        await pilot.click("#h_welcome")
        await settle(app, pilot)
        assert isinstance(app.screen, WelcomeScreen) and app.screen.step == 0
        await pilot.click("#w_skip")
        await settle(app, pilot)
        await pilot.click("#open_settings")
        await settle(app, pilot)
        assert isinstance(app.screen, SettingsScreen)
        await pilot.click("#s_welcome")
        await settle(app, pilot)
        assert isinstance(app.screen, WelcomeScreen)

    drive(cfg_ready, script)


# ---------- Home ----------


@SIZES
def test_home_has_buttons_and_one_line_for_what_to_do_next(cfg_ready, site, monkeypatch, size):
    site.route = rows_route()
    monkeypatch.setattr(tui_app, "EXAMPLE_URL", site.url("/example"))

    async def script(app, pilot):
        for b in ("#try_example", "#open_settings"):
            assert app.query_one(b).display and inside(app, app.query_one(b))
        assert text(app, "#next").startswith("Next: paste an API address")
        assert inside(app, app.query_one("#box")) and inside(app, app.query_one("#next"))
        await pilot.click("#try_example")
        await settle(app, pilot)
        assert app.mode == "workspace" and "This API works" in text(app, "#verdict")
        await pilot.press("escape")  # leaves the tab, then the sidebar, then Home
        await pilot.press("escape")
        await settle(app, pilot)
        await pilot.click("#open_settings")
        assert isinstance(app.screen, SettingsScreen)

    drive(cfg_ready, script, size, mode="simple")


def test_bottom_line_says_ctrl_q_only_while_the_box_has_focus(cfg_ready, site):
    site.route = rows_route()

    async def script(app, pilot):
        assert text(app, "#keys") == "? help  ctrl+q quit"
        await pilot.press("escape")  # leaves the box
        assert text(app, "#keys") == "? help  q quit"
        await pilot.press("slash")
        assert text(app, "#keys") == "? help  ctrl+q quit"
        await type_in_box(app, pilot, site.url("/x"))
        assert text(app, "#keys") == "? help  q quit"  # the sidebar has focus

    drive(cfg_ready, script, mode="simple")


# ---------- sidebar ----------


def test_sidebar_has_home_and_a_saved_apis_heading(cfg_ready, site, capsys):
    saved(site, ("bees", "cats"))

    async def script(app, pilot):
        await type_in_box(app, pilot, "cats")
        box = app.query_one("#sidebar", ListView)
        labels = [str(i.query_one("Label").render()) for i in box.children]
        assert labels == ["Home", "Saved APIs", "bees", "cats"]
        assert box.highlighted_child.name == "cats"
        await pilot.press("up")
        assert box.highlighted_child.name == "bees"
        await pilot.press("up")  # the heading is skipped
        assert box.highlighted_child.name == "@home"
        await pilot.press("enter")
        await settle(app, pilot)
        assert app.mode == "home"

    drive(cfg_ready, script, mode="simple")


# ---------- the simple overview ----------


@SIZES
def test_overview_of_a_working_api(cfg_ready, site, size):
    site.route = rows_route(8)

    async def script(app, pilot):
        await type_in_box(app, pilot, site.url("/items"))
        verdict, body = text(app, "#verdict"), text(app, "#ov_text")
        assert verdict == "✓ This API works."
        assert 'It returns 8 items called "results".' in body
        assert "Each one has 8 fields: id, name, city, long, a, b and 2 more." in body
        assert re.search(r"It sends everything at once, and answered (in \d\.\d seconds|almost at once)\.", body)
        table = app.query_one("#preview", DataTable)
        assert table.row_count == 5  # five real records
        cols = [str(c.label) for c in table.columns.values()]
        assert cols[:2] == ["id", "name"] and 2 <= len(cols) <= 6
        assert all(len(str(table.get_cell_at((r, c)))) <= 25 for r in range(5) for c in range(len(cols)))
        assert "x" * 24 + "…" in [str(table.get_cell_at((0, i))) for i in range(len(cols))] or "long" not in cols  # cut at 25
        assert text(app, "#ov_more").startswith("... 3 more")
        assert text(app, "#ov_checked") == "Checked just now"
        assert "always empty: empty" in text(app, "#ov_warn")
        assert not JARGON.search(overview_text(app)), JARGON.search(overview_text(app))
        for b in ("b_save", "b_code", "b_full"):
            assert app.query_one(f"#{b}").display and inside(app, app.query_one(f"#{b}")), b
        assert not app.query_one("#b_load").display and not app.query_one("#b_see").display
        assert text(app, "#next") == "Next: press Save this API to keep it, or Get the code to use it."
        assert text(app, "#status") == "" and not app.query_one("#full").display

    drive(cfg_ready, script, size, mode="simple")


def test_preview_fits_a_narrow_screen_and_names_the_hidden_fields(cfg_ready, site):
    site.route = rows_route(8)

    async def script(app, pilot):
        await type_in_box(app, pilot, site.url("/items"))
        table = app.query_one("#preview", DataTable)
        assert len(table.columns) < 6
        assert "more fields not shown here" in text(app, "#ov_more")

    drive(cfg_ready, script, (80, 24), mode="simple")


def test_overview_slow_and_rate_limit_warnings_only_when_they_apply(cfg_ready, site, monkeypatch):
    site.route = lambda req: Resp({"results": [{"id": 1, "name": "a"}]}, headers={"X-RateLimit-Limit": "100", "X-RateLimit-Reset": "3600"})
    monkeypatch.setattr(probe, "SLOW_MS", 0)
    monkeypatch.setattr(simple, "SLOW_MS", 0)

    async def script(app, pilot):
        await type_in_box(app, pilot, site.url("/items"))
        warn = text(app, "#ov_warn")
        assert "It is slow: it took" in warn and "It only lets you ask 100 times" in warn
        assert "empty" not in warn and warn.count("Heads up") == 2

    drive(cfg_ready, script, mode="simple")


@pytest.mark.parametrize(
    "resp, verdict, reason",
    [
        (Resp("<html><body>hi</body></html>", ctype="text/html"), "✗ This API is not working.", "web page for people"),
        (Resp({"error": "nope"}, status=404), "✗ This API is not working.", "Nothing was found at this address"),
        (Resp({"error": "unauthorized"}, status=401), "✗ This API needs a key.", "wants a key"),
        (Resp({"results": []}), "✗ This API is not working.", "the list was empty"),
        (Resp([{"Status": "Error", "Message": "No records found"}]), "✗ Not working: it answered, but what it says is: Error", "No records found"),
    ],
    ids=["web page", "not found", "needs a key", "empty list", "error inside the answer"],
)
def test_overview_of_a_problem_has_no_jargon(cfg_ready, site, resp, verdict, reason):
    site.route = lambda req: resp

    async def script(app, pilot):
        await type_in_box(app, pilot, site.url("/items"))
        assert text(app, "#verdict").startswith(verdict) or verdict in text(app, "#verdict")
        assert reason in text(app, "#verdict") + text(app, "#ov_text")
        assert not JARGON.search(overview_text(app)) and not app.query_one("#b_save").display
        assert text(app, "#next").startswith("Next:")

    drive(cfg_ready, script, mode="simple")


def test_full_report_for_one_api_and_back(cfg_ready, site):
    site.route = rows_route(3)

    async def script(app, pilot):
        await type_in_box(app, pilot, site.url("/items"))
        await pilot.click("#b_full")
        assert app.query_one("#full").display and not app.query_one("#overview").display
        assert "## Verdict" in app.query_one("#report_text", Markdown).source
        assert text(app, "#next").startswith("Next: press Back to the simple view")
        await click_stable(pilot, "#b_back")
        assert app.query_one("#overview").display and not app.query_one("#full").display
        assert app.settings.mode == "simple"  # only this one view changed

    drive(cfg_ready, script, mode="simple")


# ---------- save, load, see ----------


@SIZES
def test_save_dialog_saves_and_the_screen_switches_to_a_saved_api(cfg_ready, site, size):
    site.route = rows_route(3)

    async def script(app, pilot):
        await type_in_box(app, pilot, site.url("/items"))
        await pilot.click("#b_save")
        await until(pilot, lambda: isinstance(app.screen, SaveDialog), what="Save dialog open")
        box = app.screen.query_one("#save_name")
        assert box.value == "myapi" and inside(app, app.screen.query_one("#save_ok"))
        box.value = "Bad Name!"
        await click_stable(pilot, "#save_ok")
        await until(pilot, lambda: "not a valid API name" in text(app.screen, "#save_err"), what="bad-name error")
        assert isinstance(app.screen, SaveDialog)
        box.value = "places"
        await until(pilot, lambda: box.value == "places", what="name typed")
        box.focus()
        await pilot.press("enter")  # Enter in the name box saves, like the button
        await until(pilot, lambda: not isinstance(app.screen, SaveDialog) and app.current == "places", what="Save dialog closed, places open")
        assert apis.exists("places") and app.current == "places"
        assert text(app, "#ov_note") == "Saved as places." and "This API works" in text(app, "#verdict")
        assert not app.query_one("#b_save").display and app.query_one("#b_load").display and not app.query_one("#b_see").display
        assert text(app, "#next") == "Next: press Load data now to download the items."
        assert [i.name for i in app.query_one("#sidebar", ListView).children][2:] == ["places"]
        assert len(site.requests) <= 3  # the probe the user saw was saved, not asked for again

    drive(cfg_ready, script, size, mode="simple")


def test_save_dialog_refuses_a_name_in_use_and_cancel_saves_nothing(cfg_ready, site, capsys):
    saved(site, ("cats",), run=False)
    site.route = rows_route(3)

    async def script(app, pilot):
        await type_in_box(app, pilot, site.url("/items"))
        await pilot.click("#b_save")
        app.screen.query_one("#save_name").value = "cats"
        await pilot.click("#save_ok")
        await settle(app, pilot)
        assert "already have an API with that name" in text(app.screen, "#save_err")
        await click_stable(pilot, "#save_cancel")
        await settle(app, pilot)
        assert apis.names() == ["cats"] and app.current is None

    drive(cfg_ready, script, mode="simple")


def test_load_data_now_then_see_the_data(cfg_ready, site, capsys):
    saved(site, ("cats",), run=False)

    async def script(app, pilot):
        await type_in_box(app, pilot, "cats")
        assert "This API works" in text(app, "#verdict") and text(app, "#ov_checked").startswith("Checked ")
        assert app.query_one("#b_load").display and not app.query_one("#b_see").display and not app.query_one("#b_save").display
        await pilot.click("#b_load")
        await settle(app, pilot)
        assert text(app, "#ov_note") == "Loaded 5 rows."
        assert app.query_one("#b_see").display and text(app, "#next") == "Next: press See the data to look at the rows."
        assert app.query_one("#table", DataTable).row_count == 5
        await click_stable(pilot, "#b_see")
        assert app.query_one("#tabs").active == "data"
        assert text(app, "#rowcount").startswith("Showing 5 of 5 rows")

    drive(cfg_ready, script, mode="simple")


def test_a_saved_api_that_needs_a_key_says_so_plainly(cfg_ready, site, capsys):
    saved(site, ("cats",), run=False)
    need_key("cats")
    site.route = lambda req: Resp({"error": "unauthorized"}, status=401)

    async def script(app, pilot):
        await type_in_box(app, pilot, "cats")
        await pilot.press("r")
        await settle(app, pilot)
        assert text(app, "#verdict") == "✗ This API needs a key."
        assert "lakepull key set cats" in text(app, "#ov_text")
        assert not JARGON.search(overview_text(app))

    drive(cfg_ready, script, mode="simple")


# ---------- modes ----------


@SIZES
def test_mode_switch_changes_the_report_the_tabs_and_the_keys(cfg_ready, site, size):
    site.route = rows_route(3)

    async def script(app, pilot):
        await type_in_box(app, pilot, site.url("/items"))
        tabs = app.query_one("#tabs")
        labels = lambda: [str(t.label) for t in app.query("Tab") if t.display]  # noqa: E731
        assert labels() == ["1 Overview", "2 Data", "3 Ask", "4 Code"]
        assert app.query_one("#overview").display and not app.query_one("#full").display
        await pilot.press("4")  # Code
        assert tabs.active == "snippets" and "import requests" in text(app, "#code")
        await pilot.press("1")
        await pilot.press("5")  # nothing: there are four tabs
        assert tabs.active == "report"

        await pilot.press("escape")
        await pilot.press("s")
        assert isinstance(app.screen, SettingsScreen)
        app.screen.query_one("#m_developer", RadioButton).value = True
        await settle(app, pilot)
        assert app.settings.mode == "developer" and config.load_settings()[0].mode == "developer"  # applied and saved at once
        await pilot.click("#s_close")
        await settle(app, pilot)
        assert labels() == ["1 Report", "2 Data", "3 Query", "4 Snippets"]
        assert not app.query_one("#overview").display and app.query_one("#full").display
        assert "## Verdict" in app.query_one("#report_text", Markdown).source
        assert len(site.requests) <= 3  # no probing again to redraw
        await pilot.press("3")
        assert tabs.active == "query"

        await pilot.press("s")
        app.screen.query_one("#m_simple", RadioButton).value = True
        await settle(app, pilot)
        await pilot.press("escape")
        await settle(app, pilot)
        assert labels() == ["1 Overview", "2 Data", "3 Ask", "4 Code"] and app.query_one("#overview").display

    drive(cfg_ready, script, size, mode="simple")


def test_developer_mode_keeps_the_full_report_and_tabs(cfg_ready, site):
    site.route = rows_route(3)

    async def script(app, pilot):
        await type_in_box(app, pilot, site.url("/items"))
        assert not app.query_one("#overview").display and app.query_one("#full").display
        assert not app.query_one("#b_back").display
        assert [str(t.label) for t in app.query("Tab") if t.display] == ["1 Report", "2 Data", "3 Query", "4 Snippets"]

    drive(cfg_ready, script, mode="developer")


def test_code_tab_uses_the_default_language_and_switches(cfg_ready, site):
    site.route = rows_route(3)
    config.save_settings(config.Settings("simple", "javascript"))

    async def script(app, pilot):
        await type_in_box(app, pilot, site.url("/items"))
        await pilot.click("#b_code")
        assert app.query_one("#tabs").active == "snippets" and "fetch(" in text(app, "#code")
        await pilot.click("#lang_curl")
        assert text(app, "#code").startswith("curl")
        await pilot.press("escape")
        await pilot.press("s")
        app.screen.query_one("#l_python", RadioButton).value = True
        await settle(app, pilot)
        assert app.lang == "python" and config.load_settings()[0].language == "python" and "import requests" in text(app, "#code")

    drive(cfg_ready, script, mode="keep")


# ---------- the active tab is readable ----------


def _luminance(colour) -> float:
    def lin(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    r, g, b = colour.triplet
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def contrast(style) -> float:
    a, b = sorted((_luminance(style.color), _luminance(style.bgcolor)), reverse=True)
    return (a + 0.05) / (b + 0.05)


@pytest.mark.parametrize("mode", ["simple", "developer"])
def test_active_tab_label_is_readable_with_and_without_focus(cfg_ready, site, mode):
    site.route = rows_route(3)

    async def script(app, pilot):
        await type_in_box(app, pilot, site.url("/items"))
        tab = app.query_one("Tab.-active")
        assert str(tab.label) in ("1 Overview", "1 Report")
        assert contrast(tab.rich_style) >= 4.5, tab.rich_style
        app.query_one(Tabs).focus()  # focus used to paint the active tab as one solid block
        await settle(app, pilot)
        tab = app.query_one("Tab.-active")
        assert tab.rich_style.color != tab.rich_style.bgcolor and contrast(tab.rich_style) >= 4.5, tab.rich_style

    drive(cfg_ready, script, mode=mode)


# ---------- text wraps, nothing is cut at the right edge ----------


def test_long_text_wraps_on_home_and_in_the_workspace(cfg_ready, site, capsys):
    site.route = rows_route(3)

    async def script(app, pilot):
        statics = [w for w in app.query("#home Static") if w.id not in ("logo", "gap")]
        await type_in_box(app, pilot, site.url("/items"))  # (Home is hidden now; check it first below)
        for wid in ("#verdict", "#ov_text", "#next"):
            w = app.query_one(wid)
            assert w.region.x + w.region.width <= app.size.width and w.styles.height.unit.name == "AUTO", wid
        where = app.query_one("#where")  # the bar stays one line: a long name ends in "…" instead of wrapping
        assert where.region.right <= app.size.width and where.region.height == 1 and where.styles.text_wrap == "nowrap"
        assert statics

    async def home(app, pilot):
        for w in app.query("#home Static"):
            assert w.region.x + w.region.width <= app.size.width, w.id
            assert w.styles.height.unit.name == "AUTO" or w.styles.text_overflow == "ellipsis", w.id  # card lines are cut with …

    drive(cfg_ready, home, (80, 24), mode="simple")
    drive(cfg_ready, script, (80, 24), mode="simple")

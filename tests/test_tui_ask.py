"""Phase 4e screens: Add a key, Up/Down between the box and the cards, the Query tab (Ask and SQL), Save as CSV / JSON. Headless, 120x35 and 80x24, local server only."""

import json
from pathlib import Path

import pytest
from textual.widgets import DataTable, Input, Select, Static

from lakepull import apis, cli, engine
from lakepull.tui.app import AskDialog, KeyDialog
from conftest import Resp
from test_ask_keys import SECRET, SHOP, everything_on_disk, locked, shop
from test_tui import click_stable, drive, saved, settle, text, type_in_box, until

SIZES = pytest.mark.parametrize("size", [(120, 35), (80, 24)], ids=["120x35", "80x24"])


def grid(app, table="#q_table"):
    t = app.query_one(table, DataTable)
    return [str(c.label) for c in t.columns.values()], [[str(v) for v in t.get_row_at(i)] for i in range(t.row_count)]


def screen_text(app) -> str:
    """Every word on the screen: the drawing itself and each Static's text."""
    return app.export_screenshot() + "\n".join(str(s.render()) for s in app.screen.query(Static))


async def open_ask(app, pilot, name="shop"):
    await type_in_box(app, pilot, name)
    await pilot.press("3")
    await until(pilot, lambda: app.query_one("#tabs").active == "query" and app.cols is not None, what="the Query tab with the table's columns")


async def pick(app, pilot, button, *chosen, text_in=""):
    """Press a ready-made question that needs a choice and answer its window."""
    app.query_one(f"#{button}").press()
    await until(pilot, lambda: isinstance(app.screen, AskDialog), what="the question's window")
    for i, value in enumerate(chosen):
        app.screen.query_one(f"#pick{i}", Select).value = value
    if text_in:
        app.screen.query_one("#ask_text", Input).value = text_in
    app.screen.query_one("#ask_ok").press()
    await until(pilot, lambda: not isinstance(app.screen, AskDialog), what="the window closes")


# ---------- Add a key ----------


@SIZES
def test_key_dialog_keeps_the_key_and_probes_again(cfg_ready, site, capsys, fake_keyring, size):
    locked(site, capsys)

    async def script(app, pilot):
        await type_in_box(app, pilot, "locked")
        await pilot.press("r")
        await until(pilot, lambda: app.result is not None and app.result.outcome == "auth", what="the probe says a key is needed")
        assert text(app, "#verdict") == "✗ This API needs a key." and app.query_one("#b_key").display
        await click_stable(pilot, "#b_key")
        await until(pilot, lambda: isinstance(app.screen, KeyDialog), what="the Add a key window")
        words = screen_text(app)
        assert "A key is a private password" in words and "keychain" in words and "127.0.0.1" in words
        box = app.screen.query_one("#key_value", Input)
        assert box.password and app.focused is box
        box.value = SECRET
        assert SECRET not in screen_text(app).replace(box.value, "")  # drawn as dots (the value itself is only in the box)
        await pilot.press("enter")
        await until(pilot, lambda: not isinstance(app.screen, KeyDialog), what="the window closes")
        await until(pilot, lambda: app.result is not None and app.result.ok, what="probed again with the key")
        assert fake_keyring.store == {("lakepull", "127.0.0.1"): SECRET}
        assert text(app, "#verdict") == "✓ This API works." and "Key saved in your keychain" in text(app, "#ov_note")
        assert not app.query_one("#b_key").display and "key stored" in app.where + app.key_text
        assert SECRET not in screen_text(app) and SECRET not in everything_on_disk(cfg_ready) and SECRET not in app.report_md

    drive(cfg_ready, script, size, mode="simple")


def test_key_dialog_wrong_key_stays_open_and_stores_nothing(cfg_ready, site, capsys, fake_keyring):
    locked(site, capsys)

    async def script(app, pilot):
        await type_in_box(app, pilot, "locked")
        await pilot.press("r")
        await until(pilot, lambda: app.result is not None and app.result.outcome == "auth")
        await click_stable(pilot, "#b_key")
        await until(pilot, lambda: isinstance(app.screen, KeyDialog))
        app.screen.query_one("#key_value", Input).value = "not-the-key"
        await pilot.press("enter")
        await until(pilot, lambda: "did not accept that key" in text(app.screen, "#key_err"), what="the plain problem")
        assert isinstance(app.screen, KeyDialog) and "not-the-key" not in screen_text(app)
        assert fake_keyring.store == {} and app.result.outcome == "auth"
        await pilot.press("escape")  # Cancel keeps things as they were
        await until(pilot, lambda: not isinstance(app.screen, KeyDialog))
        assert fake_keyring.store == {}

    drive(cfg_ready, script, mode="simple")


def test_key_dialog_without_a_keychain_explains_the_variable(cfg_ready, site, capsys, fake_keyring, monkeypatch):
    from lakepull import keys

    locked(site, capsys)
    monkeypatch.setattr(keys, "backend", lambda: keys.Backend(False, "none", "this machine has no keychain service"))

    async def script(app, pilot):
        await type_in_box(app, pilot, "locked")
        await pilot.press("r")
        await until(pilot, lambda: app.result is not None and app.result.outcome == "auth")
        await click_stable(pilot, "#b_key")
        await until(pilot, lambda: isinstance(app.screen, KeyDialog))
        words = " ".join(str(s.render()) for s in app.screen.query(Static))
        assert "no keychain" in words and "LAKEPULL_KEY_127_0_0_1" in words and str(app.screen.query_one("#key_ok").label) == "Use key once"
        app.screen.query_one("#key_value", Input).value = SECRET
        await pilot.press("enter")
        await until(pilot, lambda: not isinstance(app.screen, KeyDialog))
        await until(pilot, lambda: app.result is not None and app.result.ok)
        assert fake_keyring.store == {} and "LAKEPULL_KEY_127_0_0_1" in text(app, "#ov_note") and "not kept" in text(app, "#ov_note")
        assert SECRET not in screen_text(app) and SECRET not in everything_on_disk(cfg_ready)

    drive(cfg_ready, script, mode="simple")


def test_key_for_an_address_not_saved_then_save_it(cfg_ready, site, capsys, fake_keyring):
    site.route = lambda req: Resp({"data": SHOP}) if req.query.get("api_key") == SECRET else Resp({"error": "unauthorized"}, status=401)

    async def script(app, pilot):
        await type_in_box(app, pilot, site.url("/items"))
        assert app.result.outcome == "auth" and "Press Add a key" in text(app, "#ov_text")
        await click_stable(pilot, "#b_key")
        await until(pilot, lambda: isinstance(app.screen, KeyDialog))
        app.screen.query_one("#key_value", Input).value = SECRET
        await pilot.press("enter")
        await until(pilot, lambda: not isinstance(app.screen, KeyDialog))
        await until(pilot, lambda: app.result is not None and app.result.ok)
        assert app.key_place.text == "query:api_key"
        await click_stable(pilot, "#b_save")
        await until(pilot, lambda: app.screen.query("#save_name"), what="the Save window")
        app.screen.query_one("#save_name", Input).value = "locked"
        await pilot.press("enter")
        await until(pilot, lambda: app.current == "locked" and not app.busy, what="saved")
        assert apis.load("locked").key_placement.text == "query:api_key"  # where the key goes was kept, the key itself is in the keychain
        assert engine.key_state("locked") == "key stored" and SECRET not in everything_on_disk(cfg_ready)

    drive(cfg_ready, script, mode="simple")


def test_developer_mode_has_the_button_too_and_no_key_no_button(cfg_ready, site, capsys, fake_keyring):
    saved(site, ("cats",), run=False)

    async def script(app, pilot):
        await type_in_box(app, pilot, "cats")
        assert not app.query_one("#b_key_dev").display and not app.query_one("#b_key").display  # works without a key
        site.route = lambda req: Resp({"error": "unauthorized"}, status=401)
        await pilot.press("r")
        await until(pilot, lambda: app.result is not None and app.result.outcome == "auth")
        assert app.query_one("#b_key_dev").display and "Press Add a key" in text(app, "#status")

    drive(cfg_ready, script)


# ---------- Home: Up and Down ----------


@SIZES
def test_up_from_an_empty_box_goes_to_the_last_card_row_and_down_comes_back(cfg_ready, site, capsys, size):
    saved(site, ("a1", "a2", "a3", "a4", "a5"), run=False)

    async def script(app, pilot):
        box = app.query_one("#box", Input)
        assert app.focused is box and box.value == ""
        await pilot.press("up")
        opens = list(app.query(".c_open"))
        lowest = max(b.region.y for b in opens)
        assert app.focused.has_class("c_open") and app.focused.region.y == lowest
        assert app.focused.region.x == min(b.region.x for b in opens if b.region.y == lowest)  # the first button of that row
        await pilot.press("down")
        assert app.focused is box
        await pilot.press("down")  # still: Down in an empty box walks the saved names
        assert box.value == "a1"
        await pilot.press("up")  # the box now holds a name: Up walks too
        assert app.focused is box

    drive(cfg_ready, script, size)


def test_up_from_the_box_with_no_saved_apis_reaches_the_example_button(cfg_ready):
    async def script(app, pilot):
        await pilot.press("up")
        assert app.focused is app.query_one("#card_try")
        await pilot.press("down")
        assert app.focused is app.query_one("#box")

    drive(cfg_ready, script)


# ---------- Query tab: Ask (Simple) ----------


@SIZES
def test_ask_presets_answer_in_a_table_with_one_line_saying_what_was_asked(cfg_ready, site, capsys, size):
    shop(site, capsys)

    async def script(app, pilot):
        await open_ask(app, pilot)
        assert not app.query_one("#q_box").display and app.query_one("#q_presets").display
        assert "Pick a question to ask about shop" in text(app, "#q_intro")

        app.query_one("#p_count").press()
        await until(pilot, lambda: grid(app)[1] == [["5"]], what="the count")
        assert grid(app)[0] == ["rows"]
        assert text(app, "#q_said") == "You asked: how many rows are in shop.  ·  1 row"

        app.query_one("#p_new").press()
        await until(pilot, lambda: len(grid(app)[1]) == 5, what="the newest rows")
        assert "record_hash" not in grid(app)[0] and "newest" in text(app, "#q_said")

        await pick(app, pilot, "p_by", "kind")
        await until(pilot, lambda: grid(app)[0] == ["kind", "rows"], what="count by kind")
        assert grid(app)[1][0] == ["food", "2"] and sorted(grid(app)[1]) == [["drink", "2"], ["food", "2"], ["tool", "1"]]
        assert text(app, "#q_said") == "You asked: how many rows shop has for each kind, the most common first.  ·  3 rows"

        await pick(app, pilot, "p_avg", "price", "kind")
        await until(pilot, lambda: grid(app)[0] == ["kind", "average", "lowest", "highest"], what="average by kind")
        assert grid(app)[1] == [["drink", "2.5", "2.0", "3.0"], ["food", "5.0", "4.0", "6.0"], ["tool", "9.5", "9.5", "9.5"]]
        assert text(app, "#q_said").startswith("You asked: the average, lowest and highest price for each kind.")

        await pick(app, pilot, "p_find", "name", text_in="APPLE")
        await until(pilot, lambda: len(grid(app)[1]) == 2, what="find")
        assert sorted(r[1] for r in grid(app)[1]) == ["Apple pie", "apple tart"]
        assert 'where name contains "APPLE"' in text(app, "#q_said")

    drive(cfg_ready, script, size, mode="simple")


def test_ask_find_needs_some_text_and_a_table_needs_data(cfg_ready, site, capsys):
    shop(site, capsys)
    saved(site, ("empty",), run=False)

    async def script(app, pilot):
        await open_ask(app, pilot)
        app.query_one("#p_find").press()
        await until(pilot, lambda: isinstance(app.screen, AskDialog))
        app.screen.query_one("#ask_ok").press()
        await until(pilot, lambda: text(app.screen, "#ask_err") == "Type what to look for.")
        await pilot.press("escape")
        await until(pilot, lambda: not isinstance(app.screen, AskDialog))
        assert grid(app)[1] == []  # nothing ran
        await pilot.press("h")
        await settle(app, pilot)
        await type_in_box(app, pilot, "empty")
        await pilot.press("3")
        await until(pilot, lambda: app.query_one("#tabs").active == "query" and not app.busy)
        assert not app.query_one("#q_presets").display and "has data" in text(app, "#q_intro")

    drive(cfg_ready, script, mode="simple")


# ---------- Query tab: SQL (Developer) ----------


def test_sql_box_runs_select_and_refuses_the_rest(cfg_ready, site, capsys):
    shop(site, capsys)

    async def script(app, pilot):
        await open_ask(app, pilot)
        box = app.query_one("#q_box", Input)
        assert box.display and app.focused is not box  # the number keys still work after pressing 3
        box.focus()
        box.value = "SELECT kind, count(*) AS n FROM shop GROUP BY kind ORDER BY n DESC, kind"
        await pilot.press("enter")
        await until(pilot, lambda: len(grid(app)[1]) == 3, what="the result")
        assert grid(app) == (["kind", "n"], [["drink", "2"], ["food", "2"], ["tool", "1"]]) and text(app, "#q_said") == "3 rows"

        for bad in ("DELETE FROM shop", "DROP TABLE shop", "SELECT 1; DROP TABLE shop", "INSERT INTO shop (id) VALUES (99)"):
            box.value = bad
            await pilot.press("enter")
            await until(pilot, lambda: "only questions that start with SELECT" in text(app, "#q_err"), what=f"{bad!r} refused")
            assert grid(app)[1] == [] and text(app, "#q_said") == ""
        box.value = "SELEC 1"
        await pilot.press("enter")
        await until(pilot, lambda: text(app, "#q_err").startswith("query failed:"), what="DuckDB's own words for a typo")
        box.value = ""
        await pilot.press("enter")
        await until(pilot, lambda: text(app, "#q_err") == "Type a SELECT first.")
        assert engine.run_query(cfg_ready, "SELECT count(*) FROM shop").rows == [(5,)]  # nothing changed

    drive(cfg_ready, script)


def test_developer_presets_fill_the_box_with_their_sql(cfg_ready, site, capsys):
    shop(site, capsys)

    async def script(app, pilot):
        await open_ask(app, pilot)
        box = app.query_one("#q_box", Input)
        app.query_one("#p_count").press()
        await until(pilot, lambda: box.value == 'SELECT count(*) AS rows FROM "shop"', what="the box is filled")
        assert grid(app)[1] == [] and "Press Enter to run it" in text(app, "#q_said")  # filled, not run
        await pick(app, pilot, "p_by", "kind")
        await until(pilot, lambda: box.value.startswith('SELECT "kind", count(*) AS rows FROM "shop" GROUP BY "kind"'))
        await pilot.press("enter")
        await until(pilot, lambda: len(grid(app)[1]) == 3)
        assert grid(app)[0] == ["kind", "rows"]

    drive(cfg_ready, script)


@SIZES
def test_query_tab_fits_the_screen(cfg_ready, site, capsys, size):
    shop(site, capsys)

    async def script(app, pilot):
        await open_ask(app, pilot)
        app.query_one("#p_count").press()
        await until(pilot, lambda: grid(app)[1] == [["5"]])
        for widget in ("#q_presets", "#q_said", "#q_table"):
            r = app.query_one(widget).region
            assert r.x >= 0 and r.y >= 0 and r.right <= size[0] and r.bottom <= size[1], widget
        assert all(b.region.right <= size[0] for b in app.query("#q_presets Button"))

    drive(cfg_ready, script, size, mode="simple")


# ---------- Export ----------


def test_export_writes_csv_and_json_to_downloads(cfg_ready, site, capsys, tmp_path, monkeypatch):
    shop(site, capsys)
    home = tmp_path / "home"
    (home / "Downloads").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)

    async def script(app, pilot):
        await type_in_box(app, pilot, "shop")
        await pilot.press("2")
        await until(pilot, lambda: app.rows is not None and app.query_one("#export_row").display)
        app.query_one("#x_csv").press()
        csv = home / "Downloads" / "shop.csv"
        await until(pilot, lambda: csv.is_file() and "Open the folder" in text(app, "#export_note"), what="the CSV")
        assert text(app, "#export_note") == f"Saved 5 rows as CSV: {csv}\nOpen the folder: {home / 'Downloads'}"
        assert csv.read_text().splitlines()[0].startswith("id,") and len(csv.read_text().splitlines()) == 6
        app.query_one("#x_json").press()
        js = home / "Downloads" / "shop.json"
        await until(pilot, lambda: js.is_file() and "JSON" in text(app, "#export_note"), what="the JSON")
        data = json.loads(js.read_text())
        assert len(data) == 5 and {r["name"] for r in data} >= {"Tea", "Mug"} and f"Open the folder: {home / 'Downloads'}" in text(app, "#export_note")
        app.query_one("#x_csv").press()  # again: a new name, never over the old file
        await until(pilot, lambda: (home / "Downloads" / "shop-2.csv").is_file())
        assert csv.is_file() and str(home / "Downloads" / "shop-2.csv") in text(app, "#export_note")
        assert not (cfg_ready.data_dir / "exports").exists()

    drive(cfg_ready, script, mode="simple")


def test_export_goes_to_the_data_folder_when_there_is_no_downloads(cfg_ready, site, capsys, tmp_path, monkeypatch):
    shop(site, capsys)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)

    async def script(app, pilot):
        await type_in_box(app, pilot, "shop")
        await pilot.press("2")
        await until(pilot, lambda: app.rows is not None)
        app.query_one("#x_json").press()
        out = cfg_ready.data_dir / "exports" / "shop.json"
        await until(pilot, lambda: out.is_file() and "Open the folder" in text(app, "#export_note"))
        assert text(app, "#export_note") == f"Saved 5 rows as JSON: {out}\nOpen the folder: {out.parent}"

    drive(cfg_ready, script)


def test_export_buttons_only_show_with_data(cfg_ready, site, capsys):
    saved(site, ("empty",), run=False)

    async def script(app, pilot):
        await type_in_box(app, pilot, "empty")
        assert not app.query_one("#export_row").display

    drive(cfg_ready, script, mode="simple")

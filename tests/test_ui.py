"""Unit tests for the pure helpers in the Textual UI module.

The interactive screens themselves aren't driven here (that wants Textual's
async pilot harness); this just pins the search-filter logic behind the
`/` favorite picker, which is plain data-in/data-out.
"""

import asyncio
import json

from rich.cells import cell_len
from textual.widgets import TextArea

from vodscout import watched
from vodscout.config import Config
from vodscout.ui import (
    VodscoutApp,
    VodScreen,
    WatchedEditScreen,
    _ellipsize,
    _match_emotes,
)

ITEMS = [("KEKW", 1203), ("PogChamp", 842), ("LULW", 611), ("kekw", 12)]


def test_empty_query_matches_everything_in_order():
    assert _match_emotes(ITEMS, "") == ITEMS
    assert _match_emotes(ITEMS, "   ") == ITEMS


def test_substring_is_case_insensitive():
    # "kek" matches both KEKW and kekw, original (most-used-first) order kept.
    assert _match_emotes(ITEMS, "kek") == [("KEKW", 1203), ("kekw", 12)]
    assert _match_emotes(ITEMS, "KEK") == [("KEKW", 1203), ("kekw", 12)]


def test_partial_matches_interior_substring():
    assert _match_emotes(ITEMS, "champ") == [("PogChamp", 842)]


def test_no_match_returns_empty():
    assert _match_emotes(ITEMS, "zzz") == []


def test_ellipsize_leaves_short_titles_untouched():
    assert _ellipsize("Just chatting", 40) == "Just chatting"
    # A title exactly at the budget still fits — no ellipsis.
    assert _ellipsize("abcde", 5) == "abcde"


def test_ellipsize_cuts_long_titles_with_ellipsis():
    out = _ellipsize("Ranked grind to Radiant — day 3", 12)
    assert out.endswith("…")
    assert cell_len(out) <= 12


def test_ellipsize_stays_within_budget_for_wide_chars():
    # Emoji are two cells wide; truncation must count cells, not characters, or
    # the cell overflows its column and the table scrolls sideways again.
    title = "😀😀😀😀😀😀 big stream"
    for width in range(1, 20):
        assert cell_len(_ellipsize(title, width)) <= width


def test_ellipsize_degenerate_widths():
    assert _ellipsize("anything", 0) == ""
    assert _ellipsize("anything", 1) == "…"


def test_watched_edit_ctrl_o_saves_without_closing_and_refreshes_vod(tmp_path):
    root = tmp_path / "streamer"
    root.mkdir()
    msgs = [
        {"time": 1, "msg": "Orange"},
        {"time": 2, "msg": "Orange"},
        {"time": 25, "msg": "Orange"},
    ]
    (root / "111.txt").write_text("\n".join(map(json.dumps, msgs)))
    (root / "favorites.json").write_text('{"emotes": ["Orange"]}')

    async def run():
        config = Config(chat_dir=tmp_path)
        app = VodscoutApp(config, "streamer", offline=True)
        async with app.run_test(size=(100, 30)) as pilot:
            vod_screen = VodScreen(
                {"id": "111", "title": "Test", "created_at": "", "duration_seconds": 30}
            )
            await app.push_screen(vod_screen)
            await pilot.pause()

            # Select Orange so moments are populated; initially all 2 windows visible.
            await pilot.press("enter")
            assert [w.start_seconds for w in vod_screen._raw_moments] == [0, 20]

            # Open the watched-range editor via `e`.
            await pilot.press("e")
            await pilot.pause()
            assert isinstance(app.screen, WatchedEditScreen)
            area = app.screen.query_one("#editarea", TextArea)
            assert area.has_focus

            def saved_bounds():
                return [
                    (r.start_seconds, r.end_seconds)
                    for r in watched.load("111", tmp_path).ranges
                ]

            # Save-and-stay with ctrl+o persists ranges and keeps the modal open.
            area.text = "0:00:00-0:00:10"
            await pilot.press("ctrl+o")
            await pilot.pause()

            assert isinstance(app.screen, WatchedEditScreen)
            assert area.has_focus
            assert area.text == "0:00:00-0:00:10"
            assert saved_bounds() == [(0, 10)]
            assert [w.start_seconds for w in vod_screen._raw_moments] == [20]

            # Invalid edit on ctrl+o keeps modal open and does not clobber disk state.
            area.text = "not-a-range"
            await pilot.press("ctrl+o")
            await pilot.pause()
            assert isinstance(app.screen, WatchedEditScreen)
            assert saved_bounds() == [(0, 10)]

            # Escape closes without losing the ctrl+o checkpoint.
            await pilot.press("escape")
            await pilot.pause()
            assert app.screen is vod_screen
            assert saved_bounds() == [(0, 10)]

            # ctrl+s still saves and closes.
            await pilot.press("e")
            await pilot.pause()
            assert isinstance(app.screen, WatchedEditScreen)
            app.screen.query_one("#editarea", TextArea).text = "0:00:00-0:00:30"
            await pilot.press("ctrl+s")
            await pilot.pause()
            assert app.screen is vod_screen
            assert saved_bounds() == [(0, 30)]
            assert vod_screen._raw_moments == []

    asyncio.run(run())

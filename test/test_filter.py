"""Pilot test: keyword filter (AND / -exclude), select-all-visible, bulk delete."""
import asyncio
import os as _os
_os.environ.setdefault("YAHOO_TOOL_NO_SESSION", "1")  # these tests do not bid via the resident browser
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import WatchApp, ConfirmScreen, parse_filter, title_matches
from store import Store
from textual.widgets import DataTable, Input

ITEMS = {
    "z1111111111": "Alpha foo bar gadget",
    "z2222222222": "foo only thing",
    "z3333333333": "bar baz combo",
    "z4444444444": "foo bar baz deluxe",
    "z5555555555": "unrelated widget",
}


def seed(store, aid, days, title):
    end = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()
    store.add_item({"auctionId": aid, "url": f"https://auctions.yahoo.co.jp/jp/auction/{aid}",
                    "title": title, "seller": "s", "price": 100, "bids": 0,
                    "biddersNum": 0, "endTime": end, "status": "open",
                    "isAutomaticExtension": True}, description="desc")


async def main():
    # unit checks for the parser/matcher
    pos, neg = parse_filter("foo bar -baz")
    assert pos == ["foo", "bar"] and neg == ["baz"], (pos, neg)
    assert title_matches("Alpha FOO Bar gadget", pos, neg)
    assert not title_matches("foo bar baz deluxe", pos, neg)
    assert not title_matches("foo only", pos, neg)
    pos, neg = parse_filter("")
    assert pos == [] and neg == [] and title_matches("anything", pos, neg)
    print("parser OK")

    store = Store()
    for aid in ITEMS:
        store.remove(aid)
    for i, (aid, title) in enumerate(ITEMS.items()):
        seed(store, aid, i + 1, title)

    app = WatchApp()
    async with app.run_test(size=(110, 34)) as pilot:
        await pilot.pause(1.5)
        table = app.query_one("#items", DataTable)

        def visible():
            return [k.value for k in table.rows]

        total = len(store.all_items())
        assert len(visible()) == total, visible()

        # "/" focuses the filter input; typing goes there (space included)
        await pilot.press("slash")
        await pilot.pause(0.3)
        assert app.focused is not None and app.focused.id == "filter", app.focused
        for ch in "foo bar -baz":
            await pilot.press("space" if ch == " " else ch)
        await pilot.pause(0.5)
        widget = app.query_one("#filter", Input)
        assert widget.value == "foo bar -baz", repr(widget.value)
        # typing spaces must NOT have toggled any selection
        assert len(app._selected) == 0, app._selected
        vis = visible()
        print("filtered view:", vis)
        assert vis == ["z1111111111"], vis  # only 'foo bar' without 'baz'
        assert "絞り込み" in app.sub_title and "1/" in app.sub_title, app.sub_title

        # Enter returns focus to the table
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert app.focused is table

        # A selects all visible; then d deletes them after confirmation
        await pilot.press("A")
        await pilot.pause(0.3)
        assert app._selected == {"z1111111111"}, app._selected
        await pilot.press("d")
        await pilot.pause(0.5)
        assert isinstance(app.screen, ConfirmScreen)
        await pilot.click("#cf-ok")
        await pilot.pause(0.5)
        assert store.get("z1111111111") is None
        for aid in ("z2222222222", "z3333333333", "z4444444444", "z5555555555"):
            assert store.get(aid) is not None, aid
        print("filter -> select all -> bulk delete OK")

        # Esc in the filter clears it; full list returns
        await pilot.press("slash")
        await pilot.pause(0.3)
        await pilot.press("escape")
        await pilot.pause(0.5)
        assert app.query_one("#filter", Input).value == ""
        assert len(visible()) == len(store.all_items()), visible()
        print("esc clears filter OK")

        # negative-only filter
        app._filter_text = "-baz"
        app.refresh_table()
        vis = visible()
        assert "z3333333333" not in vis and "z4444444444" not in vis, vis
        assert "z2222222222" in vis and "z5555555555" in vis, vis
        print("negative-only filter OK")

    for aid in ITEMS:
        store.remove(aid)
    print("FILTER TESTS PASSED")


asyncio.run(main())

"""Login health-check tests.

1. The real (logged-in) profile: check_login -> True.
2. A fresh (logged-out) profile: check_login -> False.
3. TUI pilot: the app checks at startup, caches OK, and shows it in the
   status line.
Run: .venv/bin/python test/test_login_check.py
"""
import asyncio
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.pop("YAHOO_TOOL_NO_SESSION", None)

import bidder  # noqa: E402
import session as session_mod  # noqa: E402
from session import BrowserSession  # noqa: E402

AID = "j1255454436"
failures = []


def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    if not cond:
        failures.append(name)


async def session_checks():
    s = BrowserSession()
    await s.start()
    try:
        check("real session ready", s.ready)
        check("logged-in profile -> True", await s.check_login(AID) is True)
        check("no auction id -> None", await s.check_login("") is None)
    finally:
        await s.close()

    real_profile = bidder.PROFILE_DIR
    with tempfile.TemporaryDirectory() as td:
        bidder.PROFILE_DIR = td
        try:
            s2 = BrowserSession()
            await s2.start()
            try:
                check("fresh session ready", s2.ready)
                check("logged-out profile -> False",
                      await s2.check_login(AID) is False)
            finally:
                await s2.close()
        finally:
            bidder.PROFILE_DIR = real_profile


async def app_check():
    from app import WatchApp
    app = WatchApp()
    async with app.run_test() as pilot:
        for _ in range(60):
            await pilot.pause(0.5)
            if app._login_state is True:
                break
        check("app login_state becomes True", app._login_state is True)
        rendered = app._status_line.render()
        line_text = rendered.plain if hasattr(rendered, "plain") else str(rendered)
        check("status line shows ログイン: OK", "ログイン: OK" in line_text)
        check("near-check not due right after a check",
              app._login_check_due() is False)


def main():
    asyncio.run(session_checks())
    asyncio.run(app_check())
    if failures:
        print("FAILURES:", failures)
        sys.exit(1)
    print("LOGIN CHECK TESTS PASSED")


if __name__ == "__main__":
    main()

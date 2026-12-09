"""Resident headless browser session + fast API bidding.

Keeps one logged-in Chromium context alive for the whole TUI session
so a bid is just two API calls instead of a full UI walk:

  GET  /api/bid/v1/items/{id}/bid/preview?price=N
       -> response header carries a fresh x-csrf-token
  POST /api/bid/v1/items/{id}/bid   (JSON body, x-csrf-token header)

Verified live 2026-12-09: the token chain works, a below-minimum POST
is rejected with 400 S0253, and the whole call takes ~1-2 seconds.
If the API path fails in a way that suggests it is unavailable
(403/network), the caller falls back to the UI flow, which can run on
this same resident context (the profile dir cannot be opened twice).
"""
import asyncio
import os

from playwright.async_api import async_playwright

import bidder
import yahoo
from blocklist import install_blocking
from relay import ensure_relay

BASE = "https://auctions.yahoo.co.jp"


class BrowserSession:
    def __init__(self):
        self._pw = None
        self._ctx = None
        self._lock = asyncio.Lock()
        self.ready = False
        self.failed = False

    async def start(self):
        try:
            if not await asyncio.to_thread(ensure_relay):
                self.failed = True
                return
            self._pw = await async_playwright().start()
            self._ctx = await self._pw.chromium.launch_persistent_context(
                bidder.PROFILE_DIR,
                proxy={"server": "http://127.0.0.1:18080"},
                ignore_https_errors=True,
                headless=True,
                locale="ja-JP",
                timezone_id="Asia/Tokyo",
                user_agent=bidder.UA,
            )
            await install_blocking(self._ctx)
            self._ctx._yauc_blocking_installed = True
            self.ready = True
        except Exception:
            self.failed = True

    async def close(self):
        self.ready = False
        try:
            if self._ctx is not None:
                await self._ctx.close()
        except Exception:
            pass
        try:
            if self._pw is not None:
                await self._pw.stop()
        except Exception:
            pass
        self._ctx = None
        self._pw = None

    # ------------------------------------------------------------ API bid

    async def _preview(self, auction_id, amount):
        resp = await self._ctx.request.get(
            f"{BASE}/api/bid/v1/items/{auction_id}/bid/preview",
            params={"price": amount, "quantity": 1, "isPartial": "false",
                    "isBuyNow": "false", "enableOutBidNotice": "true"})
        token = resp.headers.get("x-csrf-token")
        try:
            body = await resp.json()
        except Exception:
            body = None
        return resp.status, token, body

    async def place_bid_fast(self, auction_id: str, amount: int) -> dict:
        """Bid via the JSON API. Same result shape as bidder.place_bid.

        A result with fallback=True means the API path looks unusable
        and the caller should retry with the UI flow instead.
        """
        if not self.ready:
            return {"ok": False, "error": "session_not_ready", "fallback": True}
        async with self._lock:
            try:
                before = await asyncio.to_thread(yahoo.fetch_item, auction_id)
            except Exception:
                before = None
            if before and before.get("status") not in (None, "open"):
                return {"ok": False, "error": "auction_not_open", "item": before}
            try:
                status, token, _ = await self._preview(auction_id, amount)
            except Exception:
                return {"ok": False, "error": "api_unreachable", "fallback": True}
            if status in (401, 403):
                return {"ok": False, "error": "api_forbidden", "fallback": True}
            if status != 200 or not token:
                return {"ok": False, "error": f"api_preview_{status}",
                        "fallback": True}
            try:
                resp = await self._ctx.request.post(
                    f"{BASE}/api/bid/v1/items/{auction_id}/bid",
                    data={"price": amount, "quantity": 1,
                          "isRegisterSNL": True, "isAcceptAuth": False,
                          "isBuyNow": False, "isPartial": False,
                          "withOutBidNotice": False},
                    headers={"content-type": "application/json",
                             "accept": "application/json, text/plain, */*",
                             "referer": f"{BASE}/jp/auction/{auction_id}",
                             "origin": BASE,
                             "x-csrf-token": token})
            except Exception:
                return {"ok": False, "error": "api_unreachable", "fallback": True}
            if 200 <= resp.status < 300:
                # Success is 201 Created (verified live 2026-12-09).
                # Verify the outcome: fresh item data + highest-bidder flag.
                try:
                    after = await asyncio.to_thread(yahoo.fetch_item, auction_id)
                except Exception:
                    after = None
                highest = None
                try:
                    _, _, pv = await self._preview(auction_id, amount)
                    if pv:
                        highest = bool((pv.get("user") or {}).get("isHighestBidder"))
                except Exception:
                    pass
                if highest is None:
                    highest = bool(after and before
                                   and (after.get("bids") or 0) > (before.get("bids") or 0))
                return {"ok": True, "highest": highest,
                        "itemBefore": before, "itemAfter": after,
                        "via": "api"}
            # Error response: {"error": {"status", "code", "message"}}
            try:
                body = await resp.json()
            except Exception:
                body = None
            err = (body or {}).get("error") or {}
            code = err.get("code") or ""
            if resp.status == 400 and code == "S0253":
                # Amount not above the current bidding level.
                return {"ok": False, "error": "below_minimum_increment",
                        "amount": amount, "item": before, "via": "api"}
            if resp.status in (401, 403):
                return {"ok": False, "error": "api_forbidden", "fallback": True}
            return {"ok": False,
                    "error": f"api_bid_{resp.status}_{code}".rstrip("_"),
                    "message": err.get("message"), "via": "api"}

    async def check_login(self, auction_id: str):
        """Probe the login state via the preview API for some auction.

        Returns True when logged in (200 with a user object), False when
        logged out (401/403 - Yahoo answers G0001 'please log in again'),
        and None when the state cannot be determined.
        """
        if not self.ready or self._ctx is None or not auction_id:
            return None
        url = (f"https://auctions.yahoo.co.jp/api/bid/v1/items/{auction_id}"
               "/bid/preview?price=1&quantity=1&isPartial=false"
               "&isBuyNow=false&enableOutBidNotice=true")
        try:
            resp = await self._ctx.request.get(
                url, headers={"accept": "application/json"})
        except Exception:
            return None
        if resp.status in (401, 403):
            return False
        if resp.status != 200:
            return None
        try:
            data = await resp.json()
        except Exception:
            return None
        if isinstance(data, dict) and data.get("user"):
            return True
        return None

    async def bid_state(self, auction_id: str):
        """Snapshot for strategic bidding: {"highest": bool,
        "nextBid": int|None} from the preview API, or None when the
        state cannot be determined."""
        if not self.ready:
            return None
        try:
            status, _token, body = await self._preview(auction_id, 1)
        except Exception:
            return None
        if status != 200 or not isinstance(body, dict):
            return None
        user = body.get("user") or {}
        if "isHighestBidder" not in user:
            return None
        return {"highest": bool(user.get("isHighestBidder")),
                "nextBid": body.get("nextBidPrice")}

    async def place_bid_ui(self, auction_id: str, amount: int) -> dict:
        """UI fallback flow on the resident context."""
        if not self.ready:
            return {"ok": False, "error": "session_not_ready"}
        async with self._lock:
            return await bidder.place_bid_on_context(
                self._ctx, auction_id, amount)

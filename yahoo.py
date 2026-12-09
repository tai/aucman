"""Yahoo Auctions item data access (read-only, no browser needed).

Item pages embed their data as JSON in a __NEXT_DATA__ script tag; a plain
HTTP fetch through the local relay is enough for price / bids / end time /
description. Parsing mirrors the Tampermonkey probe and the Playwright PoC.
"""
import json
import os
import re
import ssl
import subprocess
import urllib.request
from html import unescape

ITEM_URL = "https://auctions.yahoo.co.jp/jp/auction/{id}"
PROXY = "http://127.0.0.1:18080"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) "
      "Gecko/20100101 Firefox/133.0")

_ctx = ssl.create_default_context()
_ctx.check_hostname = False
_ctx.verify_mode = ssl.CERT_NONE  # VM egress proxy TLS-intercepts; OS store OK


def _opener():
    if os.environ.get("YAHOO_TOOL_NO_PROXY"):
        return urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=_ctx))
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": PROXY, "https": PROXY}),
        urllib.request.HTTPSHandler(context=_ctx))


def auction_id_from_url(url_or_id: str) -> str | None:
    s = (url_or_id or "").strip()
    m = re.search(r"auction/([a-zA-Z0-9]+)", s)
    if m:
        return m.group(1)
    if re.fullmatch(r"[a-zA-Z]\d{6,}", s):
        return s
    return None


def _find_item(node, depth=0):
    if not isinstance(node, dict) or depth > 14:
        return None
    if (isinstance(node.get("auctionId"), str)
            and isinstance(node.get("price"), (int, float))
            and node.get("endTime")):
        return node
    for v in node.values():
        if isinstance(v, (dict, list)):
            hit = _find_item(v, depth + 1)
            if hit:
                return hit
    return None


def html_to_text(html: str) -> str:
    s = re.sub(r"(?i)<br\s*/?>", "\n", html or "")
    s = re.sub(r"(?i)</(div|p|li|tr|h\d)>", "\n", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = unescape(s)
    s = re.sub(r"[ \t\u3000]+", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def parse_item_html(html: str) -> dict | None:
    m = re.search(
        r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
        html, re.S)
    if not m:
        return None
    data = json.loads(m.group(1))
    item = _find_item(data)
    if not item:
        return None
    seller = item.get("seller") or {}
    out = {
        "auctionId": item.get("auctionId"),
        "title": item.get("title"),
        "price": item.get("price"),
        "initPrice": item.get("initPrice"),
        "bids": item.get("bids"),
        "biddersNum": item.get("biddersNum"),
        "watchListNum": item.get("watchListNum"),
        "startTime": item.get("startTime"),
        "endTime": item.get("endTime"),
        "status": item.get("status"),
        "isAutomaticExtension": item.get("isAutomaticExtension"),
        "isEarlyClosing": item.get("isEarlyClosing"),
        "seller": seller.get("displayName") if isinstance(seller, dict) else None,
        "description": html_to_text(item.get("descriptionHtml") or ""),
    }
    return out


def _fetch_html_curl(url: str, timeout: int) -> str:
    """Fallback transport via curl. On this VM the egress proxy cuts
    Python-urllib transfers of the ~120KB item page mid-body
    (IncompleteRead at ~2s), while curl completes in ~1.5s; the relay's
    blocklist still applies because curl goes through it too."""
    cmd = ["curl", "-s", "--fail", "--max-time", str(timeout),
           "-A", UA, "-H", "Accept-Language: ja"]
    if not os.environ.get("YAHOO_TOOL_NO_PROXY"):
        cmd += ["-x", PROXY]
    cmd.append(url)
    out = subprocess.run(cmd, capture_output=True, timeout=timeout + 10)
    if out.returncode != 0:
        raise RuntimeError(
            f"curl fetch failed rc={out.returncode}: "
            f"{out.stderr.decode('utf-8', 'replace')[:200]}")
    return out.stdout.decode("utf-8", errors="replace")


def _fetch_html(url: str, timeout: int) -> str:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA,
                                                   "Accept-Language": "ja"})
        with _opener().open(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception:
        return _fetch_html_curl(url, timeout)


def fetch_item(auction_id: str, timeout=30) -> dict:
    url = ITEM_URL.format(id=auction_id)
    html = _fetch_html(url, timeout)
    item = parse_item_html(html)
    if item is None:
        raise ValueError(f"item data not found in page: {url}")
    item["url"] = url
    return item

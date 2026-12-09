"""Shared ad/tracking blocklist.

Loaded from blocklist.txt (suffix match). Used by:
- Playwright contexts (install_blocking): requests are aborted in-browser.
- tcprelay.py: CONNECT tunnels to blocked hosts are refused with 403.
"""
import os
from urllib.parse import urlparse

_LIST_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "blocklist.txt")


def load_domains():
    domains = []
    try:
        with open(_LIST_FILE, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    domains.append(line.lower())
    except FileNotFoundError:
        pass
    return domains


DOMAINS = load_domains()


def is_blocked_host(host):
    if not host:
        return False
    host = host.lower().split(":")[0].rstrip(".")
    return any(host == d or host.endswith("." + d) for d in DOMAINS)


def is_blocked_url(url):
    try:
        return is_blocked_host(urlparse(url).hostname or "")
    except Exception:
        return False


async def install_blocking(context, log=None):
    """Abort requests to blocklisted hosts for all pages in a Playwright
    context. Returns a counter dict {'blocked': int, 'hosts': set}."""
    stats = {"blocked": 0, "hosts": set()}

    async def handler(route):
        host = urlparse(route.request.url).hostname or ""
        if is_blocked_host(host):
            stats["blocked"] += 1
            stats["hosts"].add(host)
            if log:
                log(f"blocked: {host}")
            await route.abort()
        else:
            await route.continue_()

    await context.route("**/*", handler)
    return stats

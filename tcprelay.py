"""Local TCP relay to the VM egress proxy (hatch-egress-proxy:3128).

Chromium cannot tunnel through the proxy's IPv6-only hostname, so this
relay listens on 127.0.0.1:18080 and forwards raw TCP. Before forwarding,
it reads the proxy request head: CONNECT tunnels (and absolute-URI
requests) to hosts on blocklist.txt are refused with 403 so ad/tracking
domains never leave the machine. Everything else is passed through
byte-for-byte.
"""
import asyncio
import re
import sys

sys.path.insert(0, "/home/hatch/workspace/yahoo-auction-tool")
from blocklist import is_blocked_host  # noqa: E402

UP_HOST, UP_PORT = "hatch-egress-proxy", 3128


async def pipe(r, w):
    try:
        while True:
            data = await r.read(65536)
            if not data:
                break
            w.write(data)
            await w.drain()
    except Exception:
        pass
    try:
        w.close()
    except Exception:
        pass


def request_host(head: bytes):
    """Extract the target host from a proxy request head."""
    try:
        first = head.split(b"\r\n", 1)[0].decode("latin-1")
    except Exception:
        return None
    parts = first.split(" ")
    if len(parts) < 2:
        return None
    target = parts[1]
    if parts[0].upper() == "CONNECT":
        return target.split(":")[0]
    m = re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://([^/:?#]+)", target)
    if m:
        return m.group(1)
    # origin-form: fall back to the Host header
    m = re.search(rb"\r\nHost:\s*([^:\r\n]+)", head, re.IGNORECASE)
    return m.group(1).decode("latin-1") if m else None


async def handle(cr, cw):
    try:
        head = await asyncio.wait_for(cr.readuntil(b"\r\n\r\n"), timeout=30)
    except Exception:
        cw.close()
        return
    host = request_host(head)
    if host and is_blocked_host(host):
        print(f"relay BLOCKED: {host}", flush=True)
        try:
            cw.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            await cw.drain()
        except Exception:
            pass
        cw.close()
        return
    try:
        ur, uw = await asyncio.open_connection(UP_HOST, UP_PORT)
    except Exception as e:
        print("upstream connect failed", e, flush=True)
        cw.close()
        return
    uw.write(head)
    await uw.drain()
    await asyncio.gather(pipe(cr, uw), pipe(ur, cw))


async def main():
    srv = await asyncio.start_server(handle, "127.0.0.1", 18080)
    print("relay listening 127.0.0.1:18080 (blocklist active)", flush=True)
    async with srv:
        await srv.serve_forever()


asyncio.run(main())

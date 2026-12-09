"""SQLite storage for watched auctions, bid rules, and observed state."""
import os
import sqlite3
import threading
from datetime import datetime, timezone

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "watch.db")

# Bid timing is always "seconds before the scheduled end time".
DEFAULT_SNIPE_SECONDS = 360
# If nobody has bid yet at the primary time, defer to this later time
# (seconds before the end) to keep the item under the radar.
DEFAULT_SECOND_SNIPE_SECONDS = 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    auction_id   TEXT PRIMARY KEY,
    url          TEXT NOT NULL,
    title        TEXT,
    seller       TEXT,
    description  TEXT,
    -- latest observed state
    price        INTEGER,
    bids         INTEGER,
    bidders_num  INTEGER,
    end_time     TEXT,
    item_status  TEXT,
    auto_ext     INTEGER,
    last_checked TEXT,
    -- bid rule
    cap_amount   INTEGER,
    snipe_seconds INTEGER NOT NULL DEFAULT 360,
    second_snipe_seconds INTEGER NOT NULL DEFAULT 60,
    deferred     INTEGER NOT NULL DEFAULT 0,
    rule_enabled INTEGER NOT NULL DEFAULT 0,
    -- our bidding state: idle | bid_placed | won | lost | skipped_over_cap | failed
    our_state    TEXT NOT NULL DEFAULT 'idle',
    our_max      INTEGER,
    note         TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
"""


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path=DB_PATH):
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.execute(SCHEMA)
            # Migrate older databases that lack newer columns.
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(items)")}
            if "second_snipe_seconds" not in cols:
                self.conn.execute(
                    "ALTER TABLE items ADD COLUMN second_snipe_seconds "
                    f"INTEGER NOT NULL DEFAULT {DEFAULT_SECOND_SNIPE_SECONDS}")
            if "deferred" not in cols:
                self.conn.execute(
                    "ALTER TABLE items ADD COLUMN deferred "
                    "INTEGER NOT NULL DEFAULT 0")
            if "strategic" not in cols:
                self.conn.execute(
                    "ALTER TABLE items ADD COLUMN strategic "
                    "INTEGER NOT NULL DEFAULT 0")
            if "strategic_active" not in cols:
                self.conn.execute(
                    "ALTER TABLE items ADD COLUMN strategic_active "
                    "INTEGER NOT NULL DEFAULT 0")
            self.conn.commit()

    def add_item(self, item: dict, description: str = ""):
        t = now_iso()
        with self._lock:
            self.conn.execute(
                """INSERT OR IGNORE INTO items
                   (auction_id, url, title, seller, description, price, bids,
                    bidders_num, end_time, item_status, auto_ext,
                    snipe_seconds, second_snipe_seconds,
                    last_checked, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (item["auctionId"], item["url"], item.get("title"),
                 item.get("seller"), description, item.get("price"),
                 item.get("bids"), item.get("biddersNum"), item.get("endTime"),
                 item.get("status"),
                 1 if item.get("isAutomaticExtension") else 0,
                 DEFAULT_SNIPE_SECONDS, DEFAULT_SECOND_SNIPE_SECONDS,
                 t, t, t))
            self.conn.commit()

    def update_observed(self, auction_id: str, item: dict):
        with self._lock:
            self.conn.execute(
                """UPDATE items SET title=?, seller=?, price=?, bids=?,
                   bidders_num=?, end_time=?, item_status=?, auto_ext=?,
                   last_checked=?, updated_at=? WHERE auction_id=?""",
                (item.get("title"), item.get("seller"), item.get("price"),
                 item.get("bids"), item.get("biddersNum"), item.get("endTime"),
                 item.get("status"),
                 1 if item.get("isAutomaticExtension") else 0,
                 now_iso(), now_iso(), auction_id))
            self.conn.commit()

    def set_description(self, auction_id: str, description: str):
        with self._lock:
            self.conn.execute(
                "UPDATE items SET description=?, updated_at=? WHERE auction_id=?",
                (description, now_iso(), auction_id))
            self.conn.commit()

    def set_rule(self, auction_id: str, cap_amount, snipe_seconds: int,
                 rule_enabled: bool,
                 second_snipe_seconds: int = DEFAULT_SECOND_SNIPE_SECONDS,
                 strategic=None):
        # Saving a rule re-arms the primary timing, so any pending
        # deferral to the second bid time is cleared. `strategic=None`
        # keeps the item's current strategic-bidding flag.
        with self._lock:
            self.conn.execute(
                """UPDATE items SET cap_amount=?, snipe_seconds=?,
                   second_snipe_seconds=?, deferred=0,
                   rule_enabled=?, strategic=COALESCE(?, strategic),
                   updated_at=? WHERE auction_id=?""",
                (cap_amount, snipe_seconds, second_snipe_seconds,
                 1 if rule_enabled else 0,
                 None if strategic is None else (1 if strategic else 0),
                 now_iso(), auction_id))
            self.conn.commit()

    def set_strategic_active(self, auction_id: str, active: bool):
        with self._lock:
            self.conn.execute(
                "UPDATE items SET strategic_active=?, updated_at=? "
                "WHERE auction_id=?",
                (1 if active else 0, now_iso(), auction_id))
            self.conn.commit()

    def set_deferred(self, auction_id: str, deferred: bool):
        with self._lock:
            self.conn.execute(
                "UPDATE items SET deferred=?, updated_at=? WHERE auction_id=?",
                (1 if deferred else 0, now_iso(), auction_id))
            self.conn.commit()

    def set_our_state(self, auction_id: str, state: str, our_max=None,
                      note=None):
        with self._lock:
            self.conn.execute(
                """UPDATE items SET our_state=?, our_max=COALESCE(?, our_max),
                   note=COALESCE(?, note), updated_at=? WHERE auction_id=?""",
                (state, our_max, note, now_iso(), auction_id))
            self.conn.commit()

    def remove(self, auction_id: str):
        with self._lock:
            self.conn.execute("DELETE FROM items WHERE auction_id=?",
                              (auction_id,))
            self.conn.commit()

    def get(self, auction_id: str):
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM items WHERE auction_id=?",
                (auction_id,)).fetchone()
        return dict(row) if row else None

    def all_items(self):
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM items ORDER BY COALESCE(end_time, '9999') ASC"
            ).fetchall()
        return [dict(r) for r in rows]

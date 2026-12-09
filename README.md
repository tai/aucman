# aucman — Yahoo Auctions watcher & auto-bidder

A Linux TUI (terminal UI) app that watches Yahoo Auctions items and places a single bid at your full cap amount, at fixed times just before the auction ends.

Incremental bidding tends to drive the price up through Yahoo's automatic extension, so this tool stays quiet until the last moments and bids the cap exactly once.

## Features

- Register items by URL and watch them in a list: current price, scheduled end, time remaining, bid count (sorted by end time; follows automatic extensions)
- Filter by title keywords (AND of multiple words, `-word` to exclude)
- Multi-select items for bulk delete and bulk bid-rule editing
- Per-item detail screen: full description text, bid-rule form, and an immediate-bid button
- Two bid timings per item (primary and second), each defined as seconds before the scheduled end
- Bids complete in about 3 seconds (resident browser + API path; an automated UI flow is the fallback)
- Login health monitoring: warns in the status line and with a notification as soon as the Yahoo session expires
- Ad/tracking domains are always blocked

## Setup

On the preconfigured environment (this VM) everything is already installed. For a fresh environment:

```bash
python3 -m venv .venv
.venv/bin/pip install playwright textual
.venv/bin/playwright install chromium
```

A one-time Yahoo login is required. The session is stored in `profile/` and reused afterwards:

```bash
.venv/bin/python bid1.py
```

Follow the prompts: identifier (phone number etc.) → SMS code → email code if requested. You never need to type a password or a code into a chat.

## Running

```bash
cd ~/workspace/yahoo-auction-tool
.venv/bin/python app.py
```

**Watching and auto-bidding only work while the app is running.** Keep it open across the end time of any auction you care about. State is stored in SQLite (`watch.db`), so registered items and bid history survive restarts.

## Usage

### List screen

| Key | Action |
|---|---|
| `a` | Add an item (paste a URL or an auction ID) |
| `Enter` | Open the detail screen for the cursor row |
| `/` | Jump to the filter input |
| `Space` | Toggle selection (for bulk operations) |
| `A` | Select all visible items |
| `x` | Clear the selection |
| `b` | Bulk-edit bid rules for the selected items (or the cursor row) |
| `i` | Bid manually on the cursor row (enter any amount) |
| `d` | Delete the selected items (or the cursor row), with confirmation |
| `r` | Refresh all items now |
| `q` | Quit |

Filtering matches item titles. `foo bar -baz` shows only items whose title contains both `foo` and `bar` but not `baz`. Press `Esc` in the filter input to clear it.

### Detail screen

- Full description, current price, bid count, scheduled end, seller, automatic-extension flag
- Bid-rule form:
  - **Cap amount (yen)** — the tool never bids above this amount
  - **Primary bid time** — seconds before the scheduled end (default 360)
  - **Second bid time** — seconds before the scheduled end (default 60)
  - **Enable switch** — auto-bidding only applies while this is on
  - **Strategic bidding switch** — see "Strategic bidding" below
- "Bid now" button — opens the manual-bid dialog (prefilled with the rule cap, editable)

### Manual bidding

You can also use the app as a watch list only — register items without any rule, and bid by hand when you decide:

- Press `i` on the list screen (or "Bid now" on the detail screen), enter any amount, and confirm. The amount becomes your maximum bid, exactly like a bid placed on the Yahoo site.
- A manual bid does not use or change the item's saved rule, and it works on items with no rule at all.
- If a manual bid fails (for example, below the minimum increment), your existing position is kept: if you were already the highest bidder, that bid stays in force and the failure is only recorded in the item's note.

### How auto-bidding works

1. **At the primary bid time** (e.g. 360 seconds before the end) the tool re-checks the item:
   - If someone has already bid → it bids your cap right away
   - If there are still no bids → it waits, to keep the item under the radar
   - If the current price is already above your cap → it skips the item (recorded in the list)
2. **At the second bid time** (e.g. 60 seconds before the end) it always acts:
   - A waiting item is bid on here; a failed primary bid is retried here
   - If you are already the highest bidder at your cap, it does nothing (Yahoo rejects a duplicate bid at the same amount)
3. After bidding, the tool keeps watching until the end, following automatic extensions. When the auction closes, the list shows whether you won or lost.

Polling runs every 30 minutes before bidding, then at 10% of the remaining time (minimum 10 seconds) once a bid time approaches or a bid is placed.

### Strategic bidding

With the **strategic bidding** switch on (detail screen, or the bulk dialog), the bid time starts a probe instead of firing the cap at once:

1. The tool places a few minimum bids and watches how the opponent answers.
2. If every answer is instant, the opponent is Yahoo's auto-bid holding a fixed cap — dragging the fight out would change nothing, so the tool fires your full cap immediately.
3. If the answers lag or vary, someone is reacting live — the tool keeps stepping by the minimum amount, making the opponent spend their attention on every round, until they stop answering, your cap is reached, or the auction closes.

The parameters (probe count, intervals, safety limits of 2 hours / 300 rounds) are fixed — the switch is the only setting. Strategic bidding only applies to items **with automatic extension**; without it, the hard deadline makes stepping risky, so the tool uses the ordinary one-shot bid. If the app is closed mid-fight, the run resumes on the next launch.

### Status line (bottom of the screen)

- `Relay: running` — the local relay used for network access
- `Browser: running (fast bids)` — the resident browser for fast bidding is ready
- `Login: OK` — the Yahoo session is valid. If it shows the session has expired, bidding is impossible until you log in again with `bid1.py`. The login state is checked at startup and every 10 minutes (every 60 seconds when a bid is near).

## Important notes

- **Bids cannot be cancelled.** Set the cap to an amount you are genuinely willing to pay. Shipping is charged on top if you win.
- Payment and seller communication after a win are not handled by this tool; use the normal Yahoo Auctions flow.
- Auto-bidding cannot work while the login session is expired (re-login needs an SMS/email code). Before an important auction ends, check that the status line shows `Login: OK`.
- If the seller ends the auction early, a waiting (deferred) bid may never fire.
- Results are shown inside this app only; there are no phone notifications.

## Troubleshooting

- Items not refreshing → press `r`. If that does not help, restart the app (the relay is restarted automatically at startup).
- Status line says the login has expired → quit the app and run `.venv/bin/python bid1.py` to log in again.
- A bid failed → the item's state and note record the reason (below the minimum increment, over cap, network error, ...). A failed primary bid is automatically retried at the second bid time.

## Files (user-relevant subset)

- `app.py` — the application itself
- `watch.db` — registered items, bid rules, and bid state (auto-generated)
- `profile/` — the stored Yahoo login session. **Deleting this requires logging in again**
- `blocklist.txt` — ad/tracking domains to block, one per line (edits take effect immediately)
- `yahoo-auction-probe.user.js` — a read-only Tampermonkey probe from the early prototyping stage (shows price and bid history; never bids)

For developer documentation, see [AGENTS.md](AGENTS.md).

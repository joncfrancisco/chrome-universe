# PrUn Local

Personal tools for the game Prosperous Universe (PrUn, browser client "APEX").
Goal: combine public FIO market data with the user's own base data, kept local.

## Status (2026-12-25)

- v0.1 built: `extension/` + `prun.py`. See README.md for install and usage.
- `recipes` runs against live FIO (2026-12-25); all field names matched, no code changes needed.
- Extension message names and shapes match Refined PrUn's source (commit 0360727).
- Extension captured a real base in Chrome (2026-12-25); `burn` and `value` read it with no field mismatches. The user confirmed `burn` matches the game's screens for one small Pioneer base.
- `recipes` profit now includes worker supplies and repairs (2026-12-25). Checked by hand for SME; Pioneer use matches the game.
- v0.2 (2026-12-25): auto-save and `burn` stock estimate. Auto-save works in the live game; the production estimate matched the real stock exactly after 6.8 hours (ALO, C, O). Worker goods did not move in storage over that time (estimate was 2 lower), so they seem to be taken in batches; timing unknown.
- v0.3 (2026-12-25): linked trading tiles, off by default. Works in the live game (2026-12-26): all 10 manual tests passed, including `CXL` clicks and a half-typed order surviving. A first live run failed; the likely cause is a tab left open during an extension update, not confirmed.
- v0.3.1 (2026-12-26): a tab left open during an extension update keeps a disconnected old script that misses setting changes. It now refuses to switch tiles and asks for a reload, and the popup says when no open tab is connected (`ping` to `content.js`). Tested in a throwaway Chrome, not yet in the live game.
- v0.4 (2026-12-26): optional sync between computers through the user's own private S3 bucket. Signing matches botocore; upload, retry and fallback tested in a throwaway Chrome against a stand-in for S3. Upload works with a real key from the Mac and the PC, and `prun.py` on the PC reads the bucket (2026-12-26). Not checked yet: one computer picking up newer data from the other, and `prun.py` reading on the Mac. The user chose AWS over iCloud. Don't write the bucket name or account ID in this public repo.
- v0.5 (2026-12-26): ticker box in the game's footer, part of linked tiles and behind the same setting. Works in the live game (user confirmed 2026-12-26), so the footer class `Frame__foot` is right. Edge cases (half-typed order, two exchanges, bad ticker) were tested on a mock page only.
- v0.5.1 (2026-12-26): fixed a false "earlier visit" warning after building. Tested in Node and a throwaway Chrome, not yet in the live game.
- v0.6 (2026-12-26): saves contracts, and `prun.py contracts` lists and prices them. Message names and shapes come from Refined PrUn's source. Tested in a throwaway Chrome with made-up contracts, not yet in the live game. The game sends contracts at start.
- v0.7 (2026-12-26): burn table and data-screen tile list in the popup, cash balance, and `prun.py trip`. `burn.js` matches `prun.py` on real snapshots, and `trip` on the morning's snapshot picked the same buildings as a plan worked out by hand. Works in the live game (2026-12-26): one `BS <planet>` tile loads production and workforce; cash, contracts, sites and stock load by themselves within seconds of connecting. Not seen in the game yet: cash updating when money moves.
- v0.8 (2026-12-26): ships, flights and open exchange orders; `prun.py ships` and `orders`; `burn`, `trip` and the popup count cargo on the way. Message shapes come from Refined PrUn's source. In the live game (2026-12-26) ships and flights load by themselves and orders load with `CXOS`; parked ships read correctly. Flights under way, cargo on ships and filled-in orders were tested with made-up messages only.
- v0.9 (2026-12-26): `sell`, `profit`, `price`, days left on the extension icon, daily history, and `prun_mcp.py`. `summary` gives the same result in JS and Python on real and made-up snapshots. `sell` and `profit` ran on live data; multi-day profit was checked by hand with made-up days. In Chrome (2026-12-26) the first day's history was saved, matched `prun.py`, and stayed out of the bucket copy. The icon number was tested on a mock page only, since nothing was running low. The MCP server was tested with a script speaking both protocol styles, not from Claude: the user chose not to connect it for now.
- v0.9.1 (2026-12-27): a game tab left open during an extension update no longer logs "Extension context invalidated" when it tries to save. That tab still saves nothing until APEX is reloaded. Tested in a throwaway Chrome, not yet in the live game.
- v0.9.2 (2026-12-28): saves each contract's `preamble` and `contracts` prints it. Tested in a throwaway Chrome with made-up contracts, not yet in the live game. Faction contracts may arrive with none: the game's text list has an `AgentPreamble` section, so it may write theirs itself. A saved `null` means the game sent none.
- `prun.py haul` (2026-12-26): sell further away and bring goods back, against selling at the closest exchange. Runs on live prices; `return_goods` checked by hand. Since 2026-12-27 it leaves unspent foreign cash out of the profit, because only PRO players can use FX (official handbook); the user's licence is unknown. Since 2026-12-27 it also counts flight time and the cost of waiting for the money. `flight` was fitted to seven `SFC` previews from the user's base to two stations (2026-12-27); a landing at a planet and a real flight have not been compared yet. No extension change, so it did not change the extension's version.
- `prun.py plans` (2026-12-26): syncs private notes in `plans/` with the bucket. Works with the real key from the Mac; and from the PC (2026-12-27); conflicts tested against a stand-in.
- Browser: Chrome on both Mac and PC.
- Published at https://github.com/joncfrancisco/chrome-universe (public). Never commit snapshots or anything else about the user's bases.

## Layout

- `extension/page-hook.js`: page context. Listens to the game's WebSocket and polling traffic, forwards wanted messages.
- `extension/core.js`: pure reducer, messages -> snapshot. No browser APIs, testable in Node.
- `extension/burn.js`: the same calculation as `base_burn`, `project`, `fleet` and `incoming` in `prun.py`, for the popup. Change both together.
- `summary` in `core.js` and in `prun.py`: one day of the profit history. Change both together.
- `extension/content.js`: saves the snapshot to `chrome.storage.local`.
- `extension/background.js`: auto-saves the snapshot as `prun-snapshot-auto.json` in Chrome's download folder, at most every 5 minutes. Stops if a save dialog is cancelled. Hides Chrome's download pop-up only during its own save (`downloads.ui`) and removes its entry from the download list. Also keeps `history` (one `summary` per day) and sets the icon number. Checked in a visible test Chrome (2026-12-26): no pop-up for auto-saves, normal pop-up for other downloads.
- `extension/cloud.js`: signed S3 upload after each auto-save, off until a key is entered in the popup. Retries every 5 minutes if the bucket can't be reached; a retry never replaces newer data. Uses the bucket's CORS rule, so no extra Chrome permission.
- `extension/link-tiles.js`: linked trading tiles. Switches tiles through the gear and command input, not by dispatching messages: the socket hook only listens, and dispatching would mean wrapping the game's connection and feeding it fake messages.
- `extension/popup.*`: burn per base, tiles to load with their status (`buffers` in `core.js`), download, clear.
- `prun_mcp.py`: MCP server over stdio for Claude, standard library only. Each tool runs one `prun.py` report and returns its text. Supports the 2026-07-28 protocol (version in each request) and the older `initialize` handshake. Keep `cloud`, `plans` and `--snapshot` out of it.
- `prun.py`: standard library only. Commands `recipes`, `burn`, `value`, `contracts`, `trip`, `sell`, `haul`, `profit`, `price`, `ships`, `orders`, `cloud`, `plans`. Caches FIO in `.cache/`. Reads the bucket if `cloud.json` exists (git ignores it) and picks the snapshot with the newest `updatedAt`.

Flow: game messages -> extension -> `prun-snapshot*.json` in `~/Downloads` or `snapshots/` -> `prun.py` + FIO prices.

## Rules

- The extension only listens. Never send, alter or block game traffic, open screens or click anything. One exception, asked for by the user: `link-tiles.js`, which must stay behind its setting (off by default), act only on a real user click or Enter in its ticker box, never touch floating windows, and never fill in or submit an order. Refined PrUn's docs report a hard rule from the game's developers: no automated server requests without a player click. The official terms were not found.
- Base data stays on the user's machines and in their own private S3 bucket (approved 2026-12-26, only through `cloud.js`, and planning notes through `prun.py plans`). Do not upload it, to FIO or anywhere else, without asking.
- The profit history stays on the user's computers: in the local auto-save file and `snapshots/prun-history.json`, never in the bucket. The user chose this 2026-12-26.
- The MCP server is read-only and was asked for by the user 2026-12-26. Its reports go to Claude when the user asks about them; that is the one other place base data may go.
- Capture only site, storage, warehouse, workforce, production, contract, cash balance, ship, flight and own exchange order messages. No chat or other account data. Cash was approved by the user 2026-12-26: only the balance per currency, never the bookings behind it. Ships, flights and own open orders were approved 2026-12-26: no trades or trading partners (`putOrder` in `core.js`). Contracts were approved by the user 2026-12-26: keep only open and active ones, with the partner's name and code but no ids, message text or drafts (`slimContract` in `core.js`). The contract's preamble was added at the user's request 2026-12-28.
- Prefer deterministic scripts over model calls.

## Facts

FIO (community-run, crowdsourced, can lag): `https://rest.fnar.net`, docs at https://doc.fnar.net/
- `/exchange/all`: MaterialTicker, ExchangeCode, Ask, Bid, Supply, Demand, PriceAverage, MMBuy, MMSell. Ask/Bid can be null.
- `/recipes/allrecipes`: BuildingTicker, RecipeName, Inputs/Outputs [{Ticker, Amount}], TimeMs. Some entries have empty Inputs and Outputs.
- `/building/allbuildings`: AreaCost, BuildingCosts, Pioneers, Settlers, Technicians, Engineers, Scientists (checked live). BuildingCosts leaves out planet-specific materials such as MCG.
- `/global/workforceneeds`: WorkforceType, Needs [{MaterialTicker, Amount}], per 100 workers per day.

- `/currency/all`: one row per currency pair and direction. `Volume / Traded` is the average price; both directions sit slightly above 1/the other, so `currency_rates` takes the middle.
- `/exchange/AL.AI1`: order book. `ItemCount` null = market maker, unlimited. `/systemstars/jumpcount/{a}/{b}` takes planet or station ids.

Game traffic: Socket.IO. Events are `42["event",{messageType,payload}]`; polling packets are split by `\x1e`. `ACTION_COMPLETED` wraps another message in `payload.message`.

Burn method (from Refined PrUn): per line, sum(order amount) x capacity / sum(queued order duration). Add workforce `unitsPerInterval` per day. Skip tiers with population <= 1 or capacity 0.

Stock estimate (`project` in `prun.py`): plays each line's queue forward from `updatedAt`. If production data predates the current game session (`loadedAt.production` < `loadedAt.session`, set on each new socket connection; `loadedAt.sites` won't do, because the game resends the site list after a building goes up), only worker use is estimated. Assumed, not confirmed in the game: queued orders run in list order, and the first one blocks the rest while its inputs are missing.

Trip plan (`cmd_trip` in `prun.py`): tries every mix of up to 8 more of each production building the base runs, with 0 to full housing (HB1-HB5, 100 workers each), and keeps the one with the most profit per day minus cost / 30 that fits budget, cargo and area. Purchases walk the exchange's order book. A surplus of something the base also uses is not counted as sold.

Flights (`flight`, formulas from prun-toolset's flight planner, for the standard starter ship only: basic hull, standard engine and reactor, 963 m3): FF = parsecs x 7.2 x reactor slider, with 30% the lowest. SF = 0.494 x STL slider x SF aboard for arriving, the same again for leaving (up to a limit), plus take-off and landing. Cruise time = km / (2 x 78.45 x SF) + 2 x SF seconds. Jumps run at 3.94 parsecs an hour at full reactor. At lower settings they take e^(1.11 x (1 - slider)) times as long, from `SFC` previews at 30%, 50%, 65% and 100%; a published flight that took twice as long at 65% does not apply to this ship. The sliders go down to 1% STL and 30.3% reactor. A charge before each further jump takes 450 s x reactor slider. An approach to a station took 14 SF more than the formula at 5% and 8%, 4 more at 1%. Gateways charge a fee per jump (6,000 AIC or 3,000 CIS seen 2026-12-27) and take 3 to 5 hours each; `haul` ignores them because they cost more than the FF they save. Distances to jump points change with the orbits; `GATE_KM` is typical. FIO's `/systemstars/jumproute/{a}/{b}` gives `Distance` per jump in map units, 12 to a parsec.

Repair method (from https://pct.fnar.net/building-degradation/): per material, amount - floor(amount x (180 - days) / 180). Only production and resource buildings need repairs. `recipes` assumes a repair every 90 days and 4 MCG per area (rocky planet; checked against one real base).

## Known gaps

- `recipes` ignores shipping, fees, housing, actual efficiency, output lost as buildings wear, and extra materials on non-rocky or extreme planets. It has no extraction recipes (FIO lists them empty).
- Goods bought but still at an exchange or in a warehouse there are not counted by `burn` or `trip`.
- No tests in this folder. The first version was checked with puppeteer-core plus a local socket.io server.

## Next

- Compare `flight` with `SFC` for a landing at a planet and with less SF aboard.
- Check `profit` once there are several real days, and the icon number when something runs low.
- Ideas not started: flag contracts that pay less than the goods are worth, fuel cost and real flight time in `trip`.

## References

- Refined PrUn (MIT), message types and burn logic: https://github.com/refined-prun/refined-prun
  - Types: `src/infrastructure/prun-api/data/*.types.d.ts`. Burn: `src/core/burn.ts`.
  - Its `XIT DATA` has a local read-only agent connection (`docs/data-catalog.md`), a possible alternative to our extension.
- prun-mcp (MIT), public data only: https://github.com/hyposcaler-bot/prun-mcp

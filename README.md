# PrUn Local

- `extension/` saves your bases, stock, production, workforce, open contracts, cash balance, ships and open exchange orders as the game loads them. Read-only. Data stays on your computer unless you set up your own bucket (below).
- `prun.py` combines that snapshot with public FIO prices. Python 3.9+, no packages.
- `prun_mcp.py` lets Claude run those reports for you (optional, below).

## Install the extension

1. Go to `chrome://extensions` and turn on **Developer mode**.
2. Click **Load unpacked** and pick the `extension` folder.
3. Reload APEX in the browser (not the Steam client).
4. In the extension popup, expand **Tiles for your data screen** and make one APEX screen with a `BS <planet>` tile for each base it lists, plus `CXOS` for your exchange orders. Ships (`FLT`), cash (`FINLA`) and contracts (`CONTS`) load by themselves, so add those only if the popup says they are missing. Open that screen once each time the game loads. The popup shows anything still missing.
5. The extension then saves `prun-snapshot-auto.json` to Chrome's download folder by itself, at most every 5 minutes, replacing the last copy. In Chrome settings > Downloads, "Ask where to save each file" must be off.
6. To save by hand instead, click the extension icon. When nothing says "missing", click **Download snapshot**.

## Linked trading tiles (optional)

After updating the extension, reload APEX. Otherwise the open tab isn't connected and tiles won't follow.

Off by default. Turn on **Link trading tiles** in the extension popup, then on any screen with these tiles pinned:

- Click a material row in a `CX <exchange>` tile: `CXPC`, `CXOB` and `CXPO` switch to that material.
- Click a row in the `CXL` tile: the `CX` tile switches to that exchange.
- Type a ticker such as `AL` in the **Ticker** box at the bottom of the game and press Enter: same as clicking its row.
  It uses the exchange of your pinned `CX` tile, or else the one your other tiles show. Type `AL.CI1` to pick another.

Click the row itself, not its buttons, links or material icon, which keep working as usual. Floating windows never
change. `CXPO` is left alone, with a notice, if anything is typed in its order form. Orders are never filled in or sent.

One click or Enter makes the game load up to three tiles. Refined PrUn's docs report a rule that every action contacting the
server needs a player click. Whether one may load three tiles is **not confirmed**, so using this is your call.

## Share between computers (optional)

Off by default. The extension can copy each auto-save to a private S3 bucket you own, and `prun.py` can read it from there.

1. Create a private bucket in your AWS account with this CORS rule, so the extension can reach it. Requests still need your key:
   `[{"AllowedOrigins": ["chrome-extension://*"], "AllowedMethods": ["GET", "PUT"], "AllowedHeaders": ["*"]}]`
2. Create an IAM user that can only `s3:GetObject` and `s3:PutObject` on `prun-snapshot.json` in that bucket, with one access key per computer. The extension stores its key unencrypted, so don't use a key that can do more than this and the plans below.
3. On each computer, open the extension popup, expand **Sync to your own AWS bucket**, click **Open in a tab** and enter the bucket and key.
4. On each computer, run `python3 prun.py cloud` and enter the same details. They are saved in `cloud.json`, which git ignores.

`python3 prun.py plans` keeps your own notes in `plans/` (ignored by git) the same on both computers. Run it before reading and after changing them. It copies whichever side changed, never deletes, and if both changed it saves the bucket's version next to yours to merge. It only looks at files directly in `plans/`. The IAM user also needs `s3:GetObject` and `s3:PutObject` on `plans/*`, and `s3:ListBucket` limited to the prefix `plans/`.

## Use

    python3 prun.py recipes --cx CI1 --top 20
    python3 prun.py burn --cx CI1 --days 7
    python3 prun.py value --cx CI1
    python3 prun.py contracts --cx CI1
    python3 prun.py trip --cx AI1 --budget 250000
    python3 prun.py sell
    python3 prun.py haul --days 3
    python3 prun.py profit --cx AI1
    python3 prun.py price AL COF
    python3 prun.py ships
    python3 prun.py orders

The popup shows the same days left as `burn`, without prices. When something will run out in under 4 days, the extension icon shows the whole days left, in red below 3.

`sell` compares what every exchange's buy orders would pay for what your bases make, for the stock you have now and what you will have in 7 days (`--days`). Name other goods to check those: `sell ALO RAT`. Income is converted to the closest exchange's currency at recent rates, and jumps are shown next to it.

`haul` checks whether a longer trip pays: sell what the base makes at another exchange, buy goods there that sell for more at your closest exchange, sell those on the way home. It compares that with selling at the closest exchange and flying back, and lists what to buy. **Unspent there** is money from the sale that the goods don't use up; it isn't counted as profit, because changing it on FX needs a PRO licence. It leaves in 3 days (`--days`) with what the base has by then. Fuel uses what is in the ship's tank, with the sliders at 5% STL and 65% reactor; change that with `--sf`, `--stl` and `--ftl`. **Hours to AI1** (or whichever exchange is closest) is how long until you have the money. **Cost of waiting** is what that money would earn meanwhile in new buildings that pay back in 20 days; set yours with `--payback`, or `--payback 0` if you aren't building.

`profit` shows what you really earned per day next to an estimate for your bases as they are now. The extension keeps one summary a day (cash, goods, building counts) from the day you install 0.9.0. It is saved in the local auto-save file only, not in your bucket. Each run also keeps the days it has seen in `snapshots/prun-history.json`, ignored by git, so they survive **Clear** or reinstalling the extension.

`trip` plans one trip to an exchange: supplies for a week (`--days`), plus the new buildings and housing that earn the most within your budget, cargo space and base area. Without `--budget` it uses your saved cash. It only suggests buildings that pay back within 30 days. `--no-build` lists supplies only, `--base` picks a base if you have several, and `--ship` picks a ship; otherwise it takes the one at the exchange or flying there. `--arrive` sets how many days until the goods reach the base. Without it, a ship flying there from that base is assumed to take as long on the way back, and anything else is taken as 2 days.

`burn`, `trip` and the popup count cargo on your ships that are at the base or flying to it. `orders` compares your open orders with the best price.

All of these except `recipes` and `price` read the `prun-snapshot*.json` with the newest game data from your Downloads folder, `snapshots/` here, or your bucket if set up.

## Ask Claude (optional)

`prun_mcp.py` is a local MCP server with those reports as read-only tools, so you can ask things like "what should I buy on my next trip?". Claude starts it when needed. It opens no port, and it can't change anything in the game, your files or your bucket settings.

What a report shows is sent to Claude as part of your conversation, including your cash, stock and contract partners' company names and preambles.

To connect it, put this in `.mcp.json` in the folder you use with Claude Code, with your own path (on Windows use `py` and `/` in the path):

    {"mcpServers": {"prun": {"command": "python3", "args": ["/path/to/chrome-universe/prun_mcp.py"]}}}

Then start a new session there and allow the server when asked.

## Limits

- `sell` counts selling straight into today's buy orders. It leaves out fuel, travel time and fees, so weigh the extra income against the extra jumps.
- `haul` estimates fuel and flight time for a standard 500 t starter ship, with formulas worked out by players ([prun-toolset](https://github.com/EoinCuinn/prun-toolset), [pu-arbitrage](https://github.com/WAL-InteractiveGB/pu-arbitrage)), so check it in `SFC` before flying. The figures were fitted to a few `SFC` previews. It leaves out gateways, ship wear, time spent at exchanges and price changes on the way, and assumes the ship starts at the base. The money for goods to bring back is only what the sale earns.
- `profit` values every day at today's prices, buildings at the materials they take on a rocky planet. It leaves out wear, and goods in sell orders are missed on days when `CXOS` wasn't loaded. Days you play on another computer show up only if this computer saw that snapshot.

- Recipe profit includes worker supplies and repairs (every 90 days, rocky planet), but not shipping, fees or housing. It assumes 100% efficiency.
- `burn` estimates stock for right now by playing your production queue forward from the snapshot. It can't see deliveries, trades or new orders since then. Use `--as-saved` for the stock as saved.
- Cargo on your ships counts for a base if the ship is there or flying to it, even if you mean to sell it elsewhere. Goods bought but still at an exchange don't count.
- `contracts` compares what is still to get and to give at exchange prices, without fuel or penalties. It doesn't price loans, other currencies or unusual conditions. Contracts include your partners' company names and the preamble (the note on the contract), and they are copied to your bucket if you set one up.
- `trip` only considers more of the production buildings a base already runs, on the recipes you queue now, for one base at a time. It leaves out fees and fuel, mentions your open buy orders without subtracting them, and warns if the planet needs special building materials.
- Your cash balance is saved without the transactions behind it, and orders without who you traded with. Both, and your ships, are copied to your bucket if you set one up.
- FIO prices are crowdsourced and can lag.
- A game update can change the message format and break the extension.

## Rule to keep

By default the extension only listens. Linked tiles is the one exception: it is off unless turned on, and acts only on
a real click or Enter in its ticker box. Refined PrUn's contributor docs report a hard rule from the
game's developers: no automated server requests without a player click. Don't add any.

Message names, the burn method and tile switching are based on Refined PrUn (MIT): https://github.com/refined-prun/refined-prun.
See THIRD_PARTY_NOTICES.md.

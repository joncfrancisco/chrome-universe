# PrUn Local

- `extension/` saves your bases, stock, production and workforce as the game loads them. Read-only. Data stays in your browser until you download it.
- `prun.py` combines that snapshot with public FIO prices. Python 3.9+, no packages.

## Install the extension

1. Go to `chrome://extensions` and turn on **Developer mode**.
2. Click **Load unpacked** and pick the `extension` folder.
3. Reload APEX in the browser (not the Steam client).
4. Open each base's production and workforce screens once.
5. The extension then saves `prun-snapshot-auto.json` to Chrome's download folder by itself, at most every 5 minutes, replacing the last copy. In Chrome settings > Downloads, "Ask where to save each file" must be off.
6. To save by hand instead, click the extension icon. When nothing says "missing", click **Download snapshot**.

## Linked trading tiles (optional)

After updating the extension, reload APEX. Otherwise the open tab isn't connected and tiles won't follow.

Off by default. Turn on **Link trading tiles** in the extension popup, then on any screen with these tiles pinned:

- Click a material row in a `CX <exchange>` tile: `CXPC`, `CXOB` and `CXPO` switch to that material.
- Click a row in the `CXL` tile: the `CX` tile switches to that exchange.

Click the row itself, not its buttons, links or material icon, which keep working as usual. Floating windows never
change. `CXPO` is left alone, with a notice, if anything is typed in its order form. Orders are never filled in or sent.

One click makes the game load up to three tiles. Refined PrUn's docs report a rule that every action contacting the
server needs a player click. Whether one click may load three tiles is **not confirmed**, so using this is your call.

## Use

    python3 prun.py recipes --cx CI1 --top 20
    python3 prun.py burn --cx CI1 --days 7
    python3 prun.py value --cx CI1

`burn` and `value` read the newest `prun-snapshot*.json` in your Downloads folder or in `snapshots/` here.

## Limits

- Recipe profit includes worker supplies and repairs (every 90 days, rocky planet), but not shipping, fees or housing. It assumes 100% efficiency.
- `burn` estimates stock for right now by playing your production queue forward from the snapshot. It can't see deliveries, trades or new orders since then. Use `--as-saved` for the stock as saved.
- `burn` ignores goods on ships in transit.
- FIO prices are crowdsourced and can lag.
- A game update can change the message format and break the extension.

## Rule to keep

By default the extension only listens. Linked tiles is the one exception: it is off unless turned on, and acts only on
a real click. Refined PrUn's contributor docs report a hard rule from the
game's developers: no automated server requests without a player click. Don't add any.

Message names, the burn method and tile switching are based on Refined PrUn (MIT): https://github.com/refined-prun/refined-prun.
See THIRD_PARTY_NOTICES.md.

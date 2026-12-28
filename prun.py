#!/usr/bin/env python3
"""Prosperous Universe helper: public prices from FIO, your bases from the PrUn Local extension.

  prun.py recipes [--cx CI1] [--building FP] [--top 20]   most profitable recipes
  prun.py burn    [--cx CI1] [--days 7]                   days of supplies left + shopping list
  prun.py value   [--cx CI1]                              what your stock would sell for
  prun.py contracts [--cx CI1]                            open and active contracts, priced
  prun.py trip    [--cx CI1] [--budget 250000]            what to buy on a trip: supplies, plus buildings that pay off
  prun.py sell    [AL ...] [--days 7]                     where your goods would sell best, now and in some days
  prun.py haul    [AL ...] [--days 3]                     is it worth selling further away and bringing goods back?
  prun.py price   AL C                                    prices of a material at every exchange
  prun.py profit  [--cx CI1] [--days 14]                  what you really earned per day, against the estimate
  prun.py ships                                           where your ships are, when they land and what they carry
  prun.py orders                                          your open exchange orders against the best price
  prun.py cloud                                           set up reading snapshots from your own S3 bucket
  prun.py plans                                           sync your notes in plans/ with that bucket

Needs Python 3.9+, no packages. This script never uploads your snapshot.
"""
import argparse
import getpass
import hashlib
import hmac
import itertools
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

FIO = "https://rest.fnar.net"
CACHE = Path(__file__).resolve().parent / ".cache"
SNAPSHOTS = [Path.home() / "Downloads", Path(__file__).resolve().parent / "snapshots"]
HISTORY = Path(__file__).resolve().parent / "snapshots" / "prun-history.json"  # one summary per day, from `prun.py profit`; git ignores it
CLOUD = Path(__file__).resolve().parent / "cloud.json"  # bucket and key, from `prun.py cloud`; never commit it
CLOUD_OBJECT = "prun-snapshot.json"
PLANS = Path(__file__).resolve().parent / "plans"  # private notes, also kept under plans/ in the bucket; never commit them
DAY_MS = 86_400_000
REPAIR_DAYS = 90  # assumed time between repairs; cost per day barely depends on it
# Fuel, as worked out by players: https://github.com/EoinCuinn/prun-toolset and https://github.com/WAL-InteractiveGB/pu-arbitrage
FF_PER_PARSEC = 7.2  # with the reactor slider at 100%
SF_BURN = 0.494  # share of the SF aboard that an approach burns with the STL slider at 100%
MAP_UNITS_PER_PARSEC = 12  # FIO's distances are in map units
SHIP_PUSH = 78.45  # m/s2, the limit of a basic hull; this and the next three are for the standard 500 t starter ship
PARSECS_PER_HOUR = 3.937  # with the reactor slider at 100%
MIN_REACTOR = 725 / 2400  # the lowest reactor setting its emitters allow
JUMP_SLOWDOWN = 1.11  # jumps take e^(this x (1 - reactor slider)) times as long; fits SFC at 30%, 50%, 65% and 100%
GATE_KM = {"planet": 61e6, "station": 14e6}  # typical flight between a jump point and a planet or station; it varies with the orbits
STATION_SF = 14  # extra SF an approach to a station takes at any slider setting
MIN_MARGIN = 0.03  # goods to bring back must sell for at least this much more than they cost
MCG_PER_AREA = 4  # foundation material on a normal rocky planet; FIO's building costs leave it out


# ---------- data ----------

def fio(path, max_age):
    """GET a public FIO endpoint, cached for max_age seconds. Falls back to an old copy if FIO is down."""
    file = CACHE / (path.strip("/").replace("/", "_") + ".json")
    if file.exists() and time.time() - file.stat().st_mtime < max_age:
        return json.loads(file.read_text("utf-8"))
    try:
        req = urllib.request.Request(FIO + path, headers={"Accept": "application/json", "User-Agent": "prun-local/0.1"})
        with urllib.request.urlopen(req, timeout=60) as res:
            data = json.load(res)
    except (OSError, ValueError) as err:
        if not file.exists():
            sys.exit(f"Could not reach FIO ({err}).")
        age = (time.time() - file.stat().st_mtime) / 3600
        print(f"Warning: FIO unreachable, using a copy from {age:.1f} hours ago.", file=sys.stderr)
        return json.loads(file.read_text("utf-8"))
    CACHE.mkdir(exist_ok=True)
    # Swap the finished file in, so another prun.py running now never reads half of it.
    temp = file.with_suffix(f".{os.getpid()}.tmp")
    temp.write_text(json.dumps(data), "utf-8")
    try:
        temp.replace(file)
    except PermissionError:  # Windows, while another one has it open: keep that copy
        temp.unlink()
    return data


def prices(cx):
    rows = fio("/exchange/all", 600)
    book = {r["MaterialTicker"]: r for r in rows if r["ExchangeCode"] == cx}
    if not book:
        sys.exit(f"Unknown exchange {cx}. Options: {', '.join(sorted({r['ExchangeCode'] for r in rows}))}")
    return book


def signed_request(cfg, method, key, query="", body=b"", headers=None, now=None):
    """An S3 request signed with AWS Signature Version 4. The key and query must already be URL-safe."""
    host = f"{cfg['bucket']}.s3.{cfg['region']}.amazonaws.com"
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))
    scope = f"{stamp[:8]}/{cfg['region']}/s3/aws4_request"
    digest = hashlib.sha256(body).hexdigest()
    names = "host;x-amz-content-sha256;x-amz-date"
    request = f"{method}\n/{key}\n{query}\nhost:{host}\nx-amz-content-sha256:{digest}\nx-amz-date:{stamp}\n\n{names}\n{digest}"
    secret = ("AWS4" + cfg["secret_access_key"]).encode()
    for part in scope.split("/"):
        secret = hmac.new(secret, part.encode(), hashlib.sha256).digest()
    text = f"AWS4-HMAC-SHA256\n{stamp}\n{scope}\n{hashlib.sha256(request.encode()).hexdigest()}"
    signature = hmac.new(secret, text.encode(), hashlib.sha256).hexdigest()
    url = f"https://{host}/{key}" + (f"?{query}" if query else "")
    return urllib.request.Request(url, method=method, data=body if method == "PUT" else None, headers={
        **(headers or {}),
        "x-amz-content-sha256": digest,
        "x-amz-date": stamp,
        "Authorization": f"AWS4-HMAC-SHA256 Credential={cfg['access_key_id']}/{scope}, SignedHeaders={names}, Signature={signature}",
    })


def s3(cfg, method, key, **options):
    """The response body. Raises OSError if the bucket can't be reached, ValueError with S3's reason if it refuses."""
    try:
        with urllib.request.urlopen(signed_request(cfg, method, key, **options), timeout=15) as res:
            return res.read()
    except urllib.error.HTTPError as err:
        code = re.search(r"<Code>(\w+)<", err.read().decode("utf-8", "replace"))
        raise ValueError(code.group(1) if code else f"HTTP {err.code}") from None


def cloud_snapshot(cfg):
    """Newest snapshot in the user's bucket. Raises OSError or ValueError with a readable reason."""
    try:
        return json.loads(s3(cfg, "GET", CLOUD_OBJECT))
    except ValueError as err:
        # The key can't list the bucket, so S3 says AccessDenied when the file isn't there yet.
        if str(err) == "AccessDenied":
            raise ValueError("nothing uploaded yet, or the key isn't allowed") from None
        raise


def local_snapshots():
    """(name, content) of every snapshot file on this computer."""
    found = []
    for file in (f for folder in SNAPSHOTS for f in folder.glob("prun-snapshot*.json")):
        try:
            found.append((file.name, json.loads(file.read_text("utf-8"))))
        except (OSError, ValueError):
            print(f"Warning: skipped unreadable {file}.", file=sys.stderr)
    return [(name, s) for name, s in found if isinstance(s, dict)]


def load_snapshot(path):
    """The given file, or the snapshot with the newest game data from this computer and the user's bucket."""
    if path:
        found = [(Path(path).name, json.loads(Path(path).read_text("utf-8")))]
    else:
        found = local_snapshots()
        if CLOUD.exists():
            try:
                found.append(("from your bucket", cloud_snapshot(json.loads(CLOUD.read_text("utf-8")))))
            except (OSError, ValueError, KeyError) as err:
                print(f"Warning: could not read your bucket ({err}). Using this computer's snapshots.", file=sys.stderr)
    found = [(name, s) for name, s in found if isinstance(s, dict) and s.get("format") == "prun-local" and s.get("updatedAt")]
    if not found:
        sys.exit(f"{path} is not a PrUn Local snapshot." if path else
                 "No prun-snapshot*.json in Downloads or snapshots/. Download one from the extension, or pass --snapshot PATH.")
    name, snap = max(found, key=lambda x: x[1]["updatedAt"])
    hours = (time.time() * 1000 - snap["updatedAt"]) / 3_600_000
    print(f"Snapshot: {name}, {hours:.1f} hours old\n")
    return snap


def cmd_cloud(args):
    """Asks for the bucket and key, saves them next to this script and checks them."""
    cfg = {
        "bucket": input("Bucket: ").strip(),
        "region": input("Region [us-east-1]: ").strip() or "us-east-1",
        "access_key_id": input("Access key ID: ").strip(),
        "secret_access_key": getpass.getpass("Secret access key (hidden): ").strip(),
    }
    CLOUD.touch(mode=0o600)
    os.chmod(CLOUD, 0o600)
    CLOUD.write_text(json.dumps(cfg, indent=2), "utf-8")
    print(f"Saved to {CLOUD.name}. Never share or commit it.")
    try:
        hours = (time.time() * 1000 - cloud_snapshot(cfg)["updatedAt"]) / 3_600_000
        print(f"It works: the snapshot in your bucket is {hours:.1f} hours old.")
    except (OSError, ValueError, KeyError) as err:
        sys.exit(f"Could not read a snapshot: {err}.")


def cmd_plans(args):
    """Copies plans/ to and from the bucket, whichever side changed since the last sync. Never deletes, never picks a winner."""
    if not CLOUD.exists():
        sys.exit("No bucket set up on this computer. Run `prun.py cloud` first.")
    md5 = lambda data: hashlib.md5(data).hexdigest()  # what S3 reports as the ETag of a plain upload
    plain = re.compile(r"\w[\w.-]*", re.ASCII)
    PLANS.mkdir(exist_ok=True)
    state = PLANS / ".sync.json"  # checksum of each file when both sides last agreed
    try:
        cfg = json.loads(CLOUD.read_text("utf-8"))
        base = json.loads(state.read_text("utf-8")) if state.exists() else {}
        listing = s3(cfg, "GET", "", query="list-type=2&prefix=plans%2F").decode("utf-8")
        there = {k: tag for k, tag in re.findall(r"<Key>plans/([^<]+)</Key>.*?<ETag>(?:&quot;|\")(\w+)", listing, re.S)
                 if plain.fullmatch(k)}
        names = {f.name for f in PLANS.iterdir() if f.is_file() and ".bucket." not in f.name and not f.name.startswith(".")}
        failed = False
        for name in sorted(names | set(there)):
            file = PLANS / name
            copy = file.with_name(f"{file.stem}.bucket{file.suffix or '.txt'}")
            data = file.read_bytes() if file.exists() else None
            mine, theirs, last = data is not None and md5(data), there.get(name), base.get(name)
            if not plain.fullmatch(name):
                print(f"{name}: skipped, rename it using only letters, digits, dots, dashes and underscores")
                failed = True
                continue
            if copy.exists():
                print(f"{name}: still waiting. Merge {copy.name} into it, delete {copy.name}, then run this again")
                failed = True
                continue
            if mine == theirs:
                result = "already the same"
            elif data is not None and theirs in (None, last):
                # The condition makes S3 refuse if the other computer uploaded since the listing.
                s3(cfg, "PUT", f"plans/{name}", body=data, headers={"If-Match": f'"{theirs}"'} if theirs else {"If-None-Match": "*"})
                result, theirs = "uploaded", mine
            else:
                new = s3(cfg, "GET", f"plans/{name}")
                conflict = data is not None and mine != last
                target = copy if conflict else file
                temp = PLANS / f".{name}.part"
                temp.write_bytes(new)
                temp.replace(target)
                theirs = md5(new)
                result = "downloaded"
                if conflict:
                    failed = True
                    result = f"changed on both sides. Yours is untouched; merge {copy.name} into it, delete {copy.name}, then run this again"
            print(f"{name}: {result}")
            base[name] = theirs
            state.write_text(json.dumps(base, indent=2), "utf-8")
    except (OSError, ValueError, KeyError) as err:
        reason = {"AccessDenied": "this key isn't allowed to use plans/", "PreconditionFailed": "the bucket changed meanwhile, run this again"}
        sys.exit(f"Stopped: {reason.get(str(err), err)}.")
    if failed:
        sys.exit(1)


# ---------- calculations ----------

def buy_price(book, ticker):
    """Ask, or the average price if nobody is selling right now."""
    row = book.get(ticker, {})
    return row.get("Ask") or row.get("PriceAverage") or None


def materials_of(building):
    """What a building takes to put up on a normal rocky planet: {ticker: amount}."""
    return {**{m["CommodityTicker"]: m["Amount"] for m in building["BuildingCosts"]}, "MCG": MCG_PER_AREA * building["AreaCost"]}


def upkeep(buildings, needs, book):
    """Worker supplies and repairs per building per day: ({ticker: (workers, repairs)}, unpriced tickers).

    Workers: every supply, optional ones included, since full efficiency needs them all. FIO's amounts are per 100 workers.
    Repairs: a building loses 1/180 of its materials per day, rounded up per material when repaired.
    """
    unpriced = set()

    def cost(amounts):
        total = 0
        for ticker, n in amounts:
            price = buy_price(book, ticker)
            if n and not price:
                unpriced.add(ticker)
            total += (price or 0) * n
        return total

    out = {}
    for b in buildings:
        supplies = [(n["MaterialTicker"], n["Amount"] * b[t["WorkforceType"].capitalize() + "s"] / 100)
                    for t in needs for n in t["Needs"]]
        lost = [(t, n - n * (180 - REPAIR_DAYS) // 180) for t, n in materials_of(b).items()]
        out[b["Ticker"]] = cost(supplies), cost(lost) / REPAIR_DAYS
    return out, unpriced


def rank_recipes(recipes, book, costs, building=None):
    """Profit per building per day at 100% efficiency: buy inputs at ask, sell outputs at bid, pay upkeep."""
    out = []
    for r in recipes:
        if not r["Outputs"] or not r["TimeMs"] or (building and r["BuildingTicker"] != building):
            continue
        asks = [(book.get(i["Ticker"], {}).get("Ask"), i["Amount"]) for i in r["Inputs"]]
        bids = [(book.get(o["Ticker"], {}).get("Bid"), o["Amount"]) for o in r["Outputs"]]
        if any(not p for p, _ in asks + bids):
            continue
        cost = sum(p * n for p, n in asks)
        revenue = sum(p * n for p, n in bids)
        runs = DAY_MS / r["TimeMs"]
        workers, repairs = costs[r["BuildingTicker"]]
        profit = (revenue - cost) * runs - workers - repairs
        # Days of one building's output that current buy orders could absorb.
        depth = min((book[o["Ticker"]].get("Demand") or 0) / (o["Amount"] * runs) for o in r["Outputs"])
        side = lambda xs: "+".join(f"{x['Amount']}{x['Ticker']}" for x in xs)
        out.append({
            "building": r["BuildingTicker"],
            "recipe": f"{side(r['Inputs']) or '(nothing)'} > {side(r['Outputs'])}",
            "profit_day": profit,
            "workers_day": workers,
            "repairs_day": repairs,
            "margin": profit / (revenue * runs),
            "depth": depth,
        })
    return sorted(out, key=lambda x: -x["profit_day"])


def planet(address):
    for line in (address or {}).get("lines", []):
        if line["type"] in ("PLANET", "STATION"):
            e = line["entity"]
            return e["name"] if e["name"] == e["naturalId"] else f"{e['name']} ({e['naturalId']})"
    return "?"


def stock(stores):
    total = defaultdict(float)
    for store in stores:
        for item in store.get("items", []):
            if item.get("quantity"):
                total[item["quantity"]["material"]["ticker"]] += item["quantity"]["amount"]
    return total


def project(lines, workers, have, start, now, deliveries=()):
    """Estimate stock at `now` from stock at `start` (ms) by playing the production queues forward.

    An order takes its inputs when it starts and delivers when it ends. A recurring order goes back to the end
    of the queue. Assumes the first queued order waits for its inputs. Knows nothing about deliveries, trades,
    new orders or a full store. `workers` is {ticker: use per day}. `deliveries` is [(ms, {ticker: amount})].
    """
    have = defaultdict(float, have)
    coming = sorted(deliveries, key=lambda x: x[0])
    state = []
    for line in lines:
        timed = [o for o in line["orders"] if (o.get("duration") or {}).get("millis")]
        # Halted orders keep their slot but never finish. Orders due before `start` are already in stock.
        running = [((o.get("completion") or {}).get("timestamp") or math.inf, o)
                   for o in line["orders"] if o.get("started")]
        running = [(math.inf if o.get("halted") else end, o) for end, o in running]
        state.append({
            "slots": line["capacity"],
            "running": [(end, o) for end, o in running if end > start],
            "queue": [o for o in timed if not o.get("started")],
        })
    t = start
    while True:
        while coming and coming[0][0] <= t:
            for ticker, n in coming.pop(0)[1].items():
                have[ticker] += n
        for line in state:
            while line["queue"] and len(line["running"]) < line["slots"]:
                order = line["queue"][0]
                if any(have[x["material"]["ticker"]] < x["amount"] for x in order["inputs"]):
                    break
                for x in order["inputs"]:
                    have[x["material"]["ticker"]] -= x["amount"]
                line["queue"].pop(0)
                if order.get("recurring"):
                    line["queue"].append(order)
                line["running"].append((t + order["duration"]["millis"], order))
        end = min([now] + [e for line in state for e, _ in line["running"]] + [at for at, _ in coming[:1]])
        for ticker, per_day in workers.items():
            have[ticker] = max(0, have[ticker] - per_day * (end - t) / DAY_MS)
        t = end
        for line in state:
            for e, order in line["running"]:
                if e <= t:
                    for x in order["outputs"]:
                        have[x["material"]["ticker"]] += x["amount"]
            line["running"] = [(e, o) for e, o in line["running"] if e > t]
        if t >= now:
            return have


def old_production(snap, site_id):
    """True if the production queue was loaded before the game last connected, so it may have missed changes.

    Snapshots from before 0.5.1 have no session time. The site list is a poor stand-in: building resends it.
    """
    loaded = snap["loadedAt"]
    return loaded["production"].get(site_id, 0) < (loaded.get("session") or loaded["sites"] or 0)


def queued(snap, line):
    """The orders that show what a line will keep doing: its queue, or what is running now if the queue is empty."""
    recurring = any(o.get("recurring") for x in snap["production"].values() for o in x["orders"])
    orders = [o for o in line["orders"] if not o.get("started") and (o.get("recurring") or not recurring)]
    orders = orders or [o for o in line["orders"] if o.get("started") and not o.get("halted")]
    return [o for o in orders if (o.get("duration") or {}).get("millis")]


def slot_rates(orders):
    """Net goods per day for one building working through these orders, at the line's current efficiency."""
    net = defaultdict(float)
    days = sum(o["duration"]["millis"] for o in orders) / DAY_MS
    for o in orders:
        for x in o["inputs"]:
            net[x["material"]["ticker"]] -= x["amount"] / days
        for x in o["outputs"]:
            net[x["material"]["ticker"]] += x["amount"] / days
    return net


NOT_YOURS = ("CONSTRUCTION_STORE", "UPKEEP_STORE")  # given to a planet project or its upkeep
STATIONS = {"AI1": "ANT", "CI1": "BEN", "CI2": "ARC", "IC1": "HRT", "NC1": "MOR", "NC2": "HUB"}


def place_id(address):
    return next((x["entity"]["naturalId"] for x in (address or {}).get("lines", []) if x["type"] in ("PLANET", "STATION")), None)


def fleet(snap, now):
    """Where each ship is, or where it is going. A flight that is past its arrival has landed. Same as in extension/burn.js."""
    out = []
    for ship in snap.get("ships", {}).values():
        flight = snap.get("flights", {}).get(ship.get("flightId"))
        flying = flight["arrival"]["timestamp"] > now if flight else bool(ship.get("flightId"))
        out.append({
            "ship": ship,
            "name": ship.get("name") or ship.get("registration") or "?",
            "flying": flying,
            "flight": flight,
            "address": flight["destination"] if flight else ship.get("address"),
            "arrival": flight["arrival"]["timestamp"] if flight and flying else None,
            "hold": snap["stores"].get(ship.get("idShipStore")) or {},
        })
    return out


def incoming(snap, site_id, now):
    """Cargo on your ships at this base or flying to it: [(landing time in ms, {ticker: amount})], soonest first."""
    here = place_id(snap["sites"][site_id]["address"])
    return sorted(((x["arrival"] or now, stock([x["hold"]])) for x in fleet(snap, now)
                   if place_id(x["address"]) == here and (not x["flying"] or x["arrival"])), key=lambda x: x[0])


def base_stock(snap, site_id, when=None, deliveries=()):
    """Stock by ticker as saved, and estimated for `when` (ms). Includes supplies already handed to workers."""
    have = stock(s for s in snap["stores"].values() if s["addressableId"] == site_id)
    workers = defaultdict(float)
    for tier in snap["workforces"].get(site_id, []):
        if tier["population"] <= 1 or tier["capacity"] == 0:
            continue
        for need in tier["needs"]:
            workers[need["material"]["ticker"]] += need["unitsPerInterval"]
            have[need["material"]["ticker"]] += need.get("remainingAllocation") or 0
    # Stock is live while the game is open, so it is as of the last message of any kind.
    # An old queue can't be lined up with newer stock, so then only worker use is estimated.
    lines = [] if old_production(snap, site_id) else [x for x in snap["production"].values() if x["siteId"] == site_id]
    return have, project(lines, workers, have, snap["updatedAt"], when, deliveries) if when else have, workers


def base_burn(snap, site_id, now=None):
    """Net use per day and stock, by ticker. Same method as Refined PrUn's XIT BURN, and as extension/burn.js.

    With `now` (ms), stock is estimated for that time. Returns (net users, {ticker: (saved, now)} for goods made).
    """
    have, est, workers = base_stock(snap, site_id, now)
    net = defaultdict(float)
    made = set()
    for line in snap["production"].values():
        if line["siteId"] == site_id:
            orders = queued(snap, line)
            made |= {x["material"]["ticker"] for o in orders for x in o["outputs"]}
            for ticker, n in slot_rates(orders).items():
                net[ticker] += n * line["capacity"]
    for ticker, n in workers.items():
        net[ticker] -= n
    users = [
        {"ticker": t, "per_day": -n, "saved": have[t], "have": est[t], "days": est[t] / -n}
        for t, n in net.items() if n < -0.01
    ]
    used = {x["ticker"] for x in users}
    return users, {t: (have[t], est[t]) for t in sorted(made - used)}


# ---------- selling and profit ----------

def currency_rates(to):
    """{currency: value of one unit in `to`}, from the average price of recent trades on FIO.

    Each pair is traded in both directions at slightly different prices, so this takes the middle of the two.
    """
    traded = {(x["BaseCurrencyCode"], x["QuoteCurrencyCode"]): x["Volume"] / x["Traded"]
              for x in fio("/currency/all", 3600) if x["Traded"] and x["Volume"]}
    out = {to: 1}
    for c in set(CURRENCY.values()) - {to}:
        there, back = traded.get((c, to)), traded.get((to, c))
        if there or back:
            out[c] = math.sqrt((there or 1 / back) * (1 / back if back else there))
    return out


def sale(orders, n):
    """(income, number sold) from selling n units into an exchange's buy orders, best price first."""
    income, left = 0, n
    for o in sorted(orders, key=lambda o: -o["ItemCost"]):
        take = left if o["ItemCount"] is None else min(left, o["ItemCount"])  # None = the market maker, unlimited
        income += take * o["ItemCost"]
        left -= take
        if left <= 0:
            break
    return income, n - left


def summary(snap):
    """Everything the company owns, small enough to keep for every day. Same as `summary` in extension/core.js.

    Cash includes money held in buy orders. Goods include those in sell orders and inside running production.
    """
    loaded = snap["loadedAt"]
    if not loaded.get("cash"):
        return None
    cash, buildings = defaultdict(float, snap["cash"]), defaultdict(int)
    goods = stock(s for s in snap["stores"].values() if s["type"] not in NOT_YOURS)
    for x in snap.get("orders", {}).values():
        if x["type"] == "BUYING":
            cash[x["limit"]["currency"]] += x["amount"] * x["limit"]["amount"]
        else:
            goods[x["ticker"]] += x["amount"]
    for line in snap["production"].values():
        for o in line["orders"]:
            for x in o["inputs"] if o.get("started") else []:
                goods[x["material"]["ticker"]] += x["amount"]
    for site in snap["sites"].values():
        for p in site["platforms"]:
            buildings[p["module"]["reactorTicker"]] += 1
    return {"at": snap["updatedAt"], "cash": dict(cash), "goods": dict(goods), "buildings": dict(buildings),
            "orders": (loaded.get("orders") or 0) >= (loaded.get("session") or 0) and bool(loaded.get("orders"))}


def made_to_sell(snap):
    """{material: ids of the bases making it}, for goods that no base uses as an input."""
    made, used = defaultdict(set), set()
    for line in snap["production"].values():
        for o in queued(snap, line):
            used |= {x["material"]["ticker"] for x in o["inputs"]}
            for x in o["outputs"]:
                made[x["material"]["ticker"]].add(line["siteId"])
    return {g: sites for g, sites in made.items() if g not in used}


def return_goods(buy, sell, rate, money, max_t, max_m3, sizes):
    """What to buy at one exchange and resell at another: {ticker: [number, cost, highest price, income, lowest price]}.

    `buy` and `sell` are {ticker: orders}. `rate` turns the selling currency into the buying one. Takes the best
    return on the money first, order by order, until the money, the space or the margin runs out.
    """
    steps = []
    for g in buy:
        asks = [[o["ItemCount"] or math.inf, o["ItemCost"]] for o in sorted(buy[g], key=lambda o: o["ItemCost"])]
        bids = [[o["ItemCount"] or math.inf, o["ItemCost"]] for o in sorted(sell[g], key=lambda o: -o["ItemCost"])]
        while asks and bids:
            margin = bids[0][1] * rate / asks[0][1] - 1
            if margin < MIN_MARGIN:
                break
            n = min(asks[0][0], bids[0][0])
            steps.append((margin, g, n, asks[0][1], bids[0][1]))
            for side in (asks, bids):
                side[0][0] -= n
                if not side[0][0] > 0:
                    side.pop(0)
    out = {}
    for _, g, n, ask, bid in sorted(steps, key=lambda x: -x[0]):
        t, m3 = sizes[g]
        n = math.floor(min(n, money / ask, max_t / t, max_m3 / m3) + 1e-9)
        if n > 0:
            money, max_t, max_m3 = money - n * ask, max_t - n * t, max_m3 - n * m3
            x = out.setdefault(g, [0, 0, 0, 0, bid])
            out[g] = [x[0] + n, x[1] + n * ask, max(x[2], ask), x[3] + n * bid, min(x[4], bid)]
    return out


def flight(parsecs, jumps, sf_aboard, stl, ftl, start=None, end=None):
    """{"sf", "ff", "hours"} for one flight of a standard 500 t starter ship. `start` and `end` are FIO planets,
    or None for a station.

    Formulas from prun-toolset's flight planner, fitted to seven SFC previews from a planet to two stations.
    Cargo doesn't matter: this engine pushes a full starter ship to the hull's limit anyway.
    """
    def through_air(planet, landing):
        thick = planet["Pressure"] or 0
        thick = max(thick, 0.1) ** -math.log10(2) if landing else thick ** math.log10(2)
        km, push = planet["Radius"] / 1000 * (0.15 + 0.45 * thick), SHIP_PUSH / 350.11
        sf = math.ceil(math.sqrt(km / (13.71 * push)))
        return sf, km / (2 * push * sf) + 2 * sf

    def cruise(km, sf):
        return 2 * math.sqrt(km / SHIP_PUSH) if km <= 4 * SHIP_PUSH * sf ** 2 else km / (2 * SHIP_PUSH * sf) + 2 * sf

    ftl = max(ftl, MIN_REACTOR)
    up, landing = through_air(start, False) if start else (0, 0), through_air(end, True) if end else (0, 0)
    out_km, in_km = (GATE_KM["planet" if x else "station"] for x in (start, end))
    arriving = SF_BURN * stl * (sf_aboard - up[0])
    leaving = min(arriving, math.sqrt(out_km / (4 * SHIP_PUSH)))
    hours = (up[1] + landing[1] + cruise(out_km, leaving) + cruise(in_km, arriving) + 450 * ftl * (jumps - 1)) / 3600
    jumping = parsecs / PARSECS_PER_HOUR * math.exp(JUMP_SLOWDOWN * (1 - ftl))
    return {"sf": up[0] + landing[0] + leaving + arriving + (0 if end else STATION_SF), "ff": parsecs * FF_PER_PARSEC * ftl,
            "hours": hours + jumping}


# ---------- trip planner ----------

LEVELS = ["PIONEER", "SETTLER", "TECHNICIAN", "ENGINEER", "SCIENTIST"]
HOUSING = dict(zip(LEVELS, ["HB1", "HB2", "HB3", "HB4", "HB5"]))  # 100 workers each
PAYBACK_DAYS = 30  # a building must earn back its cost within this time to be suggested
MAX_NEW = 8  # most new buildings of one kind to consider


def purchase(orders, n):
    """(cost, highest price paid) for n units from an exchange's sell orders, or None if it doesn't have that many."""
    cost = 0
    for o in sorted(orders, key=lambda o: o["ItemCost"]):
        take = n if o["ItemCount"] is None else min(n, o["ItemCount"])  # None = the market maker, unlimited
        cost += take * o["ItemCost"]
        n -= take
        if n <= 0:
            return cost, o["ItemCost"]
    return None


def base_model(snap, site_id, buildings, needs):
    """What one more building of each kind at this base would use, make and employ."""
    site = snap["sites"][site_id]
    tickers = {p["module"]["reactorName"]: p["module"]["reactorTicker"] for p in site["platforms"]}
    kinds = {}
    for line in snap["production"].values():
        ticker = tickers.get(line["type"])
        orders = queued(snap, line) if line["siteId"] == site_id else []
        if not orders or not ticker or not line["efficiency"]:
            continue
        jobs = {level: buildings[ticker][level.capitalize() + "s"] for level in LEVELS}
        jobs = {level: n for level, n in jobs.items() if n}
        eff = {w["level"]: w["efficiency"] for w in line["workforces"]}
        staffed = sum(eff.get(level, 0) * n for level, n in jobs.items()) / sum(jobs.values())
        # Rates if every job were filled and every worker supplied. Experts, programs and wear stay as they are.
        kinds[ticker] = {"count": line["capacity"], "jobs": jobs,
                         "rates": {t: n / staffed for t, n in slot_rates(orders).items()} if staffed else {}}
    return {
        "kinds": kinds,
        "area": site["area"] - sum(p["area"] for p in site["platforms"]),
        "room": {tier["level"]: tier["capacity"] for tier in snap["workforces"].get(site_id, [])},
        "needs": {n["WorkforceType"]: {x["MaterialTicker"]: x["Amount"] / 100 for x in n["Needs"]} for n in needs},
    }


def base_day(model, extra, bid, ask, repairs):
    """(profit per day, net goods per day, share of jobs filled) with `extra` {building ticker: number} added.

    Goods the base makes and also uses count only as far as they are used: a surplus isn't counted as sold.
    """
    count = {t: k["count"] + extra.get(t, 0) for t, k in model["kinds"].items()}
    jobs = {level: sum(count[t] * k["jobs"].get(level, 0) for t, k in model["kinds"].items()) for level in LEVELS}
    room = {level: model["room"].get(level, 0) + 100 * extra.get(HOUSING[level], 0) for level in LEVELS}
    filled = {level: min(1, room[level] / n) for level, n in jobs.items() if n}
    net, inputs = defaultdict(float), set()
    for ticker, k in model["kinds"].items():
        staffed = sum(filled[level] * n for level, n in k["jobs"].items()) / sum(k["jobs"].values())
        for good, n in k["rates"].items():
            net[good] += n * count[ticker] * staffed
            if n < 0:
                inputs.add(good)
    for level, share in filled.items():
        for good, n in model["needs"][level].items():
            net[good] -= n * jobs[level] * share
            inputs.add(good)
    profit = sum(n * ask(t) if n < 0 else 0 if t in inputs else n * bid(t) for t, n in net.items())
    profit -= sum(repairs[t] * n for t, n in count.items())
    total = sum(jobs.values())
    return profit, net, sum(filled[x] * jobs[x] for x in filled) / total if total else 1


def trip_options(model, materials):
    """Every mix of new buildings that fits the area, each with the housing it needs or less."""
    kinds = list(model["kinds"])
    area = lambda extra: sum(materials[t]["area"] * n for t, n in extra.items())
    for numbers in itertools.product(range(MAX_NEW + 1), repeat=len(kinds)):
        extra = {t: n for t, n in zip(kinds, numbers) if n}
        if area(extra) > model["area"]:
            continue
        beds = []
        for level in LEVELS:
            jobs = sum((k["count"] + extra.get(t, 0)) * k["jobs"].get(level, 0) for t, k in model["kinds"].items())
            beds.append(range(max(0, math.ceil((jobs - model["room"].get(level, 0)) / 100)) + 1))
        for blocks in itertools.product(*beds):
            full = {**extra, **{HOUSING[level]: n for level, n in zip(LEVELS, blocks) if n}}
            if area(full) <= model["area"]:
                yield full


# ---------- output ----------

CURRENCY = {"AI1": "AIC", "CI1": "CIS", "CI2": "CIS", "IC1": "ICA", "NC1": "NCC", "NC2": "NCC"}

def table(head, rows):
    rows = [[str(c) for c in r] for r in rows]
    widths = [max(len(r[i]) for r in [head] + rows) for i in range(len(head))]
    numeric = [all(r[i][:1] in "-0123456789" and " " not in r[i] for r in rows) for i in range(len(head))]
    for r in [head, ["-" * w for w in widths]] + rows:
        print("  ".join(c.rjust(w) if n else c.ljust(w) for c, w, n in zip(r, widths, numeric)).rstrip())


def cmd_recipes(args):
    book = prices(args.cx)
    costs, unpriced = upkeep(fio("/building/allbuildings", 86400), fio("/global/workforceneeds", 86400), book)
    ranked = rank_recipes(fio("/recipes/allrecipes", 86400), book, costs, args.building)
    if not ranked:
        sys.exit("No recipe has live prices for all its materials there.")
    table(["Building", "Recipe", "Profit/day", "Workers/day", "Repairs/day", "Margin", "Demand (days)"],
          [[r["building"], r["recipe"], f"{r['profit_day']:,.0f}", f"{r['workers_day']:,.0f}",
            f"{r['repairs_day']:,.0f}", f"{r['margin']:.0%}", f"{r['depth']:,.1f}"]
           for r in ranked[:args.top]])
    if unpriced:
        print(f"\nNo {args.cx} price for {', '.join(sorted(unpriced))}: some worker or repair costs are too low.")
    print("\nPer building at 100% efficiency, after worker supplies and repairs. Excludes shipping, fees and housing."
          "\nDemand = days of one building's output that current buy orders would absorb.")


def cmd_burn(args):
    snap, book = load_snapshot(args.snapshot), prices(args.cx)
    now = None if args.as_saved else time.time() * 1000
    buy = defaultdict(int)
    for site_id, site in snap["sites"].items():
        print(planet(site["address"]))
        missing = [k for k in ("production", "workforces") if site_id not in snap["loadedAt"][k]]
        if not any(s["addressableId"] == site_id for s in snap["stores"].values()):
            missing.append("stock")
        if missing:
            print(f"  INCOMPLETE, no {' or '.join(missing)} data. Open its BS tile in the game and download again.")
        if now and "production" not in missing and old_production(snap, site_id):
            print("  Production data is from an earlier visit, so only worker use is estimated since the snapshot."
                  "\n  Open this base's BS tile in the game for a full estimate.")
        users, made = base_burn(snap, site_id, now)
        at = now or snap["updatedAt"]
        deliveries = [((ms - at) / DAY_MS, cargo) for ms, cargo in incoming(snap, site_id, at)]
        for x in users:
            coming = [(day, cargo[x["ticker"]]) for day, cargo in deliveries if cargo.get(x["ticker"])]
            for day, n in coming:
                if day <= x["days"]:  # only if it lands before the stock runs out
                    x["days"] += n / x["per_day"]
            x["soon"] = sum(n for day, n in coming if day <= args.days)
            x["coming"] = ", ".join(f"{n:.0f} " + (f"in {day:.1f}d" if day else "aboard") for day, n in coming) or "-"
        rows = sorted(users, key=lambda x: x["days"])
        if rows and now:
            table(["Item", "Use/day", "Saved", "Now (est.)", "Days left", "On your ships"],
                  [[x["ticker"], f"{x['per_day']:.1f}", f"{x['saved']:.0f}", f"{x['have']:.0f}", f"{x['days']:.1f}", x["coming"]]
                   for x in rows])
        elif rows:
            table(["Item", "Use/day", "Have", "Days left"],
                  [[x["ticker"], f"{x['per_day']:.1f}", f"{x['have']:.0f}", f"{x['days']:.1f}"] for x in rows])
        if made and now:
            print("Made here, now (est.): " + ", ".join(f"{e:.0f} {t} (saved {s:.0f})" for t, (s, e) in made.items()))
        for x in rows:
            buy[x["ticker"]] += max(0, math.ceil(args.days * x["per_day"] - x["have"] - x["soon"]))
        print()
    if now:
        print("Estimates assume nothing changed since the snapshot: no trades, new orders or unloading.\n")
    if not snap["loadedAt"].get("ships"):
        print("Ships are not in the snapshot, so goods in transit are left out.\n")
    lines, total, unpriced = [], 0, []
    for ticker, n in sorted(buy.items()):
        if n:
            ask = book.get(ticker, {}).get("Ask")
            total += (ask or 0) * n
            if not ask:
                unpriced.append(ticker)
            lines.append([ticker, n, f"{ask:,.2f}" if ask else "-", f"{ask * n:,.0f}" if ask else "-"])
    if not lines:
        return print(f"Nothing to buy for the next {args.days:g} days.")
    print(f"To cover {args.days:g} days, buy at {args.cx}:")
    table(["Item", "Amount", "Ask", "Cost"], lines)
    print(f"Total: {total:,.0f}" + (f" (not for sale there: {', '.join(unpriced)})" if unpriced else ""))


STATUS = {"OPEN": "not accepted yet", "CLOSED": "active", "PARTIALLY_FULFILLED": "active, partly done",
          "DEADLINE_EXCEEDED": "DEADLINE PASSED"}
# Goods and money that change hands. Anything else in a contract makes the total unreliable, so it isn't priced.
PRICED = {"PAYMENT", "PROVISION", "DELIVERY", "PICKUP", "COMEX_PURCHASE_PICKUP", "PROVISION_SHIPMENT", "PICKUP_SHIPMENT",
          "DELIVERY_SHIPMENT", "REPUTATION"}


def contract_value(contract, book, currency):
    """What is still to come and to give, at bid and ask prices: (get, give, reasons it can't be priced)."""
    get, give, problems = 0, 0, set()
    todo = [c for c in contract["conditions"] if c["status"] != "FULFILLED"]
    supplied = any(c["type"] in ("PROVISION", "DELIVERY") for c in contract["conditions"])
    for c in todo:
        mine = c["party"] == contract["party"]
        goods = c["type"] in ("PROVISION", "DELIVERY")
        # Faction logistics contracts ask for materials this way. Between players it is cargo that isn't sold.
        goods = goods or (c["type"] == "PROVISION_SHIPMENT" and mine and contract["partner"].get("countryCode"))
        collected = c["type"] == "COMEX_PURCHASE_PICKUP" and not supplied
        if c["type"] not in PRICED:
            problems.add(c["type"].lower().replace("_", " "))
        elif c["type"] == "PAYMENT" and c.get("amount"):
            if c["amount"]["currency"] != currency:
                problems.add(f"paid in {c['amount']['currency']}")
            elif mine:
                give += c["amount"]["amount"]
            else:
                get += c["amount"]["amount"]
        elif (goods or collected) and c.get("quantity"):
            ticker = c["quantity"]["material"]["ticker"]
            n = c["quantity"]["amount"] - ((c.get("pickedUp") or {}).get("amount") or 0)
            giving = mine and not collected
            price = book.get(ticker, {}).get("Ask" if giving else "Bid")
            if not price:
                problems.add(f"no price for {ticker}")
            elif giving:
                give += n * price
            else:
                get += n * price
    return get, give, problems


def condition_text(c):
    text = c["type"].lower().replace("_", " ")
    if c.get("quantity"):
        text += f" {c['quantity']['amount']:g} {c['quantity']['material']['ticker']}"
    for key in ("amount", "total"):
        if c.get(key):
            text += f" {c[key]['amount']:,.0f} {c[key]['currency']}"
            break
    if c.get("weight"):
        text += f" {c['weight']:,.1f} t, {c.get('volume') or 0:,.1f} m3"
    if c.get("reputationChange"):
        text += f" {c['reputationChange']:+g}"
    if c.get("address"):
        text += f" at {planet(c['address'])}"
    if c.get("destination"):
        text += f" to {planet(c['destination'])}"
    if c["status"] == "FULFILLED":
        return text + " (done)"
    if c.get("deadline"):
        text += time.strftime(", by %b %d %H:%M", time.localtime(c["deadline"]["timestamp"] / 1000))
    elif c.get("deadlineDuration"):
        text += f", within {c['deadlineDuration']['millis'] / DAY_MS:.1f} days"
    return text + (" (LATE)" if c["status"] == "VIOLATED" else "")


def cmd_contracts(args):
    snap = load_snapshot(args.snapshot)
    loaded = snap["loadedAt"].get("contracts")
    if not loaded:
        sys.exit("No contracts in the snapshot. With extension 0.6.0 or later, reload APEX or open CONTS in the game.")
    if loaded < (snap["loadedAt"].get("session") or 0):
        print("Contracts are from an earlier visit and may have changed.\n")
    contracts = sorted(snap["contracts"].values(), key=lambda c: (c["status"] != "OPEN", c["date"]["timestamp"]))
    if not contracts:
        return print("No open or active contracts.")
    book, currency = prices(args.cx), CURRENCY.get(args.cx)
    for c in contracts:
        partner = c["partner"].get("name") or "?"
        code = c["partner"].get("code") or c["partner"].get("countryCode")
        print(f"{c['localId']}  {c.get('name') or ''}  with {partner}{f' ({code})' if code else ''}: {STATUS[c['status']]}")
        if c.get("preamble"):  # other players write this, so keep it to one line of printable text
            print('  Preamble: "' + "".join(x if x.isprintable() else " " for x in " ".join(c["preamble"].split())) + '"')
        for x in sorted(c["conditions"], key=lambda x: x["index"]):
            print(f"  {'You ' if x['party'] == c['party'] else 'They'}  {condition_text(x)}")
        get, give, problems = contract_value(c, book, currency)
        if problems:
            print(f"  Not priced: {', '.join(sorted(problems))}.")
        else:
            print(f"  Still to get {get:,.0f}, still to give {give:,.0f}, difference {get - give:+,.0f} {currency}")
        print()
    print(f"Goods you get are at {args.cx} bid, goods you give at {args.cx} ask. Fuel, travel time and penalties are not included.")


def cmd_value(args):
    snap, book = load_snapshot(args.snapshot), prices(args.cx)
    where = {k: planet(s["address"]) for k, s in snap["sites"].items()}
    where.update({k: planet(w["address"]) + " warehouse" for k, w in snap["warehouses"].items()})
    rows = []
    for store in snap["stores"].values():
        if store["type"] in NOT_YOURS:
            continue
        items = stock([store])
        if items:
            value = sum((book.get(t, {}).get("Bid") or 0) * n for t, n in items.items())
            rows.append((where.get(store["addressableId"]) or store.get("name") or store["type"], value))
    if not rows:
        sys.exit("No stock in the snapshot.")
    rows.sort(key=lambda r: -r[1])
    table(["Where", "Value"], [[n, f"{v:,.0f}"] for n, v in rows])
    print(f"Total: {sum(v for _, v in rows):,.0f} at {args.cx} bid prices, ignoring order depth.")


def pick_base(snap, name):
    sites = [k for k, s in snap["sites"].items() if name.lower() in planet(s["address"]).lower()]
    if len(sites) != 1:
        sys.exit("Pick one base with --base: " + ", ".join(planet(s["address"]) for s in snap["sites"].values()))
    return sites[0]


def fresh(snap, *kinds):
    """Says if any of these were loaded before the game last connected."""
    if any((snap["loadedAt"].get(k) or 0) < (snap["loadedAt"].get("session") or 0) for k in kinds):
        print("This is from an earlier visit and may have changed.\n")


def cmd_ships(args):
    snap, now = load_snapshot(args.snapshot), time.time() * 1000
    if not snap["loadedAt"].get("ships"):
        sys.exit("No ships in the snapshot. With extension 0.8.0 or later, reload APEX or open FLT in the game.")
    fresh(snap, "ships", "flights")
    fuel = lambda x, key: sum(stock([snap["stores"].get(x["ship"].get(key)) or {}]).values())
    rows = []
    for x in sorted(fleet(snap, now), key=lambda x: (x["arrival"] or 0, x["name"])):
        lands = time.strftime("%b %d %H:%M", time.localtime(x["arrival"] / 1000)) if x["arrival"] else "?" if x["flying"] else "-"
        cargo = ", ".join(f"{n:g} {t}" for t, n in stock([x["hold"]]).items()) or "empty"
        rows.append([x["name"], ("to " if x["flying"] else "at ") + planet(x["address"]), lands, cargo,
                     f"{fuel(x, 'idStlFuelStore'):.0f}", f"{fuel(x, 'idFtlFuelStore'):.0f}", f"{x['ship'].get('condition') or 0:.0%}"])
    table(["Ship", "Where", "Lands", "Cargo", "SF", "FF", "Condition"], rows)


def cmd_orders(args):
    snap = load_snapshot(args.snapshot)
    if not snap["loadedAt"].get("orders"):
        sys.exit("No exchange orders in the snapshot. With extension 0.8.0 or later, open CXOS in the game.")
    fresh(snap, "orders")
    if not snap["orders"]:
        return print("No open orders.")
    books = {(r["MaterialTicker"], r["ExchangeCode"]): r for r in fio("/exchange/all", 600)}
    rows, tied = [], defaultdict(float)
    for x in sorted(snap["orders"].values(), key=lambda x: (x["exchange"], x["type"], x["ticker"])):
        buying, limit = x["type"] == "BUYING", x["limit"]["amount"]
        best = books.get((x["ticker"], x["exchange"]), {}).get("Bid" if buying else "Ask")
        if buying:
            tied[x["limit"]["currency"]] += x["amount"] * limit
        ahead = best and (best > limit if buying else best < limit)
        rows.append([x["exchange"], "buy" if buying else "sell", x["ticker"], f"{x['initialAmount'] - x['amount']:g} of {x['initialAmount']:g}",
                     f"{limit:,.2f}", f"{best:,.2f}" if best else "-", "beaten" if ahead else "best"])
    table(["Exchange", "Side", "Item", "Done", "Your price", "Best price", "Standing"], rows)
    if tied:
        print("\nTied up in buy orders: " + ", ".join(f"{n:,.0f} {c}" for c, n in tied.items()))
    print("\nBest prices are from FIO and can lag. \"best\" can still be behind earlier orders at the same price.")


def cmd_trip(args):
    snap, currency = load_snapshot(args.snapshot), CURRENCY.get(args.cx)
    site_id, loaded = pick_base(snap, args.base), snap["loadedAt"]
    site = snap["sites"][site_id]
    if any(site_id not in loaded[k] for k in ("production", "workforces")):
        sys.exit("No production or workforce data for that base. Open its BS tile in the game first.")
    if old_production(snap, site_id):
        # Building since then makes the plan wrong, not just less exact: it would count too few buildings and jobs.
        built = Counter(p["module"]["reactorName"] for p in site["platforms"])
        if any(built[x["type"]] != x["capacity"] for x in snap["production"].values() if x["siteId"] == site_id):
            sys.exit("You have built since the production data was saved. Open this base's BS tile in the game, then try again.")
        print("Production data is from an earlier visit. Open this base's BS tile in the game for a better plan.\n")
    budget = args.budget
    if budget is None:
        budget = snap.get("cash", {}).get(currency)
        if budget is None:
            sys.exit(f"No {currency} balance in the snapshot. Pass --budget, or open FINLA in the game with extension 0.7.0.")
        if (loaded.get("cash") or 0) < (loaded.get("session") or 0):
            print("Your cash balance is from an earlier visit and may have changed.\n")
    now = time.time() * 1000
    ships = [x for x in fleet(snap, now) if x["hold"] and args.ship.lower() in x["name"].lower()]
    if args.ship and not ships:
        sys.exit(f"No ship matching {args.ship}. Yours: {', '.join(x['name'] for x in fleet(snap, now)) or 'none in the snapshot'}")
    # The ship already at the exchange or on its way there, or else the largest one.
    there = lambda x: place_id(x["address"]) == STATIONS.get(args.cx)
    ship = max(ships, key=lambda x: (there(x), x["hold"]["weightCapacity"]), default=None)
    holds = [ship["hold"]] if ship else [s for s in snap["stores"].values() if s["type"] == "SHIP_STORE"]
    hold = max(holds, key=lambda s: s["weightCapacity"], default=None)
    if not args.cargo and not hold:
        sys.exit("No ship in the snapshot. Pass --cargo.")
    max_t, max_m3 = (args.cargo, args.cargo) if args.cargo else (hold["weightCapacity"], hold["volumeCapacity"])
    arrive, basis = args.arrive, "as you set"
    if arrive is None:
        arrive, basis = 2, "a guess: set it with --arrive"
        flight = ship and ship["flying"] and there(ship) and ship["flight"]
        if flight and place_id(flight["origin"]) == place_id(site["address"]):
            out = flight["arrival"]["timestamp"] - flight["departure"]["timestamp"]
            arrive, basis = (flight["arrival"]["timestamp"] - now + out) / DAY_MS, "if the way back takes as long as the way there"
    if ship:
        where = f"{'on its way to' if ship['flying'] else 'at'} {planet(ship['address'])}"
        print(f"Ship: {ship['name']}, {where}\n")

    all_buildings = {b["Ticker"]: b for b in fio("/building/allbuildings", 86400)}
    needs = fio("/global/workforceneeds", 86400)
    sizes = {m["Ticker"]: (m["Weight"], m["Volume"]) for m in fio("/material/allmaterials", 86400)}
    model = base_model(snap, site_id, all_buildings, needs)
    if not model["kinds"]:
        sys.exit("Nothing is queued at that base, so there is nothing to plan from.")
    materials = {}
    for t in [*model["kinds"], *HOUSING.values()]:
        materials[t] = {"area": all_buildings[t]["AreaCost"], "cost": materials_of(all_buildings[t])}

    # Order books, so a large purchase is priced at what it would really cost.
    goods = {g for k in model["kinds"].values() for g in k["rates"]}
    goods |= {g for level in LEVELS if any(level in k["jobs"] for k in model["kinds"].values()) for g in model["needs"][level]}
    goods |= {g for t in model["kinds"] for g in materials[t]["cost"]}
    goods |= {g for level, t in HOUSING.items() if any(level in k["jobs"] for k in model["kinds"].values()) for g in materials[t]["cost"]}
    with ThreadPoolExecutor(6) as pool:
        books = dict(zip(sorted(goods), pool.map(lambda g: fio(f"/exchange/{g}.{args.cx}", 600), sorted(goods))))
    bid = lambda g: books[g]["Bid"] or 0
    ask = lambda g: buy_price(books, g) or 0
    upkeeps, _ = upkeep([all_buildings[t] for t in model["kinds"]], needs, books)
    repairs = {t: x[1] for t, x in upkeeps.items()}

    arrival = now + arrive * DAY_MS
    deliveries = incoming(snap, site_id, now)
    _, have, _ = base_stock(snap, site_id, arrival, deliveries)
    for at, cargo in deliveries:
        if arrival < at <= arrival + args.days * DAY_MS:
            for g, n in cargo.items():
                have[g] += n

    def shop(extra, days):
        """The shopping list for adding `extra`: its rows, cost, size, and profit per day afterwards."""
        profit, net, staffed = base_day(model, extra, bid, ask, repairs)
        build = defaultdict(float)
        for t, n in extra.items():
            for g, amount in materials[t]["cost"].items():
                build[g] += n * amount
        rows, cost, extra_cost, missing = [], 0, 0, []
        for g in sorted(goods):
            use = max(0, -net[g]) * days
            n = math.ceil(round(use + build[g] - have[g], 6))
            if n <= 0:
                continue
            price = purchase(books[g]["SellingOrders"], n)
            if not price:
                missing.append(g)
                continue
            rows.append((g, n, price[1], price[0], build[g] > 0))
            cost += price[0]
            extra_cost += price[0] if build[g] else 0
        return {"extra": extra, "rows": rows, "cost": cost, "build_cost": extra_cost, "missing": missing, "profit": profit,
                "staffed": staffed, "net": net, "t": sum(sizes[r[0]][0] * r[1] for r in rows), "m3": sum(sizes[r[0]][1] * r[1] for r in rows)}

    fits = lambda x: x["cost"] <= budget and x["t"] <= max_t and x["m3"] <= max_m3
    days, basic = args.days, shop({}, args.days)
    while not fits(basic) and days > 0.5:
        days -= 0.5
        basic = shop({}, days)
    if days < args.days:
        print(f"Supplies for {args.days:g} days don't fit your budget or ship, so this covers {days:g} days and no buildings.\n")
    options = [basic]
    if days == args.days and not args.no_build:
        options += [x for x in (shop(e, days) for e in trip_options(model, materials) if e)
                    if fits(x) and not set(x["missing"]) - set(basic["missing"])]
    gain = lambda x: x["profit"] - basic["profit"]
    score = lambda x: gain(x) - (x["cost"] - basic["cost"]) / PAYBACK_DAYS
    best = max(options, key=score)
    name = lambda x: ", ".join(f"+{n} {t}" for t, n in x["extra"].items()) or "supplies only"

    print(f"{planet(site['address'])}, buying at {args.cx} with {budget:,.0f} {currency}: {name(best)}\n")
    if best["rows"]:
        table(["Item", "Buy", "Pay up to", "Cost", "For"],
              [[g, n, f"{top:,.2f}", f"{cost:,.0f}", "buildings" if build else "supplies"]
               for g, n, top, cost, build in sorted(best["rows"], key=lambda r: (not r[4], -r[3]))])
    print(f"\nTotal {best['cost']:,.0f} {currency}, leaving {budget - best['cost']:,.0f}. "
          f"Cargo {best['t']:.0f} of {max_t:g} t, {best['m3']:.0f} of {max_m3:g} m3.")
    listed = {r[0] for r in best["rows"]}
    already = [f"{x['amount']:g} {x['ticker']} at {x['limit']['amount']:,.2f}" for x in snap.get("orders", {}).values()
               if x["type"] == "BUYING" and x["exchange"] == args.cx and x["ticker"] in listed]
    if already:
        print(f"You already have open buy orders there, not subtracted above: {', '.join(already)}.")
    if best["missing"]:
        print(f"Not enough for sale there: {', '.join(best['missing'])}.")
    print(f"Jobs filled: {best['staffed']:.0%}. Profit {best['profit']:,.0f} a day when supplied"
          + (f", {gain(best):+,.0f} from the new buildings." if best["extra"] else "."))
    short = [f"{g} {-best['net'][g]:.1f}" for g in sorted(goods) if best["net"][g] < 0 and any(k["rates"].get(g, 0) > 0 for k in model["kinds"].values())]
    if short:
        print(f"The base would make too little of these, so the rest is bought (per day): {', '.join(short)}.")
    # The best option for each smaller or different set of production buildings, for comparison.
    others, seen = [], {tuple(best["extra"].get(t, 0) for t in model["kinds"])}
    for x in sorted(options, key=score, reverse=True):
        key = tuple(x["extra"].get(t, 0) for t in model["kinds"])
        if key not in seen and len(others) < 4:
            seen.add(key)
            others.append(x)
    if others:
        print("\nOther options that fit:")
        payback = lambda x: f"{(x['cost'] - basic['cost']) / gain(x):.0f}" if x["extra"] and gain(x) > 0 else "-"
        table(["Buildings", "Total cost", "Extra/day", "Pays back (days)"],
              [[name(x), f"{x['cost']:,.0f}", f"{gain(x):,.0f}", payback(x)] for x in [best] * bool(best["extra"]) + others])
    info = fio(f"/planet/{next(x['entity']['naturalId'] for x in site['address']['lines'] if x['type'] == 'PLANET')}", 86400)
    if not (info["Surface"] and 0.25 <= info["Pressure"] <= 2 and 0.25 <= info["Gravity"] <= 2.5 and -25 <= info["Temperature"] <= 75):
        print("\nThis planet needs extra building materials that are NOT in the list. Check the BRA or BUI screen before buying.")
    print(f"\nAssumes the goods reach the base in {arrive:.1f} days ({basis}), then {days:g} days of supplies, and that new buildings run what you queue now."
          "\nLeaves out fees, fuel and the time new workers take to move in. FIO prices can lag.")


def cmd_price(args):
    rows, goods = fio("/exchange/all", 600), [g.upper() for g in args.goods]
    unknown = set(goods) - {r["MaterialTicker"] for r in rows}
    if unknown:
        sys.exit(f"Unknown material: {', '.join(sorted(unknown))}")
    show = lambda n: f"{n:,.2f}" if n else "-"
    table(["Item", "Exchange", "Currency", "Sells at (ask)", "Buys at (bid)", "Average", "For sale", "Wanted"],
          [[r["MaterialTicker"], r["ExchangeCode"], CURRENCY.get(r["ExchangeCode"], "?"), show(r["Ask"]), show(r["Bid"]),
            show(r["PriceAverage"]), f"{r['Supply'] or 0:,.0f}", f"{r['Demand'] or 0:,.0f}"]
           for r in sorted(rows, key=lambda r: (goods.index(r["MaterialTicker"]) if r["MaterialTicker"] in goods else -1, r["ExchangeCode"]))
           if r["MaterialTicker"] in goods])
    print("\nFrom FIO, which can lag.")


def cmd_sell(args):
    snap, now = load_snapshot(args.snapshot), time.time() * 1000
    sites = [k for k in snap["sites"] if k in snap["loadedAt"]["workforces"] or k in snap["loadedAt"]["production"]]
    if not sites:
        sys.exit("No base data in the snapshot. Open your BS tiles in the game first.")
    for k in sites:
        if old_production(snap, k):
            print(f"Production data for {planet(snap['sites'][k]['address'])} is from an earlier visit, so its output isn't counted. Open its BS tile.\n")
    goods = [g.upper() for g in args.goods] or sorted(made_to_sell(snap))
    if not goods:
        sys.exit("Your bases aren't making anything to sell. Name the goods, for example: prun.py sell AL")
    rows = fio("/exchange/all", 600)
    unknown = set(goods) - {r["MaterialTicker"] for r in rows}
    if unknown:
        sys.exit(f"Unknown material: {', '.join(sorted(unknown))}")

    # Goods anywhere you could sell from. Those already in sell orders are left out.
    elsewhere = stock(s for s in snap["stores"].values() if s["addressableId"] not in snap["sites"] and s["type"] not in NOT_YOURS)
    have, later = defaultdict(float, elsewhere), defaultdict(float, elsewhere)
    for k in sites:
        # Inputs on the way keep production going, but `elsewhere` already counts cargo you could sell.
        landing = [(at, {g: n for g, n in cargo.items() if g not in goods}) for at, cargo in incoming(snap, k, now)]
        for total, when in ((have, now), (later, now + args.days * DAY_MS)):
            for g, n in base_stock(snap, k, when, landing)[1].items():
                total[g] += n
    codes = sorted(CURRENCY)
    homes = [place_id(snap["sites"][k]["address"]) for k in sites]
    with ThreadPoolExecutor(6) as pool:
        books = dict(zip([(g, cx) for g in goods for cx in codes],
                         pool.map(lambda x: fio(f"/exchange/{x[0]}.{x[1]}", 600), [(g, cx) for g in goods for cx in codes])))
        jumps = dict(zip(codes, pool.map(lambda cx: min(fio(f"/systemstars/jumpcount/{h}/{STATIONS[cx]}", 7 * 86400) for h in homes), codes)))
    codes.sort(key=lambda cx: jumps[cx])
    near, currency = codes[0], CURRENCY[codes[0]]
    rates = currency_rates(currency)
    sizes = {m["Ticker"]: (m["Weight"], m["Volume"]) for m in fio("/material/allmaterials", 86400)}
    hold = max((s for s in snap["stores"].values() if s["type"] == "SHIP_STORE"), key=lambda s: s["weightCapacity"], default=None)

    for g in goods:
        amounts = [math.floor(have[g] + 1e-6), math.floor(later[g] + 1e-6)]
        print(f"{g}: {amounts[0]:,} now (est.), {amounts[1]:,} in {args.days:g} days")
        amounts = [n for n in dict.fromkeys(amounts) if n > 0]
        if not amounts:
            print("  Nothing to sell.\n")
            continue
        income = {cx: [sale(books[g, cx]["BuyingOrders"], n) for n in amounts] for cx in codes}
        value = lambda cx: income[cx][-1][0] * rates.get(CURRENCY[cx], 1)
        out = []
        for cx in codes:
            row = [cx, jumps[cx]]
            for n, (total, sold) in zip(amounts, income[cx]):
                money = total * rates.get(CURRENCY[cx], 1)
                row += [f"{money:,.0f}" + (f" (only {sold:,.0f})" if sold < n else "") if sold else "no buyers",
                        f"{total / sold:,.2f} {CURRENCY[cx]}" if sold else "-"]
            out.append(row)
        table(["Exchange", "Jumps"] + [x for n in amounts for x in (f"Sell {n:,} ({currency})", "Average price")], out)
        best = max(codes, key=value)
        if not value(best):
            print("Nobody is buying this right now.")
        elif best == near:
            print(f"Most income: {near}, which is also the closest.")
        else:
            print(f"Most income for {amounts[-1]:,}: {best}, {value(best) - value(near):+,.0f} {currency} against {near} for {jumps[best] - jumps[near]} more jumps each way.")
        if hold:
            loads = max(amounts[-1] * sizes[g][0] / hold["weightCapacity"], amounts[-1] * sizes[g][1] / hold["volumeCapacity"])
            if loads > 1:
                print(f"{amounts[-1]:,} {g} takes {math.ceil(loads)} trips with your largest ship.")
        print()
    print(f"Income is from selling straight into today's buy orders, shown in {currency} at recent exchange rates."
          "\nLeaves out fuel, travel time and fees. A sell order at a higher price can earn more, but may wait. FIO prices can lag."
          "\nFuture amounts count only supplies you already have or have on the way, so production stops when those run out.")


def cmd_haul(args):
    snap, now = load_snapshot(args.snapshot), time.time() * 1000
    site_id = pick_base(snap, args.base)
    home, name = place_id(snap["sites"][site_id]["address"]), planet(snap["sites"][site_id]["address"])
    if site_id not in snap["loadedAt"]["production"] or old_production(snap, site_id):
        print("Production data for this base is missing or from an earlier visit, so its output isn't counted. Open its BS tile.\n")
    everything = {r["MaterialTicker"] for r in fio("/exchange/all", 600)}
    goods = [g.upper() for g in args.goods] or sorted(g for g, sites in made_to_sell(snap).items() if site_id in sites)
    if not goods:
        sys.exit("This base isn't making anything to sell. Name the goods, for example: prun.py haul AL")
    if set(goods) - everything:
        sys.exit(f"Unknown material: {', '.join(sorted(set(goods) - everything))}")
    ships = [x for x in fleet(snap, now) if x["hold"] and args.ship.lower() in x["name"].lower()]
    if not ships:
        sys.exit("No such ship in the snapshot. Reload APEX or open FLT in the game, or check --ship.")
    ship = max(ships, key=lambda x: (place_id(x["address"]) == home, x["hold"]["weightCapacity"]))
    hold, sizes = ship["hold"], {m["Ticker"]: (m["Weight"], m["Volume"]) for m in fio("/material/allmaterials", 86400)}
    tank = lambda key: snap["stores"].get(ship["ship"].get(key)) or {}
    sf = args.sf if args.sf is not None else stock([tank("idStlFuelStore")])["SF"]
    ff_tank = tank("idFtlFuelStore").get("weightCapacity", math.inf) / sizes["FF"][0]
    stl, ftl = args.stl / 100, args.ftl / 100

    # Distances: from the base to each exchange, and from each exchange to the closest one.
    route = lambda a, b: [x["Distance"] / MAP_UNITS_PER_PARSEC for x in fio(f"/systemstars/jumproute/{a}/{b}", 7 * 86400)]
    with ThreadPoolExecutor(6) as pool:
        there = dict(zip(CURRENCY, pool.map(lambda cx: route(home, STATIONS[cx]), CURRENCY)))
        near = min(CURRENCY, key=lambda cx: len(there[cx]))
        back = dict(zip(CURRENCY, pool.map(lambda cx: route(STATIONS[cx], STATIONS[near]) if cx != near else [], CURRENCY)))
    currency = CURRENCY[near]
    planet_info = fio(f"/planet/{home}", 7 * 86400)
    rates = currency_rates(currency)
    far = [cx for cx in sorted(CURRENCY, key=lambda cx: len(there[cx])) if cx != near and CURRENCY[cx] in rates]
    books = {cx: prices(cx) for cx in [near] + far}

    # Goods worth bringing back, by best price only. The order books then decide how many.
    ideas = {}
    for cx in far:
        margin = {g: books[near][g]["Bid"] / (x["Ask"] * rates[CURRENCY[cx]]) - 1 for g, x in books[cx].items()
                  if x["Ask"] and books[near].get(g, {}).get("Bid") and g in sizes}
        ideas[cx] = [g for g in sorted(margin, key=lambda g: -margin[g])[:12] if margin[g] >= MIN_MARGIN]
    wanted = sorted({(g, cx) for g in goods for cx in [near] + far} | {(g, x) for cx in far for g in ideas[cx] for x in (cx, near)})
    with ThreadPoolExecutor(6) as pool:
        full = dict(zip(wanted, pool.map(lambda x: fio(f"/exchange/{x[0]}.{x[1]}", 600), wanted)))

    # Load what sells best per tonne at the closest exchange first.
    landing = [(at, {g: n for g, n in cargo.items() if g not in goods}) for at, cargo in incoming(snap, site_id, now)]
    have = base_stock(snap, site_id, now + args.days * DAY_MS, landing)[1]
    cargo, t, m3 = {}, hold["weightCapacity"], hold["volumeCapacity"]
    for g in sorted(goods, key=lambda g: -(books[near].get(g, {}).get("Bid") or 0) / sizes[g][0]):
        n = math.floor(min(have[g], t / sizes[g][0], m3 / sizes[g][1]) + 1e-6)
        if n > 0:
            cargo[g], t, m3 = n, t - n * sizes[g][0], m3 - n * sizes[g][1]
    if not cargo:
        sys.exit(f"{name} will have no {', '.join(goods)} to sell in {args.days:g} days.")

    fuel_price = [buy_price(books[near], "SF") or 0, buy_price(books[near], "FF") or 0]

    def fly(legs):
        """(fuel cost, hours until the last leg starts, whether the tanks are big enough for each leg)."""
        # On long legs, use the highest reactor setting up to `ftl` that one tank allows.
        reach = lambda x: min(ftl, ff_tank / (sum(x) * FF_PER_PARSEC)) if x else ftl
        used = [flight(sum(x), len(x), sf, stl, reach(x), start, end) for x, start, end in legs]
        return (sum(x["sf"] * fuel_price[0] + x["ff"] * fuel_price[1] for x in used), sum(x["hours"] for x in used[:-1]),
                all(x["ff"] <= ff_tank + 1e-6 and x["sf"] <= sf for x in used))

    income = lambda cx: sum(sale(full[g, cx]["BuyingOrders"], n)[0] for g, n in cargo.items()) * rates[CURRENCY[cx]]
    way_home = (there[near], None, planet_info)
    local, short = income(near), fly([(there[near], planet_info, None), way_home])
    plans = []
    for cx in far:
        money, rate = income(cx), rates[CURRENCY[cx]]
        goods_back = return_goods({g: full[g, cx]["SellingOrders"] for g in ideas[cx]}, {g: full[g, near]["BuyingOrders"] for g in ideas[cx]},
                                  1 / rate, money / rate, hold["weightCapacity"], hold["volumeCapacity"], sizes)
        # A handful of units isn't worth the clicks.
        goods_back = {g: x for g, x in goods_back.items() if x[3] - x[1] * rate >= 500}
        gain = sum(x[3] - x[1] * rate for x in goods_back.values())
        # Only PRO players can trade currencies, so foreign cash that isn't spent there doesn't count as profit.
        left = money / rate - sum(x[1] for x in goods_back.values()) if CURRENCY[cx] != currency else 0
        trip = fly([(there[cx], planet_info, None), (back[cx], None, None), way_home])
        extra = trip[0] - short[0]
        wait = (trip[1] - short[1]) / 24 * local / args.payback if args.payback else 0
        total = money - local + gain - left * rate
        plans.append({"cx": cx, "sales": money - local, "gain": gain, "back": goods_back, "left": left, "fuel": extra, "hours": trip[1], "wait": wait,
                      "fits": trip[2], "profit": total - extra - wait, "sold": money > 0})

    print(f"From {name} with {', '.join(f'{n:,} {g}' for g, n in cargo.items())}"
          f"{f' in {args.days:g} days' if args.days else ''}, on {ship['name']}.")
    print(f"Selling at {near} and flying back: {local:,.0f} {currency}, minus {short[0]:,.0f} for fuel. You have the money in {short[1]:.0f} hours.\n")
    print(f"Compared with that, in {currency}, for {name} > exchange > {near} > {name}:")
    table(["Exchange", f"Hours to {near}", "Better sale", "Goods brought back", "Extra fuel", "Cost of waiting", "Unspent there", "Extra profit"],
          [[x["cx"], f"{x['hours']:.0f}", f"{x['sales']:,.0f}", f"{x['gain']:,.0f}", f"{x['fuel']:,.0f}", f"{x['wait']:,.0f}" if args.payback else "-",
            f"{x['left']:,.0f} {CURRENCY[x['cx']]}" if x["left"] >= 1 else "-",
            ("no buyers" if not x["sold"] else f"{x['profit']:,.0f}" if x["fits"] else "not enough fuel aboard")] for x in plans])
    if any(x["left"] >= 1 for x in plans):
        print(f"\nExtra profit counts only the {currency} you bring home, not the unspent money. Changing that into {currency} on FX needs a PRO licence.")
    good = [x for x in plans if x["fits"] and x["sold"] and x["profit"] > 0]
    if good:
        best = max(good, key=lambda x: x["profit"])
        cx = best["cx"]
        print(f"\nBest: sell at {cx}" + (f", then buy these there and sell them at {near}:" if best["back"] else ", then fly home."))
        if best["back"]:
            table(["Item", "Buy", f"Pay up to ({CURRENCY[cx]})", f"Sell for at least ({currency})", f"Profit ({currency})"],
                  [[g, f"{x[0]:,}", f"{x[2]:,.2f}", f"{x[4]:,.2f}", f"{x[3] - x[1] * rates[CURRENCY[cx]]:,.0f}"]
                   for g, x in sorted(best["back"].items(), key=lambda i: i[1][1] * rates[CURRENCY[cx]] - i[1][3])])
    else:
        print(f"\nBest: sell at {near}. Nothing further away clearly pays for the extra fuel{' and time' if args.payback else ''}.")
    if args.payback:
        print(f"\nCost of waiting: what the money would earn meanwhile in buildings that pay back in {args.payback:g} days. Not building? Use --payback 0.")
    print(f"\nFuel and time are estimates for a standard starter ship, from formulas worked out by players and a few SFC previews, with {sf:,.0f} SF aboard for each flight"
          f" and the sliders at {args.stl:g}% STL and {100 * max(ftl, MIN_REACTOR):.0f}% reactor, or less where the FF tank is too small.\nDistances change with the orbits, so check both in SFC before you go."
          "\nPrices are FIO's order books now. They can lag and will move while you fly. Leaves out gateways, ship wear and time spent at exchanges.")


def cmd_profit(args):
    snap, book, currency = load_snapshot(args.snapshot), prices(args.cx), CURRENCY[args.cx]
    history = {}

    def keep(entry):
        if entry:
            day = time.strftime("%Y-%m-%d", time.localtime(entry["at"] / 1000))
            if entry["at"] >= history.get(day, entry)["at"]:
                history[day] = entry

    saved = json.loads(HISTORY.read_text("utf-8")) if HISTORY.exists() and not args.snapshot else {}
    for days in [saved] + [s.get("history") or {} for _, s in ([("", snap)] if args.snapshot else local_snapshots())]:
        for entry in days.values():
            keep(entry)
    keep(summary(snap))
    if not history:
        sys.exit("No cash balance in the snapshot, so there is nothing to track. Open FINLA in the game with extension 0.7.0 or later.")
    if not args.snapshot:
        HISTORY.parent.mkdir(exist_ok=True)
        temp = HISTORY.with_suffix(".part")
        temp.write_text(json.dumps(history), "utf-8")
        temp.replace(HISTORY)

    rates, unpriced = currency_rates(currency), set()
    buildings = {b["Ticker"]: materials_of(b) for b in fio("/building/allbuildings", 86400)}

    def value(goods):
        total = 0
        for g, n in goods.items():
            price = book.get(g, {}).get("Bid") or book.get(g, {}).get("PriceAverage")
            if not price:
                unpriced.add(g)
            total += n * (price or 0)
        return total

    days = [history[k] for k in sorted(history)]
    days = [x for x in days if x["at"] >= days[-1]["at"] - args.days * DAY_MS]
    rows, totals = [], []
    for x in days:
        parts = [sum(n * rates.get(c, 0) for c, n in x["cash"].items()), value(x["goods"]),
                 sum(n * value(buildings.get(t, {})) for t, n in x["buildings"].items())]
        totals.append(sum(parts))
        gap = (x["at"] - days[len(totals) - 2]["at"]) / DAY_MS if len(totals) > 1 else 0
        rows.append([time.strftime("%b %d %H:%M", time.localtime(x["at"] / 1000)) + ("" if x["orders"] else " *"),
                     *(f"{n:,.0f}" for n in parts), f"{totals[-1]:,.0f}", f"{(totals[-1] - totals[-2]) / gap:,.0f}" if gap > 0.2 else "-"])
    print(f"What you own, in {currency}, all at today's {args.cx} prices:")
    table(["Day", "Cash", "Goods", "Buildings", "Total", "Earned per day"], rows)
    if not all(x["orders"] for x in days):
        print("* Exchange orders weren't loaded that day, so goods in sell orders may be missing. Keep CXOS on your data screen.")
    if unpriced:
        print(f"No {args.cx} price, counted as 0: {', '.join(sorted(unpriced))}.")

    span = (days[-1]["at"] - days[0]["at"]) / DAY_MS
    print()
    if span > 0.2:
        print(f"Really earned: {(totals[-1] - totals[0]) / span:,.0f} {currency} a day over {span:.1f} days.")
    else:
        print("Tracking has just started. Run this again tomorrow for the first result.")
    ready = [k for k in snap["sites"] if k in snap["loadedAt"]["production"] and k in snap["loadedAt"]["workforces"]]
    if ready:
        costs, _ = upkeep(fio("/building/allbuildings", 86400), fio("/global/workforceneeds", 86400), book)
        by_ticker = {b["Ticker"]: b for b in fio("/building/allbuildings", 86400)}
        estimate = sum(base_day(base_model(snap, k, by_ticker, fio("/global/workforceneeds", 86400)), {},
                                lambda g: book.get(g, {}).get("Bid") or 0, lambda g: buy_price(book, g) or 0,
                                {t: x[1] for t, x in costs.items()})[0] for k in ready)
        print(f"Estimate:      {estimate:,.0f} {currency} a day, if your bases as they are now never run out or stop.")
    print("\nCounts cash, goods and building materials, so trading and contracts are included. Leaves out wear on buildings and ships."
          "\nPrices are today's for every day, so price changes alone don't show up as earnings.")


def percent(text):
    n = float(text)
    if not 0 < n <= 100:
        raise argparse.ArgumentTypeError("must be above 0 and at most 100")
    return n


def payback_days(text):
    n = float(text)
    if not 0 <= n < math.inf:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return n


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, fn in (("recipes", cmd_recipes), ("burn", cmd_burn), ("value", cmd_value), ("contracts", cmd_contracts),
                     ("trip", cmd_trip), ("profit", cmd_profit)):
        s = sub.add_parser(name)
        s.set_defaults(fn=fn)
        s.add_argument("--cx", default="CI1", type=str.upper, help="exchange code (default CI1)")
        if name == "profit":
            s.add_argument("--days", type=float, default=14, help="how far back to look (default 14)")
        if name == "recipes":
            s.add_argument("--building", type=str.upper)
            s.add_argument("--top", type=int, default=20)
        else:
            s.add_argument("--snapshot", help="default: newest prun-snapshot*.json in Downloads or snapshots/")
        if name in ("burn", "trip"):
            s.add_argument("--days", type=float, default=7, help="days of supplies to cover (default 7)")
        if name == "trip":
            s.add_argument("--budget", type=float, help="what you can spend (default: your cash in that currency)")
            s.add_argument("--arrive", type=float, help="days until the goods reach your base (default: from the ship's flight, else 2)")
            s.add_argument("--ship", default="", help="part of the ship's name (default: the one at or flying to the exchange)")
            s.add_argument("--cargo", type=float, help="cargo limit in t and m3 (default: your largest ship)")
            s.add_argument("--base", default="", help="part of the planet's name, if you have several bases")
            s.add_argument("--no-build", action="store_true", help="supplies only")
        if name == "burn":
            s.add_argument("--as-saved", action="store_true", help="use stock as saved, without estimating it for now")
    for name, fn in (("ships", cmd_ships), ("orders", cmd_orders)):
        s = sub.add_parser(name)
        s.set_defaults(fn=fn)
        s.add_argument("--snapshot", help="default: newest prun-snapshot*.json in Downloads or snapshots/")
    s = sub.add_parser("price")
    s.set_defaults(fn=cmd_price)
    s.add_argument("goods", nargs="+", help="tickers")
    s = sub.add_parser("sell")
    s.set_defaults(fn=cmd_sell)
    s.add_argument("goods", nargs="*", help="tickers (default: what your bases make and don't use)")
    s.add_argument("--days", type=float, default=7, help="also count what you make in this many days (default 7)")
    s.add_argument("--snapshot", help="default: newest prun-snapshot*.json in Downloads or snapshots/")
    s = sub.add_parser("haul")
    s.set_defaults(fn=cmd_haul)
    s.add_argument("goods", nargs="*", help="tickers (default: what the base makes and no base uses)")
    s.add_argument("--days", type=float, default=3, help="leave in this many days, with what the base has by then (default 3)")
    s.add_argument("--base", default="", help="part of the planet's name, if you have several bases")
    s.add_argument("--ship", default="", help="part of the ship's name (default: the largest one at the base)")
    s.add_argument("--sf", type=float, help="SF aboard at take-off (default: what is in the tank)")
    s.add_argument("--stl", type=percent, default=5, help="STL fuel slider in percent (default 5)")
    s.add_argument("--ftl", type=percent, default=65, help="reactor slider in percent (default 65)")
    s.add_argument("--payback", type=payback_days, default=20, help="days a new building takes to earn back its cost, to price the wait for your money (default 20, 0 = don't)")
    s.add_argument("--snapshot", help="default: newest prun-snapshot*.json in Downloads or snapshots/")
    sub.add_parser("cloud").set_defaults(fn=cmd_cloud)
    sub.add_parser("plans").set_defaults(fn=cmd_plans)
    args = p.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()

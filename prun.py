#!/usr/bin/env python3
"""Prosperous Universe helper: public prices from FIO, your bases from the PrUn Local extension.

  prun.py recipes [--cx CI1] [--building FP] [--top 20]   most profitable recipes
  prun.py burn    [--cx CI1] [--days 7]                   days of supplies left + shopping list
  prun.py value   [--cx CI1]                              what your stock would sell for
  prun.py contracts [--cx CI1]                            open and active contracts, priced
  prun.py cloud                                           set up reading snapshots from your own S3 bucket
  prun.py plans                                           sync your notes in plans/ with that bucket

Needs Python 3.9+, no packages. This script never uploads your snapshot.
"""
import argparse
import getpass
import hashlib
import hmac
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

FIO = "https://rest.fnar.net"
CACHE = Path(__file__).resolve().parent / ".cache"
SNAPSHOTS = [Path.home() / "Downloads", Path(__file__).resolve().parent / "snapshots"]
CLOUD = Path(__file__).resolve().parent / "cloud.json"  # bucket and key, from `prun.py cloud`; never commit it
CLOUD_OBJECT = "prun-snapshot.json"
PLANS = Path(__file__).resolve().parent / "plans"  # private notes, also kept under plans/ in the bucket; never commit them
DAY_MS = 86_400_000
REPAIR_DAYS = 90  # assumed time between repairs; cost per day barely depends on it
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
    file.write_text(json.dumps(data), "utf-8")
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


def load_snapshot(path):
    """The given file, or the snapshot with the newest game data from this computer and the user's bucket."""
    if path:
        found = [(Path(path).name, json.loads(Path(path).read_text("utf-8")))]
    else:
        found = []
        for file in (f for folder in SNAPSHOTS for f in folder.glob("prun-snapshot*.json")):
            try:
                found.append((file.name, json.loads(file.read_text("utf-8"))))
            except (OSError, ValueError):
                print(f"Warning: skipped unreadable {file}.", file=sys.stderr)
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
        built = [(m["CommodityTicker"], m["Amount"]) for m in b["BuildingCosts"]]
        built.append(("MCG", MCG_PER_AREA * b["AreaCost"]))
        lost = [(t, n - n * (180 - REPAIR_DAYS) // 180) for t, n in built]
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


def project(lines, workers, have, start, now):
    """Estimate stock at `now` from stock at `start` (ms) by playing the production queues forward.

    An order takes its inputs when it starts and delivers when it ends. A recurring order goes back to the end
    of the queue. Assumes the first queued order waits for its inputs. Knows nothing about deliveries, trades,
    new orders or a full store. `workers` is {ticker: use per day}.
    """
    have = defaultdict(float, have)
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
        end = min([now] + [e for line in state for e, _ in line["running"]])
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


def base_burn(snap, site_id, now=None):
    """Net use per day and stock, by ticker. Same method as Refined PrUn's XIT BURN.

    With `now` (ms), stock is estimated for that time. Returns (net users, {ticker: (saved, now)} for goods made).
    """
    net = defaultdict(float)
    workers = defaultdict(float)
    made = set()
    have = stock(s for s in snap["stores"].values() if s["addressableId"] == site_id)
    lines = [x for x in snap["production"].values() if x["siteId"] == site_id]
    recurring = any(o.get("recurring") for x in snap["production"].values() for o in x["orders"])
    for line in lines:
        # The queue shows what the line will keep doing; if it is empty, use what is running now.
        orders = [o for o in line["orders"] if not o.get("started") and (o.get("recurring") or not recurring)]
        orders = orders or [o for o in line["orders"] if o.get("started") and not o.get("halted")]
        orders = [o for o in orders if (o.get("duration") or {}).get("millis")]
        days = sum(o["duration"]["millis"] for o in orders) / DAY_MS
        for o in orders:
            for x in o["inputs"]:
                net[x["material"]["ticker"]] -= x["amount"] * line["capacity"] / days
            for x in o["outputs"]:
                net[x["material"]["ticker"]] += x["amount"] * line["capacity"] / days
                made.add(x["material"]["ticker"])
    for tier in snap["workforces"].get(site_id, []):
        if tier["population"] <= 1 or tier["capacity"] == 0:
            continue
        for need in tier["needs"]:
            ticker = need["material"]["ticker"]
            net[ticker] -= need["unitsPerInterval"]
            workers[ticker] += need["unitsPerInterval"]
            have[ticker] += need.get("remainingAllocation") or 0
    # Stock is live while the game is open, so it is as of the last message of any kind.
    # An old queue can't be lined up with newer stock, so then only worker use is estimated.
    playable = [] if old_production(snap, site_id) else lines
    est = project(playable, workers, have, snap["updatedAt"], now) if now else have
    users = [
        {"ticker": t, "per_day": -n, "saved": have[t], "have": est[t], "days": est[t] / -n}
        for t, n in net.items() if n < -0.01
    ]
    used = {x["ticker"] for x in users}
    return users, {t: (have[t], est[t]) for t in sorted(made - used)}


# ---------- output ----------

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
            print(f"  INCOMPLETE, no {' or '.join(missing)} data. Open those screens in the game and download again.")
        if now and "production" not in missing and old_production(snap, site_id):
            print("  Production data is from an earlier visit, so only worker use is estimated since the snapshot."
                  "\n  Open this base's production screen in the game for a full estimate.")
        users, made = base_burn(snap, site_id, now)
        rows = sorted(users, key=lambda x: x["days"])
        if rows and now:
            table(["Item", "Use/day", "Saved", "Now (est.)", "Days left"],
                  [[x["ticker"], f"{x['per_day']:.1f}", f"{x['saved']:.0f}", f"{x['have']:.0f}", f"{x['days']:.1f}"]
                   for x in rows])
        elif rows:
            table(["Item", "Use/day", "Have", "Days left"],
                  [[x["ticker"], f"{x['per_day']:.1f}", f"{x['have']:.0f}", f"{x['days']:.1f}"] for x in rows])
        if made and now:
            print("Made here, now (est.): " + ", ".join(f"{e:.0f} {t} (saved {s:.0f})" for t, (s, e) in made.items()))
        for x in rows:
            buy[x["ticker"]] += max(0, math.ceil(args.days * x["per_day"] - x["have"]))
        print()
    if now:
        print("Estimates assume nothing changed since the snapshot: no deliveries, trades or new orders.\n")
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


CURRENCY = {"AI1": "AIC", "CI1": "CIS", "CI2": "CIS", "IC1": "ICA", "NC1": "NCC", "NC2": "NCC"}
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
        if store["type"] in ("CONSTRUCTION_STORE", "UPKEEP_STORE"):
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


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, fn in (("recipes", cmd_recipes), ("burn", cmd_burn), ("value", cmd_value), ("contracts", cmd_contracts)):
        s = sub.add_parser(name)
        s.set_defaults(fn=fn)
        s.add_argument("--cx", default="CI1", type=str.upper, help="exchange code (default CI1)")
        if name == "recipes":
            s.add_argument("--building", type=str.upper)
            s.add_argument("--top", type=int, default=20)
        else:
            s.add_argument("--snapshot", help="default: newest prun-snapshot*.json in Downloads or snapshots/")
        if name == "burn":
            s.add_argument("--days", type=float, default=7)
            s.add_argument("--as-saved", action="store_true", help="use stock as saved, without estimating it for now")
    sub.add_parser("cloud").set_defaults(fn=cmd_cloud)
    sub.add_parser("plans").set_defaults(fn=cmd_plans)
    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()

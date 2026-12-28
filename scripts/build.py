#!/usr/bin/env python3
"""Turn watchlist.json and data/scans/*.json into dashboard data and a phone summary.

Writes to out/:
  items.json    one row per item, with its current verdict (also items taken off with the
                dashboard's Remove button, so Restore works at once; the page hides them)
  history.json  the best price per item, store and scan
  runs.json     one row per scan run, newest first, for the last RUNS_KEPT runs
  summary.txt   the push-notification text for the latest run

Every run judges deals by the same fixed rules (thresholds live in watchlist.json):
  want/gift Deal : price <= target_price, or below regular price when there is no target
           Close : within want_close_margin of the target
  grocery  Deal  : unit price at least grocery_deal_pct below the normal unit price
           Close : at least grocery_close_pct below it
           normal = typical_unit_price, else this sighting's regular price, else the
           median regular unit price seen in past scans.
When no target or normal price is known, the scan's own "assessment" decides.
Prices whose `code` needs a subscription (Autoship, Subscribe & Save) are ignored.
Sightings that are sold out (in_stock false) or expired (ends before the scan date) are
skipped. A Deal or Close drops to Watching once its end date passes, or when it isn't seen
again within deal_stale_days.

Usage: python3 scripts/build.py [--check]    --check validates the data and writes nothing
"""
import json
import re
import statistics
import sys
from collections import Counter
from datetime import date

import watchlist
from watchlist import OUT, ROOT, DataError

STATUSES = ("Deal", "Close", "Watching", "No price yet")
RANK = {status: i for i, status in enumerate(STATUSES)}
ASSESSMENT_STATUS = {"deal": "Deal", "close": "Close", "none": "Watching"}
RUNS_KEPT = 30      # scans shown in the dashboard's log
SUMMARY_DEALS = 6   # deals spelled out in the notification
SUMMARY_SIMILAR = 3
# Prices that need a subscription; the user doesn't want them.
SUBSCRIPTION = re.compile(r"auto-?ship|subscribe|subscription|\bS&S\b", re.I)
KIND_LABEL = {"want": "Want", "gift": "Gift", "grocery": "Grocery"}


# ---------------------------------------------------------------- loading


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def parse_day(value, where):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise DataError(f"{where}: {value!r} is not a YYYY-MM-DD date") from None


def check_observation(o, items, where):
    item = items.get(o.get("item"))
    if item is None:
        raise DataError(f"{where}: unknown item id {o.get('item')!r}")
    where = f"{where}: {o['item']}"
    if not o.get("store"):
        raise DataError(f"{where}: needs a store")
    if not is_number(o.get("price")) or o["price"] <= 0:
        raise DataError(f"{where}: price must be a positive number")
    if item["kind"] == "grocery" and not (is_number(o.get("size")) and o["size"] > 0):
        raise DataError(f"{where}: grocery sightings need a positive size in {item['unit']}")
    if o.get("regular_price") is not None and not (is_number(o["regular_price"]) and o["regular_price"] > 0):
        raise DataError(f"{where}: regular_price must be a positive number or null")
    if o.get("assessment") not in (None, *ASSESSMENT_STATUS):
        raise DataError(f"{where}: assessment must be deal, close or none")
    if o.get("ends"):
        parse_day(o["ends"], f"{where} ends")


def load_scans(folder, items):
    scans = []
    for path in sorted(folder.glob("*.json")):
        scan = json.loads(path.read_text())
        parse_day(scan.get("date"), path.name)
        scan.setdefault("run", "daily")
        for o in scan.get("observations", []):
            check_observation(o, items, path.name)
        scan["observations"] = [o for o in scan.get("observations", [])
                                if not SUBSCRIPTION.search(o.get("code") or "")]
        scans.append(scan)
    scans.sort(key=lambda s: (s["date"], s.get("time", ""), s["run"]))

    # Label each run so (date, run) is unique even with several runs a day.
    same_day = Counter((s["date"], s["run"]) for s in scans)
    labels = set()
    for s in scans:
        label = s["run"]
        if same_day[(s["date"], label)] > 1:
            if not s.get("time"):
                raise DataError(f"{s['date']}: several '{label}' runs; give each a time")
            label = f"{label} {s['time']}"
        if (s["date"], label) in labels:
            raise DataError(f"{s['date']}: two scans are both labelled '{label}'")
        labels.add((s["date"], label))
        s["label"] = label
    return scans


# ---------------------------------------------------------------- judging


def unit_price(o):
    return round(o["price"] / (o.get("size") or 1), 4)


def regular_unit_price(o):
    return o["regular_price"] / (o.get("size") or 1) if o.get("regular_price") else None


def from_assessment(o):
    return ASSESSMENT_STATUS.get(o.get("assessment"), "Watching")


def judge_want(item, o, settings):
    """Return (status, pct_off, compared_to) for a one-time purchase."""
    regular = o.get("regular_price") or item.get("regular_price")
    pct = round(1 - o["price"] / regular, 3) if regular else None
    target = item.get("target_price")
    if target:
        if o["price"] <= target:
            return "Deal", pct, target
        if o["price"] <= target * (1 + settings["want_close_margin"]):
            return "Close", pct, target
        return "Watching", pct, target
    if regular:
        # No target: any real sale below the regular price counts (2% guards rounding).
        return ("Deal" if o["price"] < regular * 0.98 else "Watching"), pct, regular
    return from_assessment(o), None, None


def judge_grocery(item, o, settings, past_regulars):
    """Return (status, pct_off, compared_to) for a regular grocery purchase."""
    normal = item.get("typical_unit_price") or regular_unit_price(o)
    if not normal and past_regulars:
        normal = statistics.median(past_regulars)
    if not normal:
        return from_assessment(o), None, None
    pct = round(1 - unit_price(o) / normal, 3)
    if pct >= settings["grocery_deal_pct"]:
        status = "Deal"
    elif pct >= settings["grocery_close_pct"]:
        status = "Close"
    else:
        # The scan may still have spotted a deal the numbers can't show (e.g. a BOGO).
        status = from_assessment(o) if o.get("assessment") in ("deal", "close") else "Watching"
    return status, pct, round(normal, 4)


def judge(item, o, settings, past_regulars):
    if item["kind"] in ("want", "gift"):
        return judge_want(item, o, settings)
    return judge_grocery(item, o, settings, past_regulars)


# ---------------------------------------------------------------- building


def blank_row(item):
    return {
        "id": item["id"],
        "name": item["name"],
        "variant": item.get("variant", ""),
        "kind": KIND_LABEL[item["kind"]],
        "unit": item["unit"],
        "target": item.get("target_price"),
        "status": "No price yet",
        "status_rank": RANK["No price yet"],
        "price": None,
        "unit_price": None,
        "usual_price": None,
        "pct_off": None,
        "store": "",
        "url": "",
        "ends": "",
        "code": "",
        "final_sale": False,
        "note": "",
        "last_seen": "",
        "lowest_unit_price": None,
        "observations": 0,
    }


def store_label(store):
    """The Kroger API names the exact shop, "Kroger (3600 Dallas Hwy SW, Marietta)"; show "Kroger"."""
    return re.sub(r"^Kroger \(.*\)$", "Kroger", store)


def skipped_store(item, o):
    """True for a sighting to ignore: a store under "skip_stores" (e.g. sold out there), or
    one that doesn't mention any word in "must_mention" (e.g. only the Canon IVY 2)."""
    store = o["store"].lower()
    if any(skip.lower() in store for skip in item.get("skip_stores", [])):
        return True
    words = item.get("must_mention")
    text = f"{o.get('note', '')} {o.get('url', '')} {o['store']}".lower()
    return bool(words) and not any(w.lower() in text for w in words)


def usable(o, scan):
    return o.get("in_stock") is not False and not (o.get("ends") and o["ends"] < scan["date"])


def usual_price(item, o, compare):
    """What this package normally costs, for showing next to the price."""
    if item["kind"] == "grocery":
        return round(compare * (o.get("size") or 1), 2) if compare else None
    return o.get("regular_price") or item.get("regular_price")


def judged_sightings(settings, items, scans):
    """Yield (scan, item, observation, status, pct_off, compared_to) for every sighting that counts."""
    regulars = {}
    for s in scans:
        for o in s.get("observations", []):
            rup = regular_unit_price(o)
            if rup and items[o["item"]]["kind"] == "grocery":
                regulars.setdefault(o["item"], []).append(rup)
    for s in scans:
        for o in s.get("observations", []):
            item = items[o["item"]]
            if usable(o, s) and not skipped_store(item, o):
                yield s, item, o, *judge(item, o, settings, regulars.get(item["id"], []))


def item_row(item, sightings, past, today, stale_days):
    """One dashboard row from each store's latest sightings [(day, o, status, pct, compare)].
    A sale stays up when a scan skips its store: sightings count until they are stale_days
    older than the item's newest one."""
    row = blank_row(item)
    if not sightings:
        return row
    age = lambda day: (date.fromisoformat(today) - date.fromisoformat(day)).days
    newest = min(age(t[0]) for t in sightings)
    sightings = [t for t in sightings if age(t[0]) <= newest + stale_days]
    # Best sighting: still running, then best status, then cheapest per unit, then newest.
    ended = lambda o: bool(o.get("ends")) and o["ends"] < today
    day, o, status, pct, compare = min(sightings, key=lambda t: (ended(t[1]), RANK[t[2]], unit_price(t[1]), age(t[0])))
    note = o.get("note") or ""
    if status in ("Deal", "Close"):
        if ended(o):
            status, note = "Watching", f"Ended {short_day(o['ends'])}. {note}".strip()
        elif age(day) > stale_days:
            status, note = "Watching", f"Not seen in the last {age(day)} days. {note}".strip()
    row.update({
        "status": status,
        "status_rank": RANK[status],
        "price": o["price"],
        "unit_price": unit_price(o),
        "usual_price": usual_price(item, o, compare),
        "pct_off": pct,
        "store": store_label(o["store"]),
        "url": o.get("url") or "",
        "ends": o.get("ends") or "",
        "code": o.get("code") or "",
        "final_sale": bool(o.get("final_sale")),
        "note": note,
        "last_seen": day,
        "lowest_unit_price": min(past),
        "observations": len(past),
    })
    return row


def run_row(scan, statuses):
    sources = scan.get("sources", [])
    return {
        "date": scan["date"],
        "run": scan["label"],
        "headline": scan.get("headline", ""),
        "deals": statuses["Deal"],
        "close": statuses["Close"],
        "prices_checked": sum(statuses.values()),
        "sources_failed": ", ".join(x.get("name", "?") for x in sources if not x.get("ok")),
        "similar": " • ".join(scan.get("similar", [])),
        "notes": " • ".join(scan.get("notes", [])),
        "gaps": " • ".join(scan.get("gaps", [])),
    }


def build(settings, items, scans):
    """Return the dashboard's (item rows, history rows, run rows)."""
    best, latest, past, counts = {}, {}, {}, {}
    # The last run that looked at each item in each store, also when it was sold out there.
    last_look = {(o["item"], store_label(o["store"])): (s["date"], s["label"])
                 for s in scans for o in s.get("observations", [])}
    for s, item, o, status, pct, compare in judged_sightings(settings, items, scans):
        run = (s["date"], s["label"])
        counts.setdefault(run, Counter())[status] += 1
        if item.get("active") is False:
            continue  # gone for good: only the run's counts remember it
        past.setdefault(item["id"], []).append(unit_price(o))
        if last_look[(item["id"], store_label(o["store"]))] == run:
            latest.setdefault(item["id"], []).append((s["date"], o, status, pct, compare))
        point = {"date": s["date"], "item": item["id"], "store": store_label(o["store"]),
                 "price": o["price"], "unit_price": unit_price(o), "status": status}
        key = (*run, item["id"], point["store"])
        if key not in best or point["unit_price"] < best[key]["unit_price"]:
            best[key] = point

    today = scans[-1]["date"] if scans else None
    rows = [item_row(item, latest.get(i, []), past.get(i), today, settings.get("deal_stale_days", 3))
            for i, item in items.items() if item.get("active") is not False]
    rows.sort(key=lambda r: (r["status_rank"], -(r["pct_off"] or 0), r["name"]))
    runs = [run_row(s, counts.get((s["date"], s["label"]), Counter())) for s in reversed(scans[-RUNS_KEPT:])]
    return rows, list(best.values()), runs


# ---------------------------------------------------------------- summary


def money(v):
    return f"${v:,.0f}" if float(v).is_integer() else f"${v:,.2f}"


def unit_money(v):
    return f"${v:.3f}".rstrip("0").rstrip(".") if v < 1 else f"${v:.2f}"


def short_day(day):
    return date.fromisoformat(day).strftime("%-m/%-d")


def describe_deal(r, latest):
    bits = [f"{r['name']} {money(r['price'])} at {r['store']}"]
    if r["pct_off"] and r["pct_off"] > 0:
        bits.append(f"{round(r['pct_off'] * 100)}% off")
    if r["unit"] != "item" and r["unit_price"]:
        bits.append(f"{unit_money(r['unit_price'])}/{r['unit']}")
    if r["code"]:  # a promo code is one word; anything longer explains the offer
        bits.append(r["code"] if " " in r["code"] else f"code {r['code']}")
    if r["ends"]:
        bits.append(f"ends {short_day(r['ends'])}")
    if r["last_seen"] < latest:
        bits.append(f"seen {short_day(r['last_seen'])}")
    return "• " + ", ".join(bits)


def summary(settings, items, rows, scans):
    """The notification text: current deals, for items still being watched, and similar items on sale."""
    latest = scans[-1]["date"] if scans else None
    watched = [r for r in rows if watchlist.is_watched(items[r["id"]])]
    deals = [r for r in watched if r["status"] == "Deal"]
    close = [r for r in watched if r["status"] == "Close"]
    if deals:
        lines = [f"{len(deals)} deal{'s' if len(deals) > 1 else ''} today:"]
        lines += [describe_deal(r, latest) for r in deals[:SUMMARY_DEALS]]
        if len(deals) > SUMMARY_DEALS:
            lines.append(f"+ {len(deals) - SUMMARY_DEALS} more on the dashboard")
    else:
        lines = ["No notable deals today."]
        if close:
            lines.append("Closest: " + "; ".join(
                f"{r['name']} {money(r['price'])} at {r['store']}" for r in close[:2]))
    similar = scans[-1].get("similar", []) if scans else []
    if similar:
        lines.append("Similar, on sale: " + "; ".join(similar[:SUMMARY_SIMILAR]))
    lines.append(settings["dashboard_url"])
    return "\n".join(lines)


# ---------------------------------------------------------------- main


def main(argv):
    try:
        settings, items = watchlist.load()
        scans = load_scans(ROOT / "data" / "scans", items)
    except (DataError, json.JSONDecodeError, KeyError) as e:
        sys.exit(f"build.py: {e}")
    rows, history, runs = build(settings, items, scans)
    if "--check" in argv:
        watched = sum(map(watchlist.is_watched, items.values()))
        print(f"OK: {watched} of {len(items)} items watched, {len(scans)} scans, {len(history)} prices")
        return
    OUT.mkdir(exist_ok=True)
    for name, data in (("items", rows), ("history", history), ("runs", runs)):
        (OUT / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n")
    text = summary(settings, items, rows, scans)
    (OUT / "summary.txt").write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main(sys.argv[1:])

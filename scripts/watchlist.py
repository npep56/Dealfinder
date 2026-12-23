#!/usr/bin/env python3
"""The watchlist: loading, checking, and which items are being watched right now.

An item is off the list in one of two ways:
  "active": false in watchlist.json   gone for good: not scanned, not on the dashboard
  its id in data/removed.json         taken off with the dashboard's Remove button: not
                                      scanned, and Restore on the dashboard brings it back

Usage:
  python3 scripts/watchlist.py                     what to scan today, one block per item
  python3 scripts/watchlist.py removed <id> ...    save the dashboard's removed list (all of it)
  python3 scripts/watchlist.py removed --none      ... when that list is empty
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "out"
WATCHLIST = ROOT / "watchlist.json"
REMOVED = ROOT / "data" / "removed.json"
KINDS = ("want", "gift", "grocery")


class DataError(Exception):
    """A watchlist or scan file that breaks the format described in SCAN.md."""


def load(path=WATCHLIST, removed_path=REMOVED):
    """Return (settings, {id: item}); items taken off on the dashboard get "removed": True."""
    data, items = json.loads(path.read_text()), {}
    removed = set(json.loads(removed_path.read_text())) if removed_path.exists() else set()
    for item in data["items"]:
        where = f"watchlist.json: {item.get('id')!r}"
        if not item.get("id") or item["id"] in items:
            raise DataError(f"{where}: missing or duplicate item id")
        if item.get("kind") not in KINDS:
            raise DataError(f"{where}: kind must be one of {', '.join(KINDS)}")
        if not item.get("unit"):
            raise DataError(f"{where}: needs a unit (item, oz, lb, bar or stick)")
        item["removed"] = item["id"] in removed
        items[item["id"]] = item
    return data["settings"], items


def is_watched(item):
    return item.get("active") is not False and not item.get("removed")


def describe(item):
    """The parts of an item a scan needs, as a few lines of text."""
    price = item.get("target_price")
    if price:
        goal = f"target ${price:g}"
    elif item.get("typical_unit_price"):
        goal = f"normal ${item['typical_unit_price']:g}/{item['unit']}"
    elif item.get("regular_price"):
        goal = f"any sale under ${item['regular_price']:g}"
    else:
        goal = "any real sale"
    lines = [f"{item['id']} [{item['kind']}, per {item['unit']}] {item['name']}",
             f"    {item.get('variant', '')} | {goal} | {', '.join(item.get('stores', []))}"]
    lines += [f"    {key}: {', '.join(v) if isinstance(v, list) else v}"
              for key in ("notes", "url", "skip_stores", "must_mention") if (v := item.get(key))]
    return "\n".join(lines)


def save_removed(ids, items, path=REMOVED):
    unknown = [i for i in ids if i not in items]
    if unknown:
        raise DataError(f"unknown item ids: {', '.join(unknown)}")
    path.write_text(json.dumps(sorted(set(ids)), indent=1) + "\n")


def main(argv):
    try:
        _, items = load()
        if argv[:1] == ["removed"]:
            if len(argv) < 2:
                sys.exit("watchlist.py: give the removed ids, or --none for an empty list")
            save_removed([] if argv[1:] == ["--none"] else argv[1:], items)
            _, items = load()
            print(f"{sum(map(is_watched, items.values()))} items watched")
            return
    except (DataError, json.JSONDecodeError, KeyError) as e:
        sys.exit(f"watchlist.py: {e}")
    print("\n".join(describe(i) for i in items.values() if is_watched(i)))


if __name__ == "__main__":
    main(sys.argv[1:])

#!/usr/bin/env python3
"""Pull prices from structured sources before the web search part of a deal scan.

Each watchlist item names its sources under "sources" in watchlist.json.

Exact prices, ready to copy into the scan as observations:
  "shopify":    {"store": "chomps.com", "handle": "original-beef", "variant": ["24 Pack"],
                 "size_from_variant": true}
                Price, compare-at price and stock from the store's own product feed. Each
                entry in "variant" must equal one of the variant's option values; "A|B"
                accepts either and "Front: 4K*" is a prefix match. With size_from_variant,
                the first number in the variant title is the pack size.
  "kroger":     {"term": "kerrygold butter", "match": ["kerrygold", "salted"], "size": 8}
                Shelf and sale price at the Kroger nearest settings.postal_code (needs
                KROGER_CLIENT_ID and KROGER_CLIENT_SECRET).
  "wholefoods": {"query": "kerrygold butter", "match": ["kerrygold", "salted"], "size": 8}
                Regular, sale and Prime prices at settings.wholefoods_store. The Prime price
                counts when settings.prime_member is true.
  "amazon":     {"B01B395DDA": 11.5}
                Price and stock on Amazon product pages: {ASIN: package size}. Pages are read
                slowly, and Amazon is left alone for the rest of the run once it refuses one.

Leads, where the scan still confirms the product, size and price:
  "flipp":      {"query": "kerrygold", "match": ["kerrygold"]}
                This week's printed store ads near settings.postal_code, and every current
                Southern Savers post (store ads with coupons matched, unadvertised deals,
                next week's ads) for stores in settings.ad_stores.
  "slickdeals": "kerrygold butter"  or  {"query": "...", "match": ["arm & hammer"]}
                All posts, popular or not, from the last settings.slickdeals_days days. A plain
                string must have all its words in the title.

Every source but shopify filters product titles by whole words: all of "match", at least
one of "any" and none of "exclude". "size" keeps one package size.

Writes out/sources.json ({"observations", "leads", "errors"}) and prints a short report.
Usage: python3 scripts/fetch_sources.py [item-id ...]
"""
import base64
import gzip
import html
import json
import os
import re
import threading
import time
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import watchlist
from watchlist import OUT

UA = {"User-Agent": "Mozilla/5.0 (deal scan; personal use)"}


def request(url, headers=None, data=None, timeout=25):
    req = urllib.request.Request(url, data=data, headers={**UA, "Accept-Encoding": "gzip", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        return body.decode("utf-8", "replace")


def get(url, params=None):
    return request(f"{url}?{urllib.parse.urlencode(params)}" if params else url)


# ---------------------------------------------------------------- matching products


def has_words(text, words):
    """True when every word or phrase appears in text as a whole word ("salted" is not in "unsalted")."""
    return all(re.search(rf"(?<![\w']){re.escape(w.lower())}(?![\w'])", text.lower()) for w in words)


def matches(text, cfg):
    """A product title fits an item's source config: every "match" word, at least one of
    "any" (e.g. flavors) when given, and none of "exclude"."""
    return (has_words(text, cfg.get("match", []))
            and (not cfg.get("any") or any(has_words(text, [w]) for w in cfg["any"]))
            and not any(has_words(text, [w]) for w in cfg.get("exclude", [])))


def product_text(brand, name):
    """"Kerrygold Salted Butter", without repeating a brand the name already starts with."""
    brand, name = (brand or "").strip(), (name or "").strip()
    return name if name.lower().startswith(brand.lower()) else f"{brand} {name}"


OUNCES = r"(\d+(?:\.\d+)?)\s*(?:fl\.?\s*)?oz\b"
POUNDS = r"(\d+(?:\.\d+)?)\s*(?:lbs?|pounds?)\b"
PIECES = r"(\d+)\s*(?:count|ct|pk|pack|-pack|bars?|sticks?)\b"


def package_size(text, unit):
    """Size in the watchlist unit from text like "Salted Butter, 8 OZ", "1 lb" or "8 Count";
    None when an oz or lb size isn't given, 1 when a piece count isn't."""
    def number(pattern):
        m = re.search(pattern, text, re.I)
        return float(m.group(1)) if m else None

    oz, lb = number(OUNCES), number(POUNDS)
    if unit == "oz":
        return oz or (lb * 16 if lb else None)
    if unit == "lb":
        return lb or (oz / 16 if oz else None)
    return number(PIECES) or 1


# ---------------------------------------------------------------- shopify


def option_matches(wanted, value):
    value = value.strip().lower()
    for alt in wanted.split("|"):
        alt = alt.strip().lower()
        if alt.endswith("*") and value.startswith(alt[:-1]) or alt == value:
            return True
    return False


def variant_matches(wanted, values):
    return all(any(option_matches(w, v) for v in values) for w in wanted)


def shopify_variants(store, handle):
    """Return [(title, option_values, price, compare_at, available)] for a product."""
    base = f"https://{store}/products/{handle}"
    try:  # .js has stock; prices in cents
        p = json.loads(get(base + ".js"))
        return p["title"], [
            (v["title"], [v.get(f"option{i}") or "" for i in (1, 2, 3)], v["price"] / 100,
             (v.get("compare_at_price") or 0) / 100 or None, v.get("available"))
            for v in p["variants"]]
    except (ValueError, KeyError, OSError):
        p = json.loads(get(base + ".json"))["product"]  # no stock; prices as text
        return p["title"], [
            (v["title"], [v.get(f"option{i}") or "" for i in (1, 2, 3)], float(v["price"]),
             float(v["compare_at_price"]) if v.get("compare_at_price") else None, None)
            for v in p["variants"]]


def from_shopify(item, cfg, today):
    title, variants = shopify_variants(cfg["store"], cfg["handle"])
    url = f"https://{cfg['store']}/products/{cfg['handle']}"
    found = [v for v in variants if variant_matches(cfg.get("variant", []), v[1])]
    if not found:
        raise LookupError(f"no variant of '{title}' matches {cfg.get('variant')}")
    observations = []
    for vtitle, _, price, compare, available in found:
        o = {
            "item": item["id"],
            "store": cfg["store"],
            "price": price,
            # The watchlist's regular price wins: some stores show a permanent "compare-at".
            "regular_price": item.get("regular_price") or (compare if compare and compare > price else price),
            "url": url,
            "in_stock": available,
            "note": f"{title}: {vtitle} (store product feed, {today}).",
        }
        if compare and compare > price:
            o["note"] += f" Store shows compare-at ${compare:g}."
        if cfg.get("size_from_variant"):
            m = re.search(r"\d+", vtitle)
            o["size"] = int(m.group()) if m else 1
        if available is None:
            del o["in_stock"]
        observations.append(o)
    return observations


# ---------------------------------------------------------------- flipp


def from_flipp(item, cfg, postal_code, today):
    data = json.loads(get("https://backflipp.wishabi.com/flipp/items/search",
                          {"locale": "en-us", "postal_code": postal_code, "q": cfg["query"]}))
    leads = []
    for ad in data.get("items", []):
        name = ad.get("name") or ""
        if not matches(name, cfg):
            continue
        if (ad.get("valid_to") or "9999")[:10] < today:
            continue
        deal = " ".join(x for x in (ad.get("pre_price_text"), ad.get("current_price") and f"${ad['current_price']}",
                                    ad.get("post_price_text"), ad.get("sale_story")) if x)
        leads.append({
            "item": item["id"],
            "source": "Flipp weekly ad",
            "store": ad.get("merchant_name"),
            "title": name,
            "deal": deal or "in ad (price not listed)",
            "valid": f"{(ad.get('valid_from') or '')[:10]} to {(ad.get('valid_to') or '')[:10]}",
            "url": f"https://flipp.com/en-us/item/{ad.get('id')}",
        })
    return leads


# ---------------------------------------------------------------- slickdeals


def from_slickdeals(item, cfg, days):
    """cfg is a search string, or {"query": ..., "match"/"any"/"exclude": ...} to filter post titles."""
    if isinstance(cfg, str):
        cfg = {"query": cfg, "match": cfg.split()}
    root = ET.fromstring(get("https://slickdeals.net/newsearch.php", {
        "mode": "search", "searcharea": "deals", "searchin": "first", "rss": 1, "q": cfg["query"]}))
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    leads = []
    for post in root.iter("item"):
        try:
            posted = parsedate_to_datetime(post.findtext("pubDate"))
        except (TypeError, ValueError):
            continue
        title = post.findtext("title") or ""
        if posted < cutoff or not matches(title, cfg):
            continue
        leads.append({
            "item": item["id"],
            "source": "Slickdeals",
            "store": "",
            "title": title,
            "deal": "",
            "valid": f"posted {posted.date()}",
            "url": post.findtext("link") or "",
        })
    return leads


# ---------------------------------------------------------------- southern savers


def southernsavers_lines(days, today, ad_stores):
    """[(post title, link, valid, line)] for each line of the site's posts changed in the last
    `days` days that name one of ad_stores, leaving out ads that are over."""
    since = (date.fromisoformat(today) - timedelta(days=days)).isoformat()
    lines, page = [], 1
    while page <= 5:
        posts = json.loads(get("https://www.southernsavers.com/wp-json/wp/v2/posts", {
            "per_page": 100, "page": page, "modified_after": f"{since}T00:00:00",
            "_fields": "link,title,modified,content"}))
        for post in posts:
            title = html.unescape(post["title"]["rendered"])
            ends = ad_end(title, today)
            if not any(has_words(title, [s]) for s in ad_stores) or (ends and ends < today):
                continue
            valid = f"ends {ends}" if ends else f"posted {post['modified'][:10]}"
            for part in re.split(r"</?(?:li|p|br|h\d|tr|div|ul)\b[^>]*>", post["content"]["rendered"]):
                line = " ".join(html.unescape(re.sub(r"<[^>]+>", "", part)).replace("\u2019", "'").split())
                if 0 < len(line) < 350:
                    lines.append((title, post["link"], valid, line))
        if len(posts) < 100:
            break
        page += 1
    return lines


def ad_end(title, today):
    """The last day in a title like "Publix Ad: 12/16-12/24 or 12/17-12/24"; None without dates."""
    ranges = re.findall(r"\d+/\d+\s*[-\u2013]\s*(\d+)/(\d+)", title)
    if not ranges:
        return None
    now = date.fromisoformat(today)
    month, day = map(int, ranges[-1])
    year = now.year + (month < now.month - 6) - (month > now.month + 6)
    return date(year, month, day).isoformat()


def from_southernsavers(item, cfg, lines):
    leads, seen = [], set()
    for title, link, valid, line in lines:
        if matches(line, cfg) and (title, line) not in seen:
            seen.add((title, line))
            leads.append({"item": item["id"], "source": "Southern Savers", "store": title,
                          "title": line, "deal": "", "valid": valid, "url": link})
    return leads


# ---------------------------------------------------------------- amazon


class Amazon:
    """Reads product pages one at a time. Once Amazon turns one down, page() gives None for the
    rest of the run: don't retry, and don't work around it."""

    def __init__(self, pause=1.0):
        self.pause, self.lock, self.refused = pause, threading.Lock(), None

    def page(self, asin):
        with self.lock:
            if self.refused:
                return None
            try:
                text = get(f"https://www.amazon.com/dp/{asin}")
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    self.refused = f"HTTP {e.code}"
                raise
            if "validateCaptcha" in text:
                self.refused = "robot check"
                raise RuntimeError("Amazon showed a robot check; its other pages were skipped")
            time.sleep(self.pause)
        return text


def from_amazon(item, cfg, amazon, today):
    observations = []
    for asin, size in cfg.items():
        text = amazon.page(asin)
        if not text:
            break
        price = re.search(r'"priceAmount":([\d.]+)', text)
        name = re.search(r'id="productTitle"[^>]*>([^<]+)<', text)
        if not price or not name:
            continue  # not for sale right now
        stock = re.search(r'id="availability".*?<span[^>]*>([^<]*)<', text, re.S)
        observations.append({
            "item": item["id"], "store": "Amazon", "price": float(price[1]), "regular_price": None, "size": size,
            "in_stock": not (stock and "unavailable" in stock[1].lower()),
            "url": f"https://www.amazon.com/dp/{asin}",
            "note": f"{html.unescape(name[1]).strip()[:140]} (Amazon product page, {today}).",
        })
    return observations


# ---------------------------------------------------------------- kroger


class Kroger:
    """Kroger's public product API: shelf and sale price at the nearest Kroger store.

    Needs KROGER_CLIENT_ID and KROGER_CLIENT_SECRET (a free app at developer.kroger.com).
    """
    API = "https://api.kroger.com/v1"

    def __init__(self, postal_code):
        # Values pasted from a template keep the quotes or <angle brackets> around them.
        cid, secret = (os.environ.get(k, "").strip().strip("\"'<>").strip()
                       for k in ("KROGER_CLIENT_ID", "KROGER_CLIENT_SECRET"))
        if not (cid and secret):
            raise RuntimeError("KROGER_CLIENT_ID / KROGER_CLIENT_SECRET not set")
        basic = base64.b64encode(f"{cid}:{secret}".encode()).decode()
        try:
            self.token = json.loads(request(
                f"{self.API}/connect/oauth2/token", {"Authorization": f"Basic {basic}"},
                b"grant_type=client_credentials&scope=product.compact"))["access_token"]
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Kroger sign-in refused (HTTP {e.code}): check KROGER_CLIENT_ID "
                               "and KROGER_CLIENT_SECRET") from None
        try:
            stores = self.call("locations", {"filter.zipCode.near": postal_code, "filter.chain": "Kroger",
                                             "filter.limit": 1})["data"]
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Kroger store lookup refused (HTTP {e.code}) after sign-in worked") from None
        if not stores:
            raise LookupError(f"no Kroger store near {postal_code}")
        s = stores[0]
        self.location_id = s["locationId"]
        self.store_name = f"Kroger ({s['address']['addressLine1']}, {s['address']['city']})"

    def call(self, path, params):
        return json.loads(request(f"{self.API}/{path}?{urllib.parse.urlencode(params)}",
                                  {"Authorization": f"Bearer {self.token}"}))

    def search(self, term):
        return self.call("products", {"filter.term": term, "filter.locationId": self.location_id,
                                      "filter.limit": 20})["data"]


def kroger_size(name, size_text, unit, cfg):
    """Package size in the watchlist unit from Kroger's size text ("8 oz", "4 ct / 16 oz").
    Kroger's ounces are the package total, also when a count is given."""
    size_text = size_text or ""
    if unit in ("oz", "lb"):
        return package_size(size_text, unit)
    count = package_size(f"{name} {size_text}", unit)
    oz = package_size(size_text, "oz")
    if count == 1 and oz and cfg.get("unit_oz"):  # sticks and bars sold by weight
        return max(1, round(oz / cfg["unit_oz"]))
    return count


def from_kroger(item, cfg, kroger, today):
    """Products whose description fits the item's rules, priced at the nearest Kroger."""
    observations = []
    for p in kroger.search(cfg["term"]):
        text = product_text(p.get("brand"), p.get("description"))
        if not matches(text, cfg):
            continue
        for it in p.get("items", []):
            price = it.get("price") or {}
            regular, promo = price.get("regular"), price.get("promo")
            if not regular:
                continue
            size = kroger_size(text, it.get("size"), item["unit"], cfg) if item["kind"] == "grocery" else None
            if (item["kind"] == "grocery" and not size) or (cfg.get("size") and size != cfg["size"]):
                continue  # no size to compare by, or a different package size
            o = {
                "item": item["id"],
                "store": kroger.store_name,
                "price": promo if promo and 0 < promo < regular else regular,
                "regular_price": regular,
                "url": f"https://www.kroger.com/p/-/{p.get('productId')}",
                "note": f"{text} {it.get('size') or ''} (Kroger API, {today}).".replace("  ", " "),
            }
            if size:
                o["size"] = size
            observations.append(o)
    return observations


# ---------------------------------------------------------------- whole foods


def from_wholefoods(item, cfg, settings, today):
    """Regular, sale and Prime member prices at the Whole Foods in settings.wholefoods_store."""
    store = settings["wholefoods_store"]
    results = json.loads(get("https://www.wholefoodsmarket.com/api/search",
                             {"text": cfg["query"], "store": store["id"], "limit": 60})).get("results", [])
    observations = []
    for p in results:
        text = product_text(p.get("brand"), p.get("name"))
        if not matches(text, cfg) or not p.get("regularPrice"):
            continue
        size = package_size(p["name"], item["unit"]) if item["kind"] == "grocery" else None
        if (item["kind"] == "grocery" and not size) or (cfg.get("size") and size != cfg["size"]):
            continue
        regular, sale, prime = p["regularPrice"], p.get("salePrice"), p.get("incrementalSalePrice")
        on_sale = sale and sale < regular and (p.get("saleEndDate") or "9999")[:10] >= today
        price = (prime if settings.get("prime_member") and prime else sale) if on_sale else regular
        o = {
            "item": item["id"],
            "store": f"Whole Foods {store['name']}",
            "price": price,
            "regular_price": regular,
            "url": f"https://www.wholefoodsmarket.com/product/{p.get('slug')}",
            "note": f"{text} (Whole Foods site, {today}).",
        }
        if on_sale:
            o["ends"] = p["saleEndDate"][:10]
            if prime and not settings.get("prime_member"):
                o["note"] += f" Prime members ${prime:g}."
        if size:
            o["size"] = size
        observations.append(o)
    return observations


# ---------------------------------------------------------------- main


EXACT = ("shopify", "kroger", "wholefoods", "amazon")  # the others give leads


def jobs_for(item, settings, today, kroger, amazon, ads):
    """[(source name, function returning its results)] for one item, for the sources set up."""
    src = item.get("sources") or {}
    postal, store = settings.get("postal_code"), settings.get("wholefoods_store")
    jobs = {
        "shopify": lambda: from_shopify(item, src["shopify"], today),
        "kroger": kroger and (lambda: from_kroger(item, src["kroger"], kroger, today)),
        "wholefoods": store and (lambda: from_wholefoods(item, src["wholefoods"], settings, today)),
        "flipp": postal and (lambda: from_flipp(item, src["flipp"], postal, today)),
        "amazon": lambda: from_amazon(item, src["amazon"], amazon, today),
        "slickdeals": lambda: from_slickdeals(item, src["slickdeals"], settings.get("slickdeals_days", 14)),
    }
    found = [(name, job) for name, job in jobs.items() if name in src and job]
    if ads and "flipp" in src:
        found.append(("southernsavers", lambda: from_southernsavers(item, src["flipp"], ads)))
    return found


def unique(observations):
    """Drop repeats: flavors or duplicate listings of one item at the same store, size and price."""
    seen = {}
    for o in observations:
        seen.setdefault(tuple(o.get(k) for k in ("item", "store", "price", "regular_price", "size", "in_stock")), o)
    return list(seen.values())


def fetch(items, settings, today, kroger=None, ads=()):
    """Run every item's sources at once. One failing source doesn't stop the others."""
    def run(job):
        item, name, fn = job
        try:
            return name, fn(), None
        except Exception as e:
            return name, [], f"{item['id']} {name}: {type(e).__name__}: {e}"

    amazon = Amazon()
    jobs = [(item, name, fn) for item in items
            for name, fn in jobs_for(item, settings, today, kroger, amazon, ads)]
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(run, jobs))
    observations = unique(o for name, found, _ in results if name in EXACT for o in found)
    leads = [lead for name, found, _ in results if name not in EXACT for lead in found]
    return observations, leads, [error for _, _, error in results if error]


def report(observations, leads, errors):
    print(f"{len(observations)} exact prices, {len(leads)} leads, {len(errors)} errors -> out/sources.json")
    for o in observations:
        stock = {True: ", in stock", False: ", SOLD OUT", None: ""}[o.get("in_stock")]
        size = f" (size {o['size']:g})" if "size" in o else ""
        print(f"  = {o['item']}: ${o['price']:g}{size} at {o['store']}{stock}")
    for d in leads:
        print(f"  ? {d['item']}: {d['source']} {d['store']} | {d['title'][:70]} | {d['deal']} | {d['valid']}")
    for e in errors:
        print(f"  ! {e}")


def main(argv):
    settings, items = watchlist.load()
    unknown = [a for a in argv if a not in items]
    if unknown:
        sys.exit(f"fetch_sources.py: unknown item ids: {', '.join(unknown)}")
    wanted = [i for i in items.values() if (i["id"] in argv if argv else watchlist.is_watched(i))]
    today = date.today().isoformat()
    kroger, setup_errors = None, []
    if any("kroger" in (i.get("sources") or {}) for i in wanted):
        try:
            kroger = Kroger(settings.get("postal_code"))
        except Exception as e:
            setup_errors.append(f"Kroger skipped: {type(e).__name__}: {e}")
    if not settings.get("postal_code"):
        setup_errors.append("Flipp skipped: set settings.postal_code in watchlist.json")
    ads = []
    try:
        ads = southernsavers_lines(settings.get("slickdeals_days", 14), today, settings.get("ad_stores", []))
    except Exception as e:
        setup_errors.append(f"Southern Savers skipped: {type(e).__name__}: {e}")
    observations, leads, errors = fetch(wanted, settings, today, kroger, ads)
    errors = setup_errors + errors

    OUT.mkdir(exist_ok=True)
    (OUT / "sources.json").write_text(json.dumps(
        {"date": today, "observations": observations, "leads": leads, "errors": errors},
        indent=1, ensure_ascii=False) + "\n")
    report(observations, leads, errors)


if __name__ == "__main__":
    main(sys.argv[1:])

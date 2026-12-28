# Deal scan procedure

This file is the playbook for every scheduled deal scan (daily 8:44am ET, plus the
Black Friday extra scans). The scheduled task's prompt only says *which* scan to run;
everything about *how* lives here, so improving the scan means editing this file.

What to watch lives in `watchlist.json`; `python3 scripts/watchlist.py` prints the items to
scan in short form, so there is no need to read the whole file. Each run's findings go in
`data/scans/YYYY-MM-DD.json`. `scripts/build.py` turns them into verdicts, the
dashboard data and the notification text, so deals are judged by fixed rules
instead of by feel.

## 0. Read the dashboard's removed list

The user takes items off with the dashboard's Remove button. Before scanning, list the
`data/watch/removed` collection of the dashboard (see "Dashboard tools" in step 3) and save
every `item` id in it:

    python3 scripts/watchlist.py removed <id> <id> ...     # or: removed --none

This rewrites `data/removed.json`; commit it with the scan. Items on it are not scanned,
reported or put in `notes`. If the list can't be read, keep the file as it is and say so in
`gaps`. Then run `python3 scripts/watchlist.py` and scan only the items it prints.

## 1. Gather prices

### Start with the structured sources

Run `python3 scripts/fetch_sources.py` first (about a minute). It reads the sources
listed under each item's `"sources"` in `watchlist.json` and writes `out/sources.json`:

- `observations`: exact prices and stock from the store's own product feed (FitcamX,
  Chomps), shelf and sale prices from the Kroger nearest
  `settings.postal_code` (Kroger API), regular, sale and Prime prices at the Whole
  Foods in `settings.wholefoods_store`, and Amazon product pages. Copy them into the scan file as they are.
- `leads`: this week's printed store ads from Flipp, every line of the current Southern
  Savers posts that names an item (Kroger, Publix, Walgreens, CVS, Target and more, with
  unadvertised deals and next week's ads), and all Slickdeals posts from the last two weeks.
  Each lead is a hint, not a price: open it and confirm the product, size, price and that
  it hasn't expired. **Every lead ends up in one place**: an observation (exact match), a
  `similar` entry (same brand and use, but another variety or size, or the ad doesn't say),
  or dropped (a different kind of product, or expired).
- `errors`: sources that failed. A robot check from Amazon is final for the day: don't retry
  or work around it. Fill those in by hand below and list them in `gaps`.

Then use web search only for what the sources don't cover: Costco (beyond its Flipp ad),
Amazon, items with no lead, and stores an item lists that the sources skipped. Kroger digital
coupons are not in the Kroger API; Southern Savers' Kroger post still lists them.

### Search the web

Search the web (including slickdeals.net) for current sales, price drops, coupons,
digital coupons and promo codes on every watched item, at the stores
listed for it. Also check Walmart for every item Walmart carries (except store brands
sold elsewhere).

Read pages with WebFetch and WebSearch rather than curl: direct downloads from Bash
may be blocked. Open the actual retailer pages and Southern Savers posts; a search
snippet alone is not enough to record a price unless the page can't be read (say so in
the note). Use subagents in parallel where available (e.g. one for Kroger/Publix ads, one for
Costco, one for the "want" items, one for Amazon/Target/Slickdeals groceries).

### Before you finish: the depth check

A quiet day is only quiet if everything was checked. Go through the watched items one by one:

- Every item needs a current price from today, or a line in `gaps` that says what was tried.
  Items with no price in recent scans come first: search the web for the exact product name
  with "sale", "coupon" and the store name, at least two searches each.
- Every store an item lists needs a look, not only the easy ones. A store that failed
  yesterday gets one new try today; access changes.
- Check the unadvertised-deals, digital-coupon and "ends today" posts, and next week's ads:
  put sales that start within 3 days in `notes` with their start date.
- Work out stacked prices (sale + digital coupon + store reward) and record the final price
  with the steps in `code`.
- For groceries, compare the unit price of every size on the shelf, not only the usual one.

### Store sites (tried 2026-12-23)
- Readable: petsmart.com (prices), rhodeskin.com (in `fetch_sources.py`), dollargeneral.com
  (no item prices found yet), target.com, costco.com's savings page.
- Refuse automated visits, so use ads, posts and search results instead, and don't work
  around it: cvs.com, walgreens.com, samsclub.com, chewy.com, petco.com, sephora.com,
  jetpens.com. publix.com opens, but its prices load with JavaScript.

### Weekly ad sources (Kroger & Publix)
- kroger.com and publix.com weekly ads load prices with JavaScript and can't be read.
  Read Southern Savers' item-by-item weekly ad posts instead (ad prices, digital
  coupons, Ibotta).
- Start at https://www.southernsavers.com/ and find the CURRENT "Kroger Weekly Ad" and
  "Publix Weekly Ad" posts (Kroger Wed–Tue; Publix Wed–Tue or Thu–Wed). URL patterns:
  `southernsavers.com/kroger-weekly-ad-M-D-M-D/` and
  `southernsavers.com/publix-weekly-ad-M-D-M-D-or-M-D-M-D/`. Confirm the date range
  covers today and the year is right — old posts share similar URLs.
- Also check Southern Savers' Kroger/Publix unadvertised-deals posts if current.
- walmart.com blocks automated fetching — don't work around it. For Walmart, use only
  what shows in search results or real Slickdeals posts.

### Costco savings book (monthly)
Costco's monthly savings ("coupon") book runs about 4–5 weeks (e.g. Nov 16 – Dec 20,
2026) and is posted about a week before it starts. Read each book once and keep what
it says in `data/costco-books/<valid_from>.json`. Daily scans reuse that file.

1. **Each run:** if a file in `data/costco-books/` covers today, record an observation
   for each of its `matches` (store "Costco", `ends` = `valid_to`, `code` "Costco
   savings book", note "from the savings book, read <read_on>"). When the book prints only
   "$X off", set `price` to Costco's last known regular price minus X,
   `regular_price` to that regular price, and say in the note that the price is worked
   out from the discount. If no regular price is known, don't record an observation
   (the build needs a price); put the discount in `notes` instead.
2. **When to look for a new book:** every run, check the newest file in
   `data/costco-books/`. If its `valid_to` is less than 10 days away (or there is no file),
   look for the next book (the one starting the day after that `valid_to`). Keep looking on
   every run until it's found. Don't go back for books that have already started. Search
   the web (`Costco coupon book <Month> <year>`) for its dates, then find the Slickdeals post for it, titled like "Costco Coupon Book - Nov 16 - Dec 20, 2026".
   Costco97, CostcoInsider, Costrefund, Costcoguides, Krazy Coupon Lady and
   daily.slickdeals.net can't be reached from this environment. The Slickdeals post can.
3. **Reading the book:** the Slickdeals post holds the pages as image attachments.
   Download them with Bash (`curl -sSL -A "Mozilla/5.0"` on the post, collect every
   `attachment.php?attachmentid=…&d=…` link, download each as `https://slickdeals.net/<link>`,
   and save them in the scratchpad with a `.png` name). Read them with a subagent so the images stay
   out of the main context. Ask it for: the printed dates, how complete the pages look,
   and every watchlist item (exact name, size, $ off, printed price, limit,
   warehouse/online), plus close relatives as near-misses. Check each match against its
   page image yourself before saving it.
4. **Saving:** write `data/costco-books/<valid_from>.json` with `valid_from`, `valid_to`,
   `source`, `read_on`, `coverage`, `matches`, `not_found` and `near_misses` (see the
   2026-11-16 file). If the screenshots look incomplete, say so in `coverage`, and look
   again on later runs for a fuller set. Commit it with the scan.
   On the run that saves a new book, add one line to the notification (after the
   summary text): `New Costco book <M/D>–<M/D>: <matches, e.g. "Scoop Away 42 lb $4.10
   off"> (pages read: complete|partial)`, or `…: no watchlist items` if none match.
5. Costco also runs separate holiday events (e.g. Holiday Savings, Oct 30 – Nov 30, in
   several windows). Check Slickdeals for posts on them during November.

### Gifts (kind "gift")
- Every "gift" item is a Christmas gift. Items whose id starts with `sara-` are for
  Sara; her sizes: shoes 9.5, overalls M, shirts and tops M. Match the color and size
  in each item's `variant`.
- Gifts must arrive by Christmas: note in each observation whether standard shipping
  arrives by Dec 20 if the store says so, and flag any deal that won't.
- Look-alikes and secondhand are fine only where the item says so; record those with the
  listing condition in the note.
- No student-discount rule applies to gifts.

### Rules
- **No Autoship or subscription discounts** (Autoship, Subscribe & Save, repeat delivery):
  the user doesn't want them. Record the one-time purchase price, or nothing if there isn't
  one, and leave these offers out of `similar`, `notes` and the headline too.
- Don't record prices from a store listed in an item's `skip_stores` (sold out there).
- If an item has `must_mention`, only record products whose name includes one of those
  words, and put the product name in the note (e.g. only the Canon IVY 2).
- Match the exact product, variant and size (Califia Cold Brew is not Toasted Coconut;
  Chomplings minis are not Original 1.15 oz sticks).
- Only record prices you can see on a retailer page, a store weekly ad (including the
  Southern Savers posts), the Costco savings book, or a real Slickdeals post. Ignore
  coupon-aggregator sites with unverified codes.
- Student discount: for non-grocery items the target prices in `watchlist.json` already
  account for it.
- Check that a Slickdeals post is recent and not marked expired before using it.

## 2. Record the run

Write `data/scans/<today>.json` (America/New_York date). An extra run on a day that
already has a file goes in `data/scans/<today>-<run>-<HHMM>.json` (e.g.
`2026-11-27-bf-1244.json`) with `"run"` and `"time"` set; when a day has several runs
with the same `run` name, each needs its own `time`.

Record an observation for **every item you found a current price for, deal or not** —
full-price sightings are what the dashboard uses to learn normal prices and show how
close each item is to its target.

The comments below explain each field; the real file is plain JSON without them.

```jsonc
{
  "date": "2026-11-09",
  "run": "daily",                 // or "black-friday"
  "time": "08:50",                // local time, HH:MM
  "headline": "One short sentence on the run.",
  "sources": [
    {"name": "Southern Savers: Kroger weekly ad", "covers": "11/11–11/17", "url": "…", "ok": true}
  ],
  "observations": [
    {
      "item": "kerrygold-butter",   // id from watchlist.json (build fails on unknown ids)
      "store": "Kroger",
      "price": 3.99,                // what you pay for the package, after required coupons
      "size": 8,                    // REQUIRED for groceries, in the item's unit (oz / lb / bar / stick)
      "regular_price": 4.99,        // package regular price if shown; null if unknown
      "url": "https://…",
      "ends": "2026-11-17",         // if known
      "code": "",                   // coupon/promo code or "digital coupon" / "Ibotta $1"
      "final_sale": false,
      "in_stock": true,             // false = sold out in the wanted variant/size (skipped)
      "assessment": "close",        // optional: deal | close | none. Decides when no target
                                    // or normal price is known; for groceries "deal" or
                                    // "close" also flags a deal the numbers can't show (BOGO)
      "note": "Short context, e.g. 'Costco is cheaper per oz'."
    }
  ],
  "similar": ["Publix: Scoop Away 25 lb, BOGO $7.49 each, through 12/24; variety not named"],
                                  // real current sales on a near match: "Store: what, price,
                                  // end date; what differs". Best first: 3 go in the notification
  "notes": ["Near-misses or mismatches worth knowing (wrong variant on sale, expired post)."],
  "gaps": ["Sources that failed or couldn't be fully read."]
}
```

When you learn an item's normal price with confidence, you may set
`typical_unit_price` (per oz/bar/stick) or `regular_price` in `watchlist.json`.

## 3. Build, publish, save, notify

1. `python3 scripts/build.py` — validates the scan and writes `out/items.json`,
   `out/history.json`, `out/runs.json` and `out/summary.txt`. Fix any error it reports.
2. Update the dashboard (`settings.dashboard_url` in `watchlist.json`):
   - Upload `out/items.json`, `out/history.json` and `out/runs.json` as assets of the
     dashboard. Keep each returned `url` (`/_blob/…`).
   - Read `datasets/items`, `datasets/history` and `datasets/runs` for their versions, then
     update all three in one call, each with its version, setting:
     `source: {kind: "file", url: <returned url>, name: "<name>.json", format: "json"}`,
     `updated: {at: <UTC ISO now>, by: "Daily deal scan"}`,
     `edit: {via: "claude", at: <UTC ISO now>}`.
   - Do not delete the old files or change the dashboard page or anything else in it.
     (Deletes need a person's approval and would stall an unattended run.)

   **Dashboard tools.** Sessions have one of two sets; load them with ToolSearch:

   | Step | `claude-artifacts` connector | Built-in tools |
   |---|---|---|
   | Address | `slug: 69ca8a4d-d407-4bb7-a091-272296f4f6b8` | `url: <dashboard_url>` |
   | Read a collection | `db_list` | `ArtifactData` `list` |
   | Upload | `upload_asset` (all three files) | `Artifact` `publish`, `asset: true`, one file each |
   | Update datasets | `db_write`, three `update` ops with `ifVersion` | `ArtifactData` `batch`, with `if_version` |
3. Commit `data/scans/…`, `data/removed.json` (and any `watchlist.json` change) with message
   `Deal scan <date>` on top of `claude/deal-checks-interface-rz1xgl` (the branch that
   holds every scan) and push it there:
   `git push origin HEAD:claude/deal-checks-interface-rz1xgl`. If that push is refused,
   push to the branch the session started on instead and say which branch in the
   notification.
4. Send one PushNotification with the text of `out/summary.txt` (it already ends with the
   dashboard link), plus the new-Costco-book line if this run saved one. Final reply: the
   same summary plus any gaps.

If the dashboard or git step fails, still send the notification and say in one line
what failed.

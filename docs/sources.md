# Data sources

How APEX Market Reader gets auction results, which sources may be fetched automatically,
and the CSV template for results collected by hand.

## Research: candidate auction sources (3 December 2026)

**Status: nothing could be verified.** Every request to these sites was refused by the
network policy of the environment the research ran in (the proxy refused the connection
before reaching the site; the web-fetch tool could not resolve the hosts either). No
robots.txt, terms of use, API documentation or results page was read for any of them.
Nothing below is filled in from memory: every cell that needs a page that was not read
says **unverified**.

| Source | URL checked | API/feed | robots.txt verdict | ToS verdict | Technical notes | Recommendation |
|---|---|---|---|---|---|---|
| RM Sotheby's | `https://rmsothebys.com/robots.txt`, `https://www.rmsothebys.com/robots.txt` (not reachable) | unverified | unverified | unverified | unverified (server-rendered or JS not checked) | Not eligible until verified |
| Bonhams | `https://www.bonhams.com/robots.txt` (not reachable) | unverified | unverified | unverified | unverified | Not eligible until verified |
| Gooding | `https://www.goodingco.com/robots.txt` (not reachable) | unverified | unverified | unverified | unverified | Not eligible until verified |
| Broad Arrow | `https://www.broadarrowauctions.com/robots.txt` (not reachable) | unverified | unverified | unverified | unverified | Not eligible until verified |
| Artcurial | `https://www.artcurial.com/robots.txt` (not reachable) | unverified | unverified | unverified | unverified | Not eligible until verified |
| Collecting Cars | `https://collectingcars.com/robots.txt` (not reachable) | unverified | unverified | unverified | unverified | Not eligible until verified |
| Bring a Trailer | `https://bringatrailer.com/robots.txt` (not reachable) | unverified | unverified | unverified | unverified | Not eligible until verified |
| Catawiki | `https://www.catawiki.com/robots.txt` (not reachable) | unverified | unverified | unverified | unverified | Not eligible until verified |

### Recommendation

**No auction-house adapter is built.** A source qualifies only when its robots.txt
allows the results/lot pages *and* its terms do not prohibit automated access; neither
could be established for any candidate, so none qualifies. Until then, auction results
come in through the CSV template below.

To finish the research:

1. Allow these hosts in the environment's network settings (or do the check from a
   normal browser): `rmsothebys.com`, `www.rmsothebys.com`, `www.bonhams.com`,
   `www.goodingco.com`, `www.broadarrowauctions.com`, `www.artcurial.com`,
   `collectingcars.com`, `bringatrailer.com`, `www.catawiki.com`.
2. For each source, read robots.txt (the `User-agent: *` group and any group that would
   match the APEX user agent), the website terms of use (look for clauses on robots,
   scraping, data mining, and reuse of content), any mention of an API, data feed or
   licence, and the HTML of one past lot page (are the result fields in the server
   response, or only filled in by JavaScript?).
3. Fill in the table, quoting the relevant terms clause verbatim (under 30 words), with
   the date read. Prefer an official API, feed or licence where one exists; ask the
   auction house for permission when the terms are unclear.
4. Only then build an adapter (see "Adding a source adapter"), and record the dates in
   the adapter's `terms_checked` / `robots_checked`. The runner refuses to fetch from a
   source without both. Keep the first live run to `--limit 20` or fewer.

A source that needs a login, a paywall, a CAPTCHA or passing bot protection does not
qualify, whatever its terms say.

## How ingestion works

```
discover() -> items -> fetch() -> raw_documents -> parse() -> normalise() -> observations
                                   (stored first)    (reads only stored data)
```

```bash
uv run apex-mr ingest <source> [file] [--limit N] [--dry-run] [--source-name NAME] [--strict]
uv run apex-mr reparse <source> [--source-name NAME]
```

- **Sources available now:** `csv` (`apex-mr ingest csv docs/csv_template.csv`). The
  default source name is `Manual CSV`; use `--source-name` to keep batches apart.
- **Raw first.** Every document is stored in `raw_documents` before it is parsed, so a
  parse failure never loses data (see [data-model.md](data-model.md)).
- **Idempotent.** Content already stored (same SHA-256) is skipped as a duplicate.
  Observations are upserted on (source, lot id), so a second run adds nothing.
- **Run log.** Each run writes a row to `ingest_runs` with discovered / fetched / cached
  / stored / duplicate / created / updated / failed counts, per-item errors and the
  reason a run stopped. `--dry-run` does all the work in a transaction and rolls it
  back: nothing is written, no run is logged.
- **`reparse`** rebuilds observations from stored raw documents only. It creates no HTTP
  client, so it cannot touch the network. Use it after improving a parser.

### HTTP adapters: the polite client

Adapters that fetch over HTTP must use `sources/http.py` (`PoliteHttpClient`):

| Behaviour | Setting (`.env`) |
|---|---|
| Identifying User-Agent; refuses to fetch without one | `APEX_USER_AGENT` |
| robots.txt checked for every URL and every redirect hop (stdlib `urllib.robotparser`, cached). Disallowed means the run stops. An unreadable robots.txt (5xx, 401/403, network error) counts as "disallow all"; a missing one (404) as "allow all". | — |
| At least N seconds between two requests to the same host; a longer robots.txt `Crawl-delay` wins | `APEX_HTTP_MIN_INTERVAL_SECONDS` (default 5, minimum 5) |
| Retries network errors, 429 and 5xx with exponential backoff (honours `Retry-After`, capped at 5 min) | `APEX_HTTP_MAX_RETRIES` (default 3) |
| Request timeout | `APEX_HTTP_TIMEOUT_SECONDS` (default 30) |
| On-disk cache of successful responses. Lot pages are kept for good; listing pages and robots.txt are re-fetched after the TTL. A page already in `raw_documents` for the same source and URL is not fetched at all. | `APEX_HTTP_CACHE_DIR` (default `data/http-cache`, git-ignored), `APEX_HTTP_CACHE_TTL_HOURS` (default 24) |

Images are never downloaded; an adapter may keep image URLs in the raw page.

### Adding a source adapter

1. Finish the research row above for the source. It must qualify.
2. Subclass `SourceAdapter` (`src/apex_market_reader/sources/base.py`): set `name`,
   `parser_version`, `source_type`, `access_method`, `uses_network = True`, `base_url`,
   `terms_checked` and `robots_checked`; implement `discover`, `fetch` and `parse`.
   `parse` returns a row in the CSV column vocabulary (strings, `None` when the page
   does not clearly state it); the shared `normalise` validates it exactly like a CSV
   row. Extract chassis/VIN, engine number, matching numbers, restoration status and
   documented history only when the page states them clearly. Never guess.
3. Register it in `ADAPTERS` (`sources/__init__.py`).
4. Save a few pages as fixtures in `tests/fixtures/` and test `parse` and a full ingest
   with a fake transport, as `tests/test_ingest.py` does with its fictitious house.

## CSV template

[`docs/csv_template.csv`](csv_template.csv) has every column and four **fictitious**
example rows (sold, bid to, withdrawn, not sold). Lines starting with `#` above the
header are comments. Only `make` and `model` are required, plus `auction_house` for an
auction lot. Leave a cell empty when the source does not state it. The full rules
(accepted spellings, number formats) are in [csv-import.md](csv-import.md).

| Column | What to enter |
|---|---|
| `source_record_id` | The auction house's own lot id. Re-importing the same id updates the lot instead of adding one. |
| `record_type` | `auction_lot` (default), `listing` or `private_sale`. |
| `auction_house` | Name of the house. Required for auction lots. |
| `sale_name`, `sale_date`, `sale_city`, `sale_country` | The sale. Date as `YYYY-MM-DD`; country as ISO code (`BE`, `GB`, `US`, `CH`). |
| `lot_number`, `lot_url` | As shown by the house. |
| `make`, `model`, `variant`, `body_style` | The car as described. |
| `model_year`, `first_registration_year` | Whole years. |
| `chassis_number`, `engine_number` | Only if stated (chassis number or VIN). |
| `mileage` | The reading as written, e.g. `84,300 km`, `51,000 miles believed genuine`, `TMU`. A number without a unit is rejected. |
| `mileage_unit` | `km` or `mi`, if not inside `mileage`. |
| `mileage_qualifier` | `indicated`, `believed` (also `believed genuine`), `warranted` or `unknown`, if not inside `mileage`. |
| `currency` | ISO code of the amounts (EUR, GBP, USD, CHF, ...). Amounts are stored as given, not converted. |
| `estimate_low`, `estimate_high` | The pre-sale estimate. |
| `result_status` | `sold`, `not sold`, `bid to`, `withdrawn`, `sold after sale`, or empty for unknown. |
| `result_price` | The sale price, or for `bid to` the highest bid. Empty for not sold or withdrawn without a figure. |
| `price_includes_premium` | `yes` if the price includes the buyer's premium, `no` if it is the hammer price, empty if not stated. |
| `buyers_premium_rate` | Percentage, if stated. |
| `matching_numbers` | `yes` / `no` / empty. |
| `restoration_status` | `original`, `partially restored`, `fully restored`, `restomod`, or empty. |
| `condition_notes`, `colour_exterior`, `colour_interior` | Free text. |
| `steering`, `transmission` | `LHD`/`RHD`; e.g. `5-speed manual`, `automatic`. |
| `number_of_owners` | Whole number, if stated. |
| `provenance_notes`, `documentation_notes` | Free text, e.g. documented history. No names of private owners. |

How a status and price are stored: `sold` with `price_includes_premium = yes` becomes a
hammer price including premium, `no` a hammer price, empty an unspecified price type;
`bid to` becomes status `not_sold` with the amount as `high_bid`.

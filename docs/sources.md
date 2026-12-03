# Data sources

How APEX Market Reader gets auction results, which sources may be fetched automatically,
and the CSV template for results collected by hand.

## Research: candidate auction sources

**Status on 3 December 2026: no source is eligible.** Two are excluded, one is not
eligible, five are unverified. The first, automated check that day was blocked by the
work environment's network; the findings below come from a manual check the same day.
Only what was actually read is recorded: "—" in a "checked on" column means that item
was not read. The same facts are machine-readable in
[`src/apex_market_reader/sources/registry.py`](../src/apex_market_reader/sources/registry.py),
which the software enforces (see "Source registry" below); keep the two in step.

| Source | Site | API / feed | robots.txt | robots.txt checked on | Terms of use | Terms checked on | Status |
|---|---|---|---|---|---|---|---|
| Artcurial | artcurial.com | unverified | Disallows `/motorcars`, `/en/motorcars` and `/fr/motorcars` (and their subpaths) for `User-agent: *` | 2026-12-03 | unverified | — | **excluded** |
| Catawiki | catawiki.com | unverified | unverified | — | General Terms valid from 2026-09-15, Article 9, explicitly prohibit scraping the website | 2026-12-03 | **excluded** |
| Gooding Christie's (owned by Christie's) | goodingco.com | unverified | `Allow: /` for `User-agent: *`, no Disallow rules | 2026-12-03 | could not be retrieved | — | **not eligible** |
| RM Sotheby's | rmsothebys.com | unverified | could not be retrieved | — | could not be retrieved | — | unverified |
| Bonhams | bonhams.com | unverified | could not be retrieved | — | could not be retrieved | — | unverified |
| Broad Arrow | broadarrowauctions.com | unverified | could not be retrieved | — | could not be retrieved | — | unverified |
| Collecting Cars | collectingcars.com | unverified | could not be retrieved | — | could not be retrieved | — | unverified |
| Bring a Trailer | bringatrailer.com | unverified | could not be retrieved | — | could not be retrieved | — | unverified |

Statuses:

- **excluded**: robots.txt or the terms rule out automated access. Never fetched.
- **unverified**: robots.txt and/or the terms could not be read.
- **not eligible**: checked, but something still stands in the way (Gooding: robots.txt
  allows it, the terms are unknown).
- **eligible**: robots.txt and the terms were both read on a recorded date, and both
  allow automated access to the results pages.

The Catawiki clause is recorded as a paraphrase of Article 9; the verbatim wording was
not copied at the check.

### Decision

**No automated adapter is built** until a source is eligible, or we hold written
permission or a licence for it. Until then, auction results come in through the CSV
template below.

A source that needs a login, a paywall, a CAPTCHA or passing bot protection does not
qualify, whatever its terms say. To move a source forward, read its robots.txt and terms
(clauses on robots, scraping, data mining and reuse), note any API, feed or licence and
whether a past lot page carries its result in the server's HTML, then update this table
and the registry with the date read. Keep the first live run to `--limit 20` or fewer.

### Permission requests

Asking directly is the route for sources whose terms could not be read. Fill in a row
when contact is made, and record the outcome in the registry (`permission`: `requested`,
`granted` or `licence`).

| Source | Contact date | Contact | Outcome |
|---|---|---|---|
| RM Sotheby's | | | |
| Bonhams | | | |
| Gooding Christie's | | | |

### Source registry

`sources/registry.py` holds one entry per source: `key` (the CLI name), `name`, `site`,
`status`, `reason`, `robots_checked_at`, `terms_checked_at` and `permission` (`none`,
`requested`, `granted`, `licence`). It refuses to load an `eligible` entry without both
check dates. Fetching is refused, before any network request:

- for an **excluded** source, always, even when it is named on the command line and even
  if permission is recorded. Once permission or a licence covers it, change its status
  and reason first;
- for an **unverified** or **not eligible** source, unless `permission` is `granted` or
  `licence`;
- for an HTTP adapter whose name is not in the registry.

```text
$ apex-mr ingest artcurial
error: artcurial: excluded: robots.txt disallows /motorcars, /en/motorcars and /fr/motorcars for User-agent *
$ apex-mr ingest bonhams
error: bonhams: unverified: robots.txt and terms of use could not be retrieved (permission: none)
```

## How ingestion works

```
discover() -> items -> fetch() -> raw_documents -> parse() -> normalise() -> observations
                                   (stored first)    (reads only stored data)
```

```bash
uv run apex-mr ingest <source> [file] [--limit N] [--dry-run] [--source-name NAME] [--strict]
                          [--max-requests N] [--only-watchlist | --no-only-watchlist]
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
- **Watchlist.** Every record is matched against `config/watchlist.yaml` and the run
  log counts matched / unmatched / skipped records. Sources that take queries are asked
  only about watchlist entries, by priority and cadence, within a request budget per
  run (`APEX_MAX_REQUESTS_PER_RUN`, `--max-requests`). See [watchlist.md](watchlist.md).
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

1. The source must be eligible, or have permission `granted` or `licence`, in the
   research table and in `sources/registry.py`.
2. Subclass `SourceAdapter` (`src/apex_market_reader/sources/base.py`): set `name` (the
   registry key), `parser_version`, `source_type`, `access_method`, `uses_network = True`
   and `base_url`; implement `discover`, `fetch` and `parse`. A source that takes
   search parameters sets `supports_queries = True` (and `paid = True` if requests cost
   money) and implements `discover_watchlist(client, entry, limit)`, building its
   request from the watchlist entry only. The runner copies the
   registry's check dates onto the `sources` row.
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
| `restoration_status` | `concours`, `original`, `partially restored`, `fully restored` (or `restored`), `restomod`, `project`, or empty. Not case-sensitive. |
| `condition_notes`, `colour_exterior`, `colour_interior` | Free text. |
| `steering`, `transmission` | `LHD`/`RHD`; e.g. `5-speed manual`, `automatic`. |
| `number_of_owners` | Whole number, if stated. |
| `provenance_notes`, `documentation_notes` | Free text, e.g. documented history. No names of private owners. |

How a status and price are stored: `sold` with `price_includes_premium = yes` becomes a
hammer price including premium, `no` a hammer price, empty an unspecified price type;
`bid to` becomes status `not_sold` with the amount as `high_bid`.

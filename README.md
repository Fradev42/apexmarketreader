# APEX Market Reader

Reads the market for exclusive cars (mainly classics and oldtimers, also youngtimers and
recent exclusive cars) to support APEX Collection Care. This first version covers
**auction results**: a normalised data model, a CSV import that keeps every original row,
and a re-normalise command, so parsing can improve over time without losing source data.

It also has a static preview web app (in Dutch) with the market results and **client
collection portfolios** (value, performance, allocation and advice per car), built from
fictitious sample data only. Ingestion runs through source adapters with a polite HTTP
client (see [docs/sources.md](docs/sources.md)); the only adapter so far is the CSV
template, because no auction site has yet been verified to allow automated access. Not
included yet: auction-house adapters, and access control for real client pages.

> **Open items:** see [TODO.md](TODO.md): live AutoUncle valuations, the EU VIN
> decoder, and the rest of the HICP brief.

## Stack

Python 3.12, PostgreSQL 16, SQLAlchemy 2 (typed ORM), Alembic, Pydantic v2 and
pydantic-settings, FastAPI (only `/health` so far), pytest, ruff, and `uv` for dependencies.

## Setup

Requirements: Python 3.12, [uv](https://docs.astral.sh/uv/), Docker (for Postgres) and
Node.js with npm (only for the fonts of the preview report).

```bash
cp .env.example .env
```

```bash
docker compose up -d
```

```bash
uv sync
```

```bash
uv run alembic upgrade head
```

`docker compose` starts Postgres 16 with two databases: `apex_market_reader` (dev) and
`apex_market_reader_test` (tests). Settings come from environment variables or `.env`:

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Database for the CLI, the API and `alembic`. |
| `TEST_DATABASE_URL` | Database for `pytest`. **All tables in it are dropped and recreated on every test run.** If it is not set, database tests are skipped. |

Without Docker (for example in a cloud dev container), any local Postgres 16 with the same
role and databases works. See `.env.example` for the expected URLs.

## Importing data

```bash
uv run apex-mr ingest csv docs/csv_template.csv [--limit N] [--dry-run]
```

```bash
uv run apex-mr reparse csv
```

`ingest` runs a source adapter: it stores every document in `raw_documents` first,
normalises it into `observations` (re-running adds no duplicates) and logs the run in
`ingest_runs`. `reparse` rebuilds observations from the stored raw documents without
network access. Sources, the research on which auction sites may be fetched, and the CSV
template are in [docs/sources.md](docs/sources.md).

Every record is matched against the watchlist of models we collect for
(`config/watchlist.yaml`, see [docs/watchlist.md](docs/watchlist.md)). Query sources only
ask about watchlist models, within a request budget per run (`APEX_MAX_REQUESTS_PER_RUN`):

```bash
uv run apex-mr watchlist list
uv run apex-mr watchlist match "1995 Porsche 911 Carrera 2 (993)" --year 1995
uv run apex-mr rematch
```

`rematch` recomputes `observations.watchlist_id` after the watchlist changes. The older commands below do the
same for a CSV file:

```bash
uv run apex-mr import-csv tests/fixtures/sample_auction_results.csv --source "Sample (fictitious)"
```

```bash
uv run apex-mr renormalise --source "Sample (fictitious)"
```

```bash
uv run apex-mr load-fx data/fx/ecb-eurofxref-2025.csv
```

The import prints how many rows were imported, skipped as duplicates and failed
validation (with row number and reason). Running it again with the same file adds nothing.
`renormalise` rebuilds the normalised records from the stored raw rows. Run it after
improving the parsers or the alias lists. The CSV format is described in
[docs/csv-import.md](docs/csv-import.md). `load-fx` stores ECB euro reference rates
(`data/fx/`, a 2025 extract) so the dashboard can show every price in EUR as well as in
its original currency.

The fixture `tests/fixtures/sample_auction_results.csv` is **fictitious test data**:
the auction houses, sales, chassis numbers and prices are all invented. Two of its rows
are deliberately invalid, to show error reporting.

## Prices in EUR

```bash
uv run apex-mr fx-backfill
```

Every price is kept in its original currency and also stored in EUR at the ECB rate
of its sale date (the last ECB day before a weekend or holiday). Rates come from
Frankfurter (provider ECB) and are cached in `fx_rates`. See [docs/fx.md](docs/fx.md).

## Inflation (Belgian HICP)

```bash
uv run apex-mr refresh-hicp
```

Loads Belgium's monthly HICP from Eurostat into `price_index`, for real values ("in
today's euros") and real returns (`hicp.deflate`, `hicp.real_return`). See
[docs/hicp.md](docs/hicp.md). Run monthly from cron:

```cron
CRON_TZ=Europe/Brussels
0 7 20 * * cd /srv/apexmarketreader && uv run apex-mr refresh-hicp >> logs/hicp.log 2>&1
```

## Segments and valuation routing

```bash
uv run apex-mr classify-vehicles                     # oldtimer / youngtimer / modern_exclusive
uv run apex-mr valuations --explain                  # per car: AutoUncle or not, and why (0 calls)
```

Oldtimers are valued from market comparables, and AutoUncle is asked only when there are
too few (at most once per quarter). Youngtimers get both every month. For recent cars
AutoUncle comes first, with market comparables as the fallback. See
[docs/valuation-routing.md](docs/valuation-routing.md).

## VIN and chassis numbers

```bash
uv run apex-mr decode-vin --all-missing --dry-run    # classification and plan, no requests
uv run apex-mr decode-vin --all-missing
uv run apex-mr decode-vin --vehicle-id 49            # decode + decoded vs manual, side by side
uv run apex-mr decode-vin --vehicle-id 49 --apply-field model_year
```

Classifies each client car's identifier as a 17-character VIN or an older chassis number,
and decodes VINs (offline facts, then NHTSA vPIC) into suggestions kept in
`vehicle_decodes`. Manual data is never overwritten automatically. See
[docs/vin.md](docs/vin.md).

## Monthly valuations of client cars

```bash
uv run apex-mr valuations --dry-run
uv run apex-mr valuations [--vehicle-id N] [--month YYYY-MM] [--force]
```

One AutoUncle valuation per car in a collection per month, kept as history in
`vehicle_valuations` ([docs/autouncle.md](docs/autouncle.md)). Live requests stay
disabled until the API mapping is verified against AutoUncle's docs. There is no
scheduler in the repository; run it from cron on the 1st of the month at 06:00 Brussels
time:

```cron
CRON_TZ=Europe/Brussels
0 6 1 * * cd /srv/apexmarketreader && uv run apex-mr valuations >> logs/valuations.log 2>&1
```

## API

```bash
uv run uvicorn apex_market_reader.api:app --reload
```

`GET /health` returns `200 {"status": "ok", "database": "ok"}`, or `503` if the database
cannot be reached.

## Tests and lint

```bash
uv run pytest -q
```

```bash
uv run ruff check . && uv run ruff format --check .
```

```bash
npm test
```

`npm test` runs the browser scripts' tests (formatting and currency) with Node's built-in
test runner.

## Preview deploys (Cloudflare Pages)

Every push runs `.github/workflows/preview.yml`. It starts Postgres, runs the migration,
the tests, ruff and the sample import, then renders a static status report with
`apex-mr build-site` and uploads it to Cloudflare Pages:

- each branch: `https://<branch>.apex-market-reader.pages.dev` (Cloudflare lower-cases the
  branch name and turns `/` into `-`)
- each deploy also gets its own fixed URL, listed in the run summary on GitHub
- `main`: `https://apex-market-reader.pages.dev`

The site is generated at build time (no backend, no framework), in Dutch, in the APEX
Collection Care house style (see [DESIGN.md](DESIGN.md)). Every page shares one layout
(`layout.py`): a compact top bar (about 56 px, one row at every width) with the APEX
Collection Care logo linking to the overview (its "A" mark on narrow screens), the menu
*Overzicht · Klanten · Markt · Systeem* (the currency is chosen under *Instellingen* on
Systeem), and on the right the status chip *Data · 3 dec. 18:10 ✓* linking to Systeem.
One status (`system_report.BuildStatus`, per build) drives the chip, the problem badge on
the Systeem link (*Systeem ●2*: unreadable rows, plus one each for failing tests or lint)
and the Samenvatting on Systeem: ✓ OK, ! aandacht (unreadable rows), ✕ fout (tests or lint
failing). In the browser `static/status.js` can only raise it when the build is old:
aandacht after `APEX_STATUS_WARN_HOURS` (48), fout after `APEX_STATUS_ERROR_HOURS` (168).
A footer with the brand,
*Gegevens tot* (the later of the latest sale date and the latest holding valuation date; a
tooltip says which), *Opgebouwd op* (the build time) and a link to *Systeem*. Both footer
dates come from one query (`system_report.data_date`); no other page shows an "updated" date. Shared
components in `layout.py`: `tooltip()` (hover and keyboard focus, Escape closes it),
`pill()` (a quiet neutral marker) and `badge(text, tone)` (status, tones success / warning /
error / neutral); none of them has a border or looks clickable. The active tab is a
bordeaux underline. `drawer_page()` (*page with section drawer*, used by `/systeem/`) puts
a long page's sections in a left menu: a sticky, collapsible column from 1024 px (the
choice is remembered), an overlay below that (Esc, backdrop or a link closes it; focus
stays inside), a plain list without JS. Script `static/lade.js`, styles `.lade-*`.

**Formatting.** Every number, percentage, date, amount and exchange rate a reader sees comes
from `formatting.py` (and its JavaScript twin `static/opmaak.js`, checked against the same
cases in `tests/fixtures/formatting_cases.json`): changes `+15,3 %` / `−4,0 %` (one decimal,
a narrow no-break space U+202F before `%`, a real minus), shares `87 %`, dates
`15 nov. 2025` (the long form `15 november 2025` only in tooltips; the month table is
written out in the code), amounts `€ 1.234.567` (as `Intl.NumberFormat('nl-BE')`), exchange
rates `1,0737`. One stylesheet (`assets/apex.css`, built from `static/apex-thema.css`,
`static/app.css` and `static/markt.css`); fonts are self-hosted; no tracking, no CDN, no
images from the web. Every page works without JavaScript; the little JS there is (table
sorting and filters, the cards/table toggle) only adds to it. All pages carry
`noindex,nofollow` and `_headers` sends `X-Robots-Tag: noindex`.

| Page | Contents |
|---|---|
| `/` | Overview: introduction, market key figures (lots, sale rate, median result in EUR, last sale), recent results as cards with a "vs estimate" badge, link to the clients |
| `/klanten/` | One card per client: indicative value, result since purchase, number of cars |
| `/klanten/<client>/` | Portfolio: key figures (indicative value, acquisition cost, unrealised result, cars, best performer), value over time, allocation by marque and by era, the cars as cards or a sortable table, open advice |
| `/klanten/<client>/<car>/` | One car: photos, key facts, value history, comparable market sales (source and date), advice history |
| `/markt/` | Market results: key figures, sale price vs estimate, all lots with thumbnail, search and filters |
| `/lots/<slug>/` | One market lot: price vs estimate, completeness, timeline, comparable lots, raw source row |
| `/systeem/` | Internal reference, 13 sections with a section drawer: summary, settings, build, sources, pipeline, data quality, validation errors, taxonomy, client data health (no values), exchange rates and CPI, definitions, `apex-mr` commands, schema |

Charts are inline SVG rendered on the server, with a title, a description and the
underlying figures in a collapsed table. Amounts are shown as `€ 1.234.567` and dates as
`3 dec. 2026` (`formatting.py`).

**Currency.** Every amount on every page goes through one helper (`money.py`), which renders
`<span class="money" data-amount data-currency data-kind>` with the EUR figure as the main
line and, when the original currency differs, the original in parentheses on a second line.
Totals, sums, medians and changes are EUR aggregates and never get a parenthetical. The
server writes EUR, so pages read fully without JavaScript. The *Valuta* setting under
*Instellingen* on `/systeem/` (EUR, GBP, CHF, USD; behind the gear in the top bar) converts every amount in the browser (`static/valuta.js`, no
libraries), formats it with `Intl.NumberFormat('nl-BE')` and remembers the choice in
`localStorage` (`apex-valuta`), which every page applies on load. Percentages are never
converted.

All conversions use one indicative rate per currency: the latest stored ECB reference rate
(`load-fx`), embedded once per page as `<script type="application/json" id="fx-rates">`
with its date. No rate is fetched from the web. The setting's helper text and the ⓘ in the
top bar carry the disclosure
*Omgerekend aan indicatieve koers van <datum>; niet de koers op de verkoopdatum.* The
Python and JavaScript formatters are checked against the same fixture
(`tests/fixtures/money_format.json`), and a build test fails on any amount rendered outside
the helper (`tests/money_scan.py`).

The dot plot on `/markt/` puts every sale on one shared axis as the sale price relative to
its own low estimate: `vs_low_pct = (price / estimate_low − 1) × 100`, with the estimate
range drawn as a grey band. Price and estimate are always in the lot's own currency. The
same figure is the table's *t.o.v. sch.* column (`vs_estimate()` in `dashboard.py`).

Every normalised lot gets its own page at `lots/<slug>/`. The slug is
`<year>-<make>-<model>-<variant>-<first 8 hex chars of the raw row's content hash>`, e.g.
`1971-citroen-ds-21-pallas-10d978c8`: it depends only on the source row, so it stays the same
on every fresh CI build. Page data is prepared in `lot_detail.py`.

Pages URLs are public; put the project behind Cloudflare Access if that matters.

## Client portfolios

Clients and their cars are loaded from a JSON file (format in the docstring of
`src/apex_market_reader/clients.py`; full example: `tests/fixtures/sample_clients.json`):

```bash
uv run apex-mr import-clients tests/fixtures/sample_clients.json
```

The file is the source of truth for the clients it lists: running it again updates each
client (by `slug`) and replaces its cars, valuations, photos and advice. Amounts are whole
units of their currency.

- **Add a client:** add an object to `clients` with a `slug` (lower case, digits and
  hyphens), `display_name`, `region`, `advisor_note` and `fictitious`.
- **Add a car:** add an object to the client's `holdings` with at least `make` and `model`;
  usually also `model_year`, `acquisition` (date, price, currency), `valuations` (date,
  value) and `advice` (date, type `keep` / `plan_maintenance` / `consider_selling` /
  `acquisition_opportunity`, text, optional `closed_on`). A sold car has `status: "sold"`
  and a `sold` amount. Its slug is derived from year, make, model and variant unless given.
- **Add a photo:** put the file in
  `media/holdings/<client slug>/<holding slug>/` (e.g.
  `media/holdings/klant-a-collectie-leie/1987-porsche-911-carrera-3-2/voorkant.jpg`) and
  list it in the car's `images` (`{"file": "voorkant.jpg", "caption": "…", "primary":
  true}`). Use landscape photos, ideally 3:2 and about 1200×800 px; they are cropped to 3:2.
  `build-site` copies only listed files that exist (`--media` to use another folder); a car
  without a photo, and every market lot, shows the branded placeholder instead.

Portfolio figures (`portfolio.py`): the indicative value is the sum of the latest valuation
of every car still held; the unrealised result is value minus acquisition price over the
cars that have both; a valuation counts until the next one (carry-forward) and a sold car
drops out on its sale date; allocation percentages always add up to 100. Comparable market
sales are lots of the same make and model (optionally variant), model year within three
years, sold with a price, most recent first.

**Privacy.** The preview is public. The repository and its builds contain **only
fictitious client data**: invented names (*Klant A — Collectie Leie*), no addresses, chassis
numbers like `VOORBEELD-0001`, no photos of real cars. Never commit real client names,
addresses, chassis numbers or photos (`media/holdings/` holds only a README). Every
client must say `"fictitious": true|false`; `build-site` refuses to build (exit code 3,
nothing written) when any client is not fictitious, unless
`APEX_ALLOW_PRIVATE_CLIENT_PAGES=1` is set, which is meant only for private, unpublished
builds.

One-off setup in GitHub (Settings → Secrets and variables → Actions → New repository secret):

| Secret | Value |
|---|---|
| `CLOUDFLARE_API_TOKEN` | A Cloudflare API token with the **Cloudflare Pages: Edit** account permission |
| `CLOUDFLARE_ACCOUNT_ID` | Your Cloudflare account ID (in the dashboard sidebar under Account details) |

The first deploy creates the Pages project `apex-market-reader`. Without the secrets, the
workflow still builds the report and attaches it to the run as the `preview-site` artifact.

Build the report locally:

```bash
npm ci
```

```bash
uv run apex-mr build-site --out site
```

The report uses the APEX theme: the rules are in [DESIGN.md](DESIGN.md), the stylesheet is
`src/apex_market_reader/static/apex-thema.css` (the theme package, with one fix: `.bovenschrift`
never goes below 16 px, as DESIGN.md requires). Its colours and sizes, and DESIGN.md itself, are
generated from the shared APEX house style in the `apex-detailing` repository (`huisstijl/`);
`npm test` fails when a generated block was edited by hand. The
fonts (Libre Caslon Text, Source Sans 3) come from the Fontsource npm packages. `build-site`
copies the font files next to the page, so nothing loads from Google or another third
party. Without `npm ci` the page falls back to system fonts.

## Data model

Full description, the mapping from the first schema and the reasons for each choice:
[docs/data-model.md](docs/data-model.md).

```text
sources ──< raw_documents ──── observations >── vehicles >── taxonomy_nodes
                                 ├──< observation_attributes
                                 └──< price_changes
fx_rates, cpi_index (reference tables)

clients ──< holdings ──< holding_valuations
                     ├──< holding_images
                     └──< holding_advice
```

- **`sources`**: where data comes from, with its type, how it is accessed and when its
  terms and robots.txt were last checked.
- **`raw_documents`**: everything received, unchanged (`content` JSONB or `content_text`),
  with a globally unique SHA-256 `content_hash` and the parser version applied.
- **`observations`**: one row per auction lot, listing or private sale, sold or not, keyed
  by its raw document and by `(source_id, lot_or_listing_id)`.
- **`observation_attributes`**: assessed facts (condition class 1 to 4, originality,
  restoration) with method, confidence and assessor role.
- **`vehicles`** and **`taxonomy_nodes`**: the physical car, and make > model >
  generation > variant > trim with stable keys.
- **`price_changes`**, **`fx_rates`**, **`cpi_index`**: listing price history, and the
  reference data for converting prices to all-in EUR and real EUR later.

- **`clients`**, **`holdings`**, **`holding_valuations`**, **`holding_images`**,
  **`holding_advice`** (migration 0004): client collections for the portfolio pages; see
  *Client portfolios* above.

Money is `BIGINT` minor units plus a currency. Vocabularies are `VARCHAR` with `CHECK`
constraints. "Unknown" is explicit. No personal data about sellers, bidders or owners is
stored.

Load the placeholder sources and the example taxonomy (safe to repeat):

```bash
uv run apex-mr seed
```

## Project layout

```text
src/apex_market_reader/
  config.py          settings (DATABASE_URL, TEST_DATABASE_URL, APEX_* options)
  db.py              engine and session helpers
  enums.py           controlled vocabularies
  models.py          SQLAlchemy models (see docs/data-model.md)
  observation_schemas.py  Pydantic ObservationIn / ObservationAttributeIn for connectors
  seed.py            idempotent placeholder sources and example taxonomy
  normalise/
    aliases.py       make/model alias maps (extend here)
    parsing.py       money, mileage, status, … parsers
    schemas.py       Pydantic NormalisedRecord + CSV column list
  importer.py        import_csv, renormalise, and the shared normalise/upsert step
  sources/           ingestion: base.py (adapter interface), http.py (polite client:
                     robots.txt, rate limit, retries, cache), runner.py (ingest, reparse),
                     csv_source.py, registry.py (which sites may be fetched, and why),
                     planner.py (which watchlist entries a query source asks about)
  fx.py              exchange rates: ECB CSV loader, lookups, convert_to_eur
  fx_frankfurter.py  ECB rates from Frankfurter (range fetch, cache), fx-backfill
  hicp.py            Belgian HICP from Eurostat (JSON-stat), deflate, real_return
  apiclient.py       small JSON GET client with retries (Frankfurter, Eurostat)
  watchlist.py       load and validate config/watchlist.yaml; match records to entries
  valuations/        monthly AutoUncle valuations: autouncle.py (client, contract), job.py
  cli.py             `apex-mr` command
  api.py             FastAPI app (/health)
  dashboard.py       figures for the dashboard (sell-through, completeness, …)
  lot_detail.py      data for the lot pages (slugs, price vs estimate, comparables, …)
  clients.py         import-clients: JSON format and loader
  portfolio.py       portfolio figures, comparables, privacy guard
  nl.py              Dutch labels and plurals
  formatting.py      every number, percentage, date, amount and rate (twin: static/opmaak.js)
  layout.py          shared page layout, photo slot, SVG charts
  client_pages.py    overview, client, portfolio and car pages
  site.py            build_site: market, lot and system pages, assets, media
  system_report.py   build_system_report(): every figure on /systeem/, from the DB at build time
  system_page.py     renders /systeem/ from that report
  definitions.py     the metric definitions, shared by footnotes and the Systeem glossary
  static/            apex-thema.css (theme), app.css, markt.css, logo SVGs, status.js, lade.js
config/watchlist.yaml  the watchlist of models (data; see docs/watchlist.md)
media/holdings/      photos per client and car (none in the repository)
migrations/          Alembic
tests/               pytest (unit + Postgres integration), fixtures/
docs/csv-import.md   CSV format
docs/sources.md      source research, ingestion, CSV template (docs/csv_template.csv)
docs/data-model.md   data model
docs/watchlist.md    watchlist format, matching, request budget and cadence
docs/autouncle.md    AutoUncle valuations: what is verified, settings, job, scheduling
docs/fx.md           EUR conversion at the ECB rate of the sale date (Frankfurter)
docs/hicp.md         Belgian HICP from Eurostat: deflate, real_return, refresh-hicp
docs/valuation-routing.md  segments, routing policy, fallbacks, cooldown, explain
docs/vin.md          VIN / chassis classification, decoders (offline, vPIC, EU stub), decode-vin
```

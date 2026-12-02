# APEX Market Reader

Reads the market for exclusive cars (mainly classics and oldtimers, also youngtimers and
recent exclusive cars) to support APEX Collection Care. This first version covers
**auction results**: a normalised data model, a CSV import that keeps every original row,
and a re-normalise command, so parsing can improve over time without losing source data.

Not included yet: source connectors or scraping, FX conversion, valuation, reports and a frontend.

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
uv run apex-mr import-csv tests/fixtures/sample_auction_results.csv --source "Sample (fictitious)"
```

```bash
uv run apex-mr renormalise --source "Sample (fictitious)"
```

The import prints how many rows were imported, skipped as duplicates and failed
validation (with row number and reason). Running it again with the same file adds nothing.
`renormalise` rebuilds the normalised records from the stored raw rows. Run it after
improving the parsers or the alias lists. The CSV format is described in
[docs/csv-import.md](docs/csv-import.md).

The fixture `tests/fixtures/sample_auction_results.csv` is **fictitious test data**:
the auction houses, sales, chassis numbers and prices are all invented. Two of its rows
are deliberately invalid, to show error reporting.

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

## Preview deploys (Cloudflare Pages)

Every push runs `.github/workflows/preview.yml`. It starts Postgres, runs the migration,
the tests, ruff and the sample import, then renders a static status report with
`apex-mr build-site` and uploads it to Cloudflare Pages:

- each branch: `https://<branch>.apex-market-reader.pages.dev` (Cloudflare lower-cases the
  branch name and turns `/` into `-`)
- each deploy also gets its own fixed URL, listed in the run summary on GitHub
- `main`: `https://apex-market-reader.pages.dev`

The page is a static dashboard, generated at build time (no backend): key figures
(lots, sell-through, highest and lowest sale, how often matching numbers are known), a
"sale price vs estimate" dot plot and a results chart, the lots table with sorting, search
and filters (plain JS inlined in the page), a data-quality section, and a collapsed
technical section (tests, lint, schema). It only contains the fictitious sample data and
says so at the top.

The dot plot puts every sale on one shared axis from −30 % to +30 %, as the sale price
relative to its own low estimate: `vs_low_pct = (price / estimate_low − 1) × 100`,
with the estimate range drawn as a grey band from 0 to `(estimate_high / estimate_low − 1)
× 100`. Price and estimate are always in the lot's own currency, so lots in different
currencies compare without any FX. Values beyond the axis sit at its edge with an arrow and
their real value. The same figure is the table's *vs est.* column; both come from
`vs_estimate()` in `dashboard.py`. Lots without a sale price or a low estimate are not
plotted and show a dash. The table has six columns (lot, price, estimate, vs est., result,
sale); mileage, matching numbers and restoration are on the lot pages. Clicking anywhere on
a row opens the lot's page.

Every normalised lot also gets its own page at `lots/<slug>/` (rows that failed validation
have none), linked from the make in the lots table. It shows the key facts, the price against
the pre-sale estimate (a range bar plus "13% above the low and 4% below the high estimate"),
how complete the record is, a timeline of only the dates in the data, other lots of the same
make and model (with a dot plot when their prices share a currency), originality and
condition, and the raw source row in a collapsed section. Previous/next links follow the
dashboard's default order (make, model, year). The slug is
`<year>-<make>-<model>-<variant>-<first 8 hex chars of the raw row's content hash>`, e.g.
`1971-citroen-ds-21-pallas-10d978c8`: it depends only on the source row, so it stays the same
on every fresh CI build (database ids do not). On a collision a longer part of the hash is
used. Page data is prepared in `src/apex_market_reader/lot_detail.py`.

No exchange rates are stored yet, so prices are never converted: the highest and lowest
sale are compared in EUR only (lots sold in EUR, or with a stored
`result_price_eur_minor`), and the dot plot compares each sale only with its own estimate.
Figures are derived in `src/apex_market_reader/dashboard.py`. Pages URLs are public; put the project behind Cloudflare Access if that matters.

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
never goes below 16 px, as DESIGN.md requires), and the
fonts (Libre Caslon Text, Source Sans 3) come from the Fontsource npm packages. `build-site`
copies the font files next to the page, so nothing loads from Google or another third
party. Without `npm ci` the page falls back to system fonts.

## Data model

```text
sources ──< raw_records ──── vehicle_records (one per raw record)
   └──────────────────────────────<┘
```

**`sources`**: where data comes from. `name` (unique), `type`
(`auction_house` | `classifieds` | `dealer` | `manual`), `base_url`, `notes`.

**`raw_records`**: every incoming row exactly as received. `payload` (JSONB),
`content_hash` (SHA-256 of the payload, unique per source, used for dedupe), `record_type`,
`origin` (`file.csv:row N`), `imported_at`, and the outcome of the last normalisation run:
`normalisation_status` (`pending` | `ok` | `failed`), `normalisation_error` and
`normalised_at`. Raw rows are never modified or deleted by normalisation.

**`vehicle_records`**: the normalised record, linked to its raw record and source.

| Group | Columns |
|---|---|
| Lineage | `record_type` (`auction_lot` / `listing`), `source_id`, `raw_record_id` (unique), `source_record_id`, `created_at`, `updated_at` |
| Auction context | `auction_house`, `sale_name`, `sale_date`, `sale_city`, `sale_country` (ISO alpha-2), `lot_number`, `lot_url` |
| Identity | `make`, `model`, `variant`, `body_style`, `model_year`, `first_registration_year`, `chassis_number`, `engine_number` |
| Mileage | `mileage_value`, `mileage_unit` (`km`/`mi`), `mileage_qualifier` (`indicated`/`believed`/`warranted`/`unknown`) |
| Price | `currency` (ISO 4217), `estimate_low_minor`, `estimate_high_minor`, `result_status` (`sold`/`not_sold`/`withdrawn`/`sold_after_sale`/`unknown`), `result_price_minor`, `price_includes_premium` (`yes`/`no`/`unknown`), `buyers_premium_rate` (percent), `result_price_eur_minor` and `fx_converted_at` (empty until FX is added) |
| Condition | `matching_numbers` (`yes`/`no`/`unknown`), `restoration_status` (`original`/`partially_restored`/`fully_restored`/`restomod`/`unknown`), `condition_notes`, `colour_exterior`, `colour_interior`, `steering` (`lhd`/`rhd`/`unknown`), `transmission` (`manual`/`automatic`/`semi_automatic`/`unknown`) |
| History | `number_of_owners`, `provenance_notes`, `documentation_notes` |

Indexes for price analysis: `(make, model, variant)`, `model_year`, `sale_date` and `source_id`.

### Design choices

- **One `vehicle_records` table, not `auction_lots`.** Auction lots and the classifieds
  and dealer listings planned for later share almost every field (identity, mileage,
  condition, price), and comparisons will run across both. `record_type` tells them apart,
  and auction-only columns are nullable. One table keeps comparable queries simple.
- **Money is integer minor units plus a currency**, using `BIGINT`, never floats.
  `result_price_eur_minor` is reserved for a later FX step.
- **"Unknown" is explicit.** Facts that sources often leave out are nullable, or a
  vocabulary with an `unknown` value. Nothing is filled in by default.
- **Vocabularies are `VARCHAR` with `CHECK` constraints**, not native Postgres enums.
  Adding a value later is a simple constraint change in a migration.
- **Database constraints back up validation**: estimate low ≤ high, amounts need a
  currency, a mileage value needs a unit, and percentages and owner counts must be in range.
- **Raw first, then normalise.** Rows that fail validation are still stored raw and can
  be fixed by `renormalise` once the parser learns more. If a record that was valid fails
  after a parser change, its previous normalised version is kept and the failure is
  reported, so nothing is lost.

## Project layout

```text
src/apex_market_reader/
  config.py          settings (DATABASE_URL, TEST_DATABASE_URL)
  db.py              engine and session helpers
  enums.py           controlled vocabularies
  models.py          SQLAlchemy models
  normalise/
    aliases.py       make/model alias maps (extend here)
    parsing.py       money, mileage, status, … parsers
    schemas.py       Pydantic NormalisedRecord + CSV column list
  importer.py        import_csv and renormalise
  cli.py             `apex-mr` command
  api.py             FastAPI app (/health)
  dashboard.py       figures for the dashboard (sell-through, completeness, …)
  lot_detail.py      data for the lot pages (slugs, price vs estimate, comparables, …)
  site.py            static dashboard and lot pages for preview deploys
  static/apex-thema.css  APEX theme (see DESIGN.md)
migrations/          Alembic
tests/               pytest (unit + Postgres integration), fixtures/
docs/csv-import.md   CSV format
```

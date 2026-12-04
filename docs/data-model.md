# Data model

Every connector writes into this one model: auction houses, online auctions,
marketplaces, dealers, registers, price indexes and APEX's own inspections. The models live in
`src/apex_market_reader/models.py`, the vocabularies in `enums.py`, the input schema in
`observation_schemas.py` and the schema change in
`migrations/versions/20261203_0002_data_concept.py`.

```text
sources ──< raw_documents ──── observations >── vehicles >── taxonomy_nodes ─┐
   └───────────────────────────────<┘  │  │                       └──<───────┘ (parent)
                                       │  └──< price_changes
                                       └─────< observation_attributes

fx_rates, cpi_index   reference tables (fx_rates: ECB rates via load-fx; cpi_index empty)
```

## Principles

- **One observation per record.** An auction lot, a listing or a private sale is one
  row in `observations`, whatever its outcome. Unsold, withdrawn and for-sale records
  stay in the data. A sold-only dataset would make prices look higher than they are.
- **Raw next to normalised.** Every document is stored unchanged in `raw_documents`
  before parsing. `parser_version_applied` records which parser built the observation,
  so `apex-mr renormalise` can run again after the parser improves.
- **Stable identifiers.** A taxonomy node's `key` (for example
  `porsche/911/g-series/carrera-3-2/coupe`) is the same in every database. `id` is only
  a local surrogate.
- **"Unknown" is explicit.** A fact a source does not state is NULL, or `unknown` in a
  vocabulary. Booleans such as `buyer_premium_included` and `mileage_tmu` are NULL
  unless the source says.
- **No personal data (GDPR).** No table has a column for the name, contact details or
  account of a seller, bidder or owner. `observation_attributes.assessor` is a role
  (`source`, `apex`, `third_party`). `restoration_by` names a workshop, never a person.
  The Pydantic schemas use `extra="forbid"`, so a connector cannot add such fields.
- **Money is `BIGINT` minor units plus an ISO 4217 currency**, and every amount
  column ends in `_minor`. Floats are never used.
- **Vocabularies are `VARCHAR(32)` with a `CHECK`**, named `ck_<table>_<vocabulary>`,
  as before. Adding a value is a constraint change in a migration.

## Tables

### `sources`

The places data comes from.

| Column | Notes |
|---|---|
| `name` | Unique. |
| `type` | `auction_house`, `online_auction`, `marketplace`, `dealer`, `register`, `index` or `apex_internal`. |
| `access_method` | `licensed_api`, `public_page`, `open_data` or `manual`. Defaults to `manual`. |
| `terms_checked_at`, `robots_checked_at` | When someone last read the site's terms and its robots.txt. NULL means not checked yet: no connector should fetch from such a source. |
| `licence_notes` | Free text, for example a licence or permission reference. |
| `base_url`, `notes`, `created_at` | |

### `raw_documents`

What was received, unchanged. This was `raw_records`.

| Column | Notes |
|---|---|
| `source_id` | FK to `sources`, RESTRICT. Indexed. |
| `url`, `http_status` (100 to 599), `content_type` | For fetched documents. A CSV row has `content_type = 'text/csv'` and no URL. |
| `fetched_at` | When it was received (for CSV rows, when they were imported). |
| `content` (JSONB), `content_text` (TEXT) | Structured or text content. At least one must be set. |
| `content_hash` | SHA-256 in lowercase hex. **Unique across all sources**, so the same evidence is stored once. |
| `record_type` | `auction_lot`, `listing` or `private_sale`, as a hint before parsing. |
| `origin` | For example `file.csv:row 12`. |
| `parser_version_applied` | Version of the parser that last ran on the document. The CSV importer writes `csv-3` (`csv-2` before `concours`/`project`, `csv-1` before "bid to"). |
| `normalisation_status`, `normalisation_error`, `normalised_at` | Outcome of the last parse: `pending`, `ok`, `failed`, or `skipped` (not on the watchlist while only-watchlist was on; the document is kept, migration 0007). |

Fetched documents are indexed on `(source_id, url)` (migration 0005), so a re-run of an
ingest finds a page it already has without fetching it again.

### `ingest_runs`

One row per `apex-mr ingest` run (migration 0005); see [sources.md](sources.md).

| Column | Notes |
|---|---|
| `source_id`, `adapter` | The source written to, and the adapter's CLI name (`csv`, ...). |
| `started_at`, `finished_at`, `status` | `running`, `ok`, `partial` (some items failed) or `failed` (stopped early, e.g. robots.txt disallowed). |
| `item_limit` | `--limit`, if given. |
| `items_discovered`, `http_requests`, `cache_hits`, `documents_stored`, `duplicates`, `observations_created`, `observations_updated`, `items_failed` | Counts, all `>= 0`. |
| `errors` (JSONB), `error` | Per-item failures `[{"item", "reason"}]` (first 100), and why the run stopped. |

Dry runs (`--dry-run`) are rolled back and leave no row.

Migration 0007 adds the watchlist columns to `ingest_runs` ([watchlist.md](watchlist.md)):
`watchlist_version`, `request_budget`, `requests_planned`, `queries` (JSONB,
`[{"watchlist_id", "requests"}]`), `records_matched`, `records_unmatched` and
`records_skipped` (all `>= 0`).

Migration 0006 adds `concours` and `project` to `restoration_status` on `observations` and
`holdings` (a downgrade maps both to `unknown`).

### `taxonomy_nodes`

The hierarchy make, model, generation, variant, trim.

| Column | Notes |
|---|---|
| `parent_id` | Self FK, RESTRICT. NULL only for a make (a CHECK enforces this both ways). Indexed. |
| `level` | `make`, `model`, `generation`, `variant` or `trim`. |
| `key` | Stable slug path, unique, in the form `^[a-z0-9-]+(/[a-z0-9-]+)*$`. |
| `name` | Unique per parent: NULLs are not distinct, so two makes cannot share a name. |
| `aliases` | `text[]`, default `{}`. |
| `production_start`, `production_end` | Years, with start ≤ end. |
| `units_produced` | ≥ 0. |
| `engine` | Engine description, mainly on trims. This adds "(+ engine)" from the data concept without a separate level. |

### `vehicles`

One physical car, once it can be identified. It links observations of the same car
across sales.

| Column | Notes |
|---|---|
| `chassis_no` | Chassis number or VIN. Nullable and indexed, **not unique**: sources make typos, and some chassis numbers were reused, so a unique constraint would refuse real data. Matching rules belong in the code that merges records. |
| `engine_no`, `taxonomy_node_id` | `taxonomy_node_id` is a FK, RESTRICT, and indexed. |
| `build_year` | 1880 to 2100. |
| `first_registration_date`, `body` | |
| `steering`, `transmission` | Same vocabularies as on observations. |
| `exterior_colour`, `interior_colour`, `original_exterior_colour` | |

### `observations`

One auction lot, listing or private sale. This was `vehicle_records`.

| Group | Columns |
|---|---|
| Lineage | `record_type` (`auction_lot` / `listing` / `private_sale`), `channel` (`auction` / `dealer` / `private`, nullable), `source_id`, `raw_document_id` (unique, CASCADE), `vehicle_id` (nullable, SET NULL, indexed), `lot_or_listing_id`, `first_seen_at` ≤ `last_seen_at`, `created_at`, `updated_at` |
| Event | `venue`, `sale_name`, `event_date`, `sale_city`, `country` (ISO alpha-2), `lot_number`, `lot_url` |
| The car as reported | `make`, `model`, `variant`, `body_style`, `model_year`, `first_registration_year`, `chassis_number`, `engine_number` |
| Mileage | `mileage_value` (≥ 0, needs a unit), `mileage_unit` (`km` / `mi`), `mileage_qualifier`, `mileage_tmu` (true mileage unknown, nullable) |
| Result and price | `status` (`sold` / `not_sold` / `for_sale` / `withdrawn` / `sold_after_sale` / `unknown`), `currency` (ISO 4217), `estimate_low_minor` ≤ `estimate_high_minor`, `price_amount_minor`, `price_type` (`hammer` / `hammer_incl_premium` / `asking` / `high_bid` / `private_reported`), `buyer_premium_included` (bool, nullable), `buyers_premium_rate` (0 to 100), `reserve_status` (`no_reserve` / `reserve_met` / `reserve_not_met`) |
| Market signals | `bid_count`, `watcher_count`, `view_count`, `comment_count` (each ≥ 0) |
| Normalised price (later) | `price_all_in_eur_minor`, `price_real_eur_minor`, `price_normalised_at` |
| Price in EUR (migration 0009) | `price_eur` (NUMERIC), `fx_rate` (EUR per unit), `fx_rate_date` (the ECB date used), `fx_provider` (`ECB` / `identity`); see [fx.md](fx.md) |
| Watchlist (migration 0007) | `watchlist_id` (entry id from `config/watchlist.yaml`, nullable, indexed), `watchlist_version`, `watchlist_variant`. Set at normalise time, recomputed by `apex-mr rematch`; see [watchlist.md](watchlist.md). |
| Condition and history as the source states them | `matching_numbers`, `restoration_status`, `condition_notes`, `colour_exterior`, `colour_interior`, `steering`, `transmission`, `number_of_owners`, `provenance_notes`, `documentation_notes` |

Constraints:

- unique `(source_id, lot_or_listing_id)`
- amounts ≥ 0, and an amount needs a currency
- currency and country in ISO format
- mileage needs a unit
- premium rate 0 to 100
- counts ≥ 0
- `first_seen_at` ≤ `last_seen_at`

Indexes:

- `(make, model, variant)`
- `model_year`
- `event_date`
- `source_id`
- `vehicle_id`

A later sighting of the same `(source, lot_or_listing_id)` updates the observation and
moves `raw_document_id` to the newer document. The older documents stay in
`raw_documents`. An older document never overwrites a newer one. For a listing whose
price changed, a row is added to `price_changes`.

### `observation_attributes`

Assessed facts about the car, for each observation.

| Column | Notes |
|---|---|
| `observation_id` | FK, CASCADE. |
| `key` | See the keys below. Indexed. |
| `value` | JSONB. Its type depends on the key (see below). |
| `method` | `structured_field`, `text_extraction_llm` or `manual_inspection`. |
| `confidence` | `NUMERIC(4,3)`, from 0 to 1. |
| `assessor` | `source`, `apex` or `third_party`. Nullable. |

The pair `(observation_id, key, method)` is unique. The same fact can be stated by the
source and also found by APEX, and both are kept.

The keys and the values they take (checked by `ObservationAttributeIn`):

| Key | Value |
|---|---|
| `condition_class` | Integer 1 to 4 (1 is best) |
| `matching_numbers`, `original_paint`, `restored`, `modified`, `engine_swap`, `documented_history`, `certificate`, `race_history` | true or false |
| `restoration_year` | Year |
| `restoration_by` | Workshop name |
| `restoration_level` | `partial`, `full` or `restomod` |
| `owners_count` | Integer ≥ 0 |

Who assessed the condition is in `assessor`, and how sure they are is in `confidence`.

### `price_changes`

For each `observation_id` (CASCADE), it records `changed_at`, `old_amount_minor` and `new_amount_minor`.

- Both amounts are ≥ 0, and they must differ.
- `(observation_id, changed_at)` is unique.

### `fx_rates` and `cpi_index`

Reference tables for price normalisation. `cpi_index` is still empty.

- **`fx_rates`**
  - Columns `(date, currency)` (the primary key), `eur_rate` and `source` (migration 0003).
  - `eur_rate` is the EUR value of one unit of the currency on that date, and is > 0.
  - `source` names where the rate was published (for example
    "ECB euro foreign exchange reference rates"); the dashboard shows it per rate used.
  - Loaded with `apex-mr load-fx data/fx/ecb-eurofxref-2025.csv`. The ECB publishes
    units per EUR; the inverse is stored at 8 decimals. Loading again is idempotent.
  - The dashboard converts a non-EUR sale at the rate of its sale date or the last
    rate before it, at most 7 days earlier. Without such a rate the price stays
    unconverted and the page says so. Nothing is interpolated.
  - Migration 0009 adds `base` ('EUR'), `rate` (as published: units per EUR),
    `provider` ('ECB'), `fetched_at` and `fetch_id`. Rates fetched from Frankfurter
    are traced to their request in `fx_fetches` (URL, range, currencies, HTTP status,
    raw JSON). See [fx.md](fx.md).
- **`price_index`** (migration 0010) replaces the never-filled `cpi_index`: monthly
  index values per `series_id` (e.g. `eurostat_hicp_BE_TOTAL`), with `base_year`,
  `unit`, Eurostat's `flag` and the `price_index_fetches` row holding the raw
  response. See [hicp.md](hicp.md).
- **`holdings` identifiers** (migration 0011): `identifier` (VIN or chassis number as
  recorded; filled from `chassis_number`, which stays), `identifier_type`
  (`vin17` / `chassis` / `unknown`) and `identifier_normalised` (upper case, no spaces
  or dashes). Set together through `Holding.set_identifier`.
- **`vehicle_decodes`** (migration 0011): one row per decode of a car's identifier by
  one provider (`offline`, `vpic`, `eu`): status (`ok` / `partial` / `not_decodable` /
  `error`), `decoded` suggestions (JSON), request URL, HTTP status, raw response and
  message. Rows are only added. See [vin.md](vin.md).
- **`holdings` segments** (migration 0012): `first_registration_year`,
  `segment_computed`, `segment_override` (with a required `segment_override_reason`)
  and `segment_effective` (override first). Set by `apex-mr classify-vehicles`.
- **`valuation_decisions`** (migration 0012): per (holding, month), the routing
  decision (`autouncle_action`, `reason`), the comparables count and median, the
  AutoUncle status and value, and the combined result: `primary_source`,
  `value_used_eur`, `other_source` and `other_value_eur`. It is never a blend. See
  [valuation-routing.md](valuation-routing.md).
- **`cpi_index`**
  - Columns `(country, period, base)` (the primary key) and `value`.
  - `period` is the first day of a month, and `value` is > 0.
  - `base` names the index base (for example `2013=100`), so two series can coexist.

The plan:

- `price_all_in_eur_minor` is the all-in price (premium added when the source states the
  rate) converted at the FX rate of `event_date`. (The dashboard already converts the
  stated price to EUR on the fly for display and ranking; it does not store it.)
- `price_real_eur_minor` is that price expressed in today's euros using the Belgian CPI.

Neither is computed yet.

## Client portfolios (migration 0004)

Five tables hold the client collections shown on the portfolio pages. They are loaded with
`apex-mr import-clients <file.json>` (format in `clients.py`); the repository only contains
fictitious sample clients.

| Table | Holds | Notes |
|---|---|---|
| `clients` | `slug` (unique), `display_name`, `region`, `advisor_note`, `fictitious` | `fictitious` defaults to false; the site build refuses non-fictitious clients unless `APEX_ALLOW_PRIVATE_CLIENT_PAGES` is set |
| `holdings` | one car of a client: make, model, variant, model year, chassis number, mileage, matching numbers, restoration, condition notes, acquisition (date, amount, currency), `status` (`in_collection`, `for_sale`, `sold`), sale (date, amount, currency) | `slug` unique per client; sale fields only when `status = 'sold'`; index on `(make, model)` for comparables |
| `holding_valuations` | indicative value on a date, currency, `method` (`advisor`), note | one per car and date |
| `vehicle_valuations` | monthly automated valuation (AutoUncle): status, value and ranges (NUMERIC), `value_eur`, mileage used, request payload and raw response (migration 0008, [autouncle.md](autouncle.md)) | one per car, source and month |
| `holding_images` | photo file name inside `media/holdings/<client>/<holding>/`, caption, order, `is_primary` | relative path without `..`; at most one primary photo per car (partial unique index) |
| `holding_advice` | date, `advice_type` (`keep`, `plan_maintenance`, `consider_selling`, `acquisition_opportunity`), text, `closed_on` | open while `closed_on` is NULL |

Money follows the rest of the schema: `BIGINT` minor units plus an ISO currency. Deleting a
client deletes its holdings, and a holding its valuations, photos and advice. Comparable
market sales are not stored: they are selected from `observations` at build time (same make
and model, model year within three years, sold, most recent first).

## Mapping from the first schema (migration 0002)

The first schema already covered part of this, so migration 0002 renames and extends it
rather than creating parallel tables.

| Before (0001) | After (0002) |
|---|---|
| `raw_records` | `raw_documents` |
| `raw_records.payload` | `raw_documents.content` (now nullable, with `content_text` as the alternative) |
| `raw_records.imported_at` | `raw_documents.fetched_at` |
| unique `(source_id, content_hash)` | unique `content_hash` (the upgrade stops if hashes repeat across sources) |
| `vehicle_records` | `observations` |
| `raw_record_id` | `raw_document_id` |
| `source_record_id` | `lot_or_listing_id`, now unique per source |
| `auction_house` | `venue` |
| `sale_date` | `event_date` |
| `sale_country` | `country` |
| `result_status` | `status` (adds `for_sale`) |
| `result_price_minor` | `price_amount_minor` |
| `price_includes_premium` `yes`/`no`/`unknown` | `buyer_premium_included` true/false/NULL, plus `price_type` |
| `result_price_eur_minor` | `price_all_in_eur_minor` |
| `fx_converted_at` | `price_normalised_at` |
| `sources.type` `classifieds` | `marketplace` |
| `sources.type` `manual` | `apex_internal` |

Sequences, primary keys, foreign keys, unique constraints, indexes and CHECK
constraints are renamed to match the naming convention.

How existing data is filled in by the upgrade:

- `first_seen_at` and `last_seen_at` are taken from the raw document's `fetched_at`.
- `channel` is `auction` for auction lots.
- `price_type`:
  - auction lots: `hammer_incl_premium` or `hammer`, when it is known whether the premium is included
  - listings: `asking`

Downgrading returns to 0001 and maps values the old vocabularies cannot hold:

- `for_sale` becomes `unknown`
- `private_sale` becomes `listing`
- new source types become `manual` or the nearest old type

The new tables are dropped.

## Seed

`apex-mr seed` is idempotent: it inserts only rows that are missing, so it never
overwrites later edits. It inserts:

- **Placeholder sources:** one for each source type. Each has its `access_method` set,
  and `terms_checked_at` and `robots_checked_at` left NULL. They are fictitious and say so
  in `notes`.
- **An example taxonomy branch:** Porsche > 911 > G-series > Carrera 3.2 > Coupé, with
  stable keys. Production years, unit counts and the engine are left empty, to be filled
  from a sourced import rather than from memory.

It does not insert prices or observations.

## Choices that differ from the brief

These are deliberate. For each, the reason is given.

- **Condition and history columns stay on `observations`** (`matching_numbers`,
  `restoration_status`, owners, and so on). The CSV import fills them as structured
  fields, and the dashboard reads them. Every other source and every inspection uses
  `observation_attributes`. Copying the CSV fields into attributes is a possible
  follow-up.
- **`status` keeps `sold_after_sale` and `unknown`** in addition to the four statuses in
  the concept, because the existing data uses them.
- **Amount columns end in `_minor`**, for example `price_amount_minor`, following the
  convention the repo already uses for money.
- **`record_type` is kept alongside `channel`.** `record_type` is the kind of record
  (lot, listing, private sale). `channel` is how the car was sold, and it is NULL when the
  source does not say (for example a CSV listing that could be from a dealer or a private
  seller).
- **`price_type` is NULL** when an auction price exists but its premium basis is not
  stated, so the data does not claim a basis it does not know.
- **`raw_documents.content` is JSONB, with `content_text` next to it** for HTML or
  plain-text bodies. The brief allows either.
- **`content_hash` is unique across all sources.** The same row imported under two
  source names is now a duplicate. Before, it was stored twice.
- **Added beyond the brief:**
  - `assessor` on attributes
  - `engine` and a stable `key` on taxonomy nodes
  - `base` in the `cpi_index` primary key
  - `price_real_eur_minor` and `price_normalised_at`

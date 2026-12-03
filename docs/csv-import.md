# CSV import format

This is APEX Market Reader's **own internal format** for loading vehicle results by hand
or from a spreadsheet. It does not describe any auction house's export format.

```bash
uv run apex-mr import-csv path/to/file.csv --source "Source name" [--source-type apex_internal] [--strict]
```

## File rules

- UTF-8 (a byte-order mark is fine), comma-separated, standard CSV quoting (`"..."`; a
  quoted cell may contain commas and line breaks).
- Lines starting with `#` **before** the header are comments and are ignored. Use them to
  label a file (for example "fictitious test data").
- The first non-comment line is the header. Column names are case-sensitive and must be unique.
- Only `make` and `model` are required as columns. All other columns are optional and
  can be left out or left empty.
- Columns not listed below are allowed: they are stored in the raw record and ignored by
  normalisation (the import summary lists them).
- Empty cells, `unknown`, `n/a`, `-`, `?`, `not stated` and `tbc` all mean "not stated".
  Not stated always becomes `NULL` or an explicit `unknown` value. It is never guessed.
- Row numbers in reports are **line numbers in the file**, the same as a spreadsheet shows
  (the header is usually row 1, or later if there are comment lines above it).

## Columns

### Record and auction context

| Column | Format | Notes |
|---|---|---|
| `source_record_id` | text | The source's own id for this record, if any. |
| `record_type` | `auction_lot` (default), `listing` or `private_sale` | A listing's price is stored as an asking price. |
| `auction_house` | text | **Required when `record_type` is `auction_lot`.** |
| `sale_name` | text | Sale or event name. |
| `sale_date` | `YYYY-MM-DD` | ISO date only, so `03/04/2025` is never misread. |
| `sale_city` | text | |
| `sale_country` | ISO 3166-1 alpha-2 (`BE`, `GB`, `CH`, …) | A few names are accepted too (`UK`, `Belgium`, `Switzerland`, …). |
| `lot_number` | text | Kept as text: lot "12A" is possible. |
| `lot_url` | URL | |

### Vehicle identity

| Column | Format | Notes |
|---|---|---|
| `make` | text | **Required.** Normalised: `mercedes` → `Mercedes-Benz`, `vw` → `Volkswagen`, `bmw` → `BMW`. Unknown makes are kept, with only whitespace and all-lower or all-upper case tidied. |
| `model` | text | **Required.** Whitespace is collapsed and case is kept (`SL`, `GTB`). Small per-make alias map (`300sl` → `300 SL`). |
| `variant` | text | Trim or variant, for example `Carrera RS 2.7 Touring`. |
| `body_style` | text | |
| `model_year` | whole number | Must be between 1885 and next year. |
| `first_registration_year` | whole number | Only if it differs from the model year. |
| `chassis_number` | text | Chassis number or VIN, often partial or missing. |
| `engine_number` | text | |

### Mileage

| Column | Format | Notes |
|---|---|---|
| `mileage` | number, optionally with a unit and qualifier | For example `89,500 km`, `61,200 miles believed`, `believed 12,400 miles`, `74'000 km warranted`, `TMU`, `unknown`. |
| `mileage_unit` | `km` or `mi` (also `miles`, `kilometres`) | Use this if the unit is not inside `mileage`. |
| `mileage_qualifier` | `indicated`, `believed` (or `believed genuine`), `warranted`, `unknown` | Use this if the qualifier is not inside `mileage`. |

- A number **without a unit is rejected**, because guessing km or miles would corrupt the data.
- No qualifier means `unknown`. Odometer readings on classics are often wrong or have
  rolled over, so a number is never treated as warranted unless the source says so.
- If a unit or qualifier appears both in `mileage` and in its own column, they must agree.
- `TMU` (true mileage unknown) and `unwarranted` map to the qualifier `unknown`.

### Price

| Column | Format | Notes |
|---|---|---|
| `currency` | ISO 4217 code | **Required if any amount is given.** Supported now: EUR, GBP, USD, CHF, JPY, AUD, CAD, DKK, SEK, NOK, HKD. |
| `estimate_low`, `estimate_high` | amount | Low must not be higher than high. |
| `result_status` | see below | Empty means `unknown`. |
| `result_price` | amount | Only allowed when the status is `sold`, `sold_after_sale`, `unknown` or `bid to` (then it is the highest bid, stored with price type `high_bid`). |
| `price_includes_premium` | `yes` / `no` / empty | Whether `result_price` includes the buyer's premium. Empty means `unknown`. |
| `buyers_premium_rate` | percentage, for example `15` or `12.5%` | Only if known. |

**Amounts** are stored as integer minor units (cents, pence and so on), never as floats.
Accepted spellings include `98,500`, `£98,500`, `€ 621.000`, `18.500,25`, `CHF 145'000`,
`1 234 567` and `$96,800`. The separator rules are:

- If both `,` and `.` appear, the **last** one is the decimal separator.
- If only one of them appears, it is a thousands separator when it repeats or is followed
  by exactly three digits. Otherwise it is the decimal separator. So `18.500` is 18 500
  and `12.5` is 12.50.
- Spaces, `'` and `’` are always thousands separators.
- A currency symbol or code inside the amount must match `currency` (`£` with `EUR` is
  an error). `$` is accepted with any currency, because it is ambiguous.
- Words (`about 30k`, `on request`) are rejected.

**Result status** values (not case-sensitive):

| Stored as | Accepted spellings |
|---|---|
| `sold` | `sold` |
| `not_sold` | `not sold`, `unsold`, `no sale`, `passed`, `bought in` |
| `withdrawn` | `withdrawn` |
| `sold_after_sale` | `sold after sale`, `sold after auction`, `post-sale` |
| `not_sold`, price kept as the high bid | `bid to`, `high bid`, `highest bid` |
| `unknown` | empty, `unknown` |

Any other value is a validation error, so new wording is noticed instead of being
silently mapped to the wrong status.

### Condition and originality

| Column | Format | Notes |
|---|---|---|
| `matching_numbers` | `yes` / `no` / empty | Empty means `unknown`. |
| `restoration_status` | `concours`, `original` (or `unrestored`), `partially restored`, `fully restored` (or `restored`), `restomod`, `project` (needs restoration), empty | Not case-sensitive. |
| `condition_notes` | text | |
| `colour_exterior`, `colour_interior` | text | |
| `steering` | `LHD` / `RHD` / empty | |
| `transmission` | free text, mapped to `manual`, `automatic`, `semi_automatic` or `unknown` | For example `5-speed manual` → `manual`, `DCT`/`PDK`/`SMG`/`F1` → `semi_automatic`. |

### History

| Column | Format | Notes |
|---|---|---|
| `number_of_owners` | whole number | |
| `provenance_notes` | text | |
| `documentation_notes` | text | Documentation present, as free text for now. |

## What the importer does

1. Reads the header. If `make` or `model` is missing, or column names repeat, the whole
   file is rejected and nothing is written.
2. For each row, computes a SHA-256 hash of the row exactly as read. If a raw document
   with that hash is already stored (under any source), the row is **skipped as a
   duplicate**. This makes re-importing a file harmless, and it also skips repeated rows
   within one file.
3. Stores the row unchanged in `raw_documents` (as JSONB, with its origin `file.csv:row N`).
   This happens **before** validation, so even rows that fail are kept.
4. Validates and normalises the row. On success it writes `observations` (see
   [data-model.md](data-model.md) for how CSV columns map onto it). A row whose
   `source_record_id` is already known for the source updates that observation instead
   of adding one; a changed listing price is recorded in `price_changes`. On failure
   it records the reason on the raw document and adds it to the report. One bad row never
   stops the import.
5. Prints a summary:

```text
Import of sample_auction_results.csv into source 'Sample (fictitious)'
  imported:              15
  skipped as duplicate:  0
  failed validation:     2
  - row 19: cannot read an amount from 'about thirty thousand'
  - row 20: mileage '61,000' has no unit (km or mi); unknown currency 'XYZ' (expected an ISO 4217 code such as EUR)
```

The exit code is `0`, `2` for a file-level error, or `1` if `--strict` is given and a row failed.

A row that failed stays in `raw_documents` with `normalisation_status = 'failed'`. After the
parser is improved, run `apex-mr renormalise --source "..."` to process it again. Fixing
the CSV and importing it again also works: the corrected row has a different hash, so it
is stored as a new raw document.

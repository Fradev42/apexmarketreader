# Monthly AutoUncle valuations

Every car in a client's collection (`holdings`, status not `sold`) gets one automated
valuation per month from the AutoUncle valuation API. Results are kept as history in
`vehicle_valuations`. They are never overwritten, except by an explicit `--force` for
that month.

```bash
uv run apex-mr valuations --dry-run                 # payloads, missing input; no requests
uv run apex-mr valuations                           # this month, every car that needs it
uv run apex-mr valuations --vehicle-id 49           # one car (holdings.id)
uv run apex-mr valuations --month 2026-11           # re-run a month (still idempotent)
uv run apex-mr valuations --month 2026-11 --force   # re-value even if the month has a row
```

## Status: the API contract is NOT verified yet

Live requests are refused until the request/response mapping is checked against the
AutoUncle documentation. `--dry-run` works now.

What could be read on 2026-12-04:

| Source | Readable | What it says |
|---|---|---|
| Product page `b2b.autouncle.com/en-gb/automotive-api` | yes | API key auth; test and live keys "limited by scope and market"; 14 countries; estimated market value "in the car's own market, with 80%, 95% and 99% price ranges and a precision grade"; price rating; selling time; trade-in price (12 markets); up to 5 comparable listings on sale + 5 that recently left the market. |
| Docs index `data-services.autouncle.com/llms.txt` | yes | `POST /v1/valuations`, `GET /v1/valuations/{id}`; `GET /v1/catalogue/countries` (markets) and `/v1/catalogue/enums`; `GET /v1/account` (mode, markets, rate limit, credits); `Idempotency-Key` header; per-minute rate limits and concurrent valuation limits; "refused" valuations and a mileage-baseline opt-in; `improve_precision`, `warnings`, `min_precision`; beta until contract 1.0, so breaking changes are possible. |
| Every docs page, `llms-full.txt`, `openapi.json` / `.yaml` | **no** | Behind a bot-protection JavaScript challenge ("Just a moment…"). Not bypassed. |

Still open, to be read from the docs (for example the OpenAPI contract) or from
`GET /v1/account` with the key:

1. Base URL for test and live (robots.txt disallows `/v1` on `data-services.autouncle.com`,
   which suggests the API lives there, but this is not confirmed).
2. Auth header name and scheme.
3. Request field names, which are required, and their allowed values (make/model as
   text or catalogue IDs, year, mileage and its unit, fuel, transmission, VIN, plate…).
4. **Is Belgium a market?** Which market code to use if not. The closest options are
   NL, FR or DE, but which one is a business decision, so it is not guessed here.
   `AUTOUNCLE_MARKET` has no default.
5. Rate limits (numbers), concurrency limits and credit cost per valuation.
6. Response field names (value, currency, ranges, precision grade, price rating), and
   how a refused / no-valuation answer and errors are expressed.

### Finishing it

Everything specific to AutoUncle sits in one object, `UNVERIFIED_CONTRACT` in
`src/apex_market_reader/valuations/autouncle.py`. It holds the path, the required
inputs, `build_payload`, `auth_headers` and `parse`. Write a `Contract(verified=True,
...)` from the docs and pass it as the default in `valuations/job.py`. The table, job,
retries, idempotency, history, CLI and tests stay as they are. `tests/test_valuations.py`
shows the shape with a test-only fake contract. Add vehicle fields (fuel, transmission,
`mileage_updated_at`, ...) to `holdings` only if the docs say the API needs them.

## Settings (`.env`)

| Variable | Meaning |
|---|---|
| `AUTOUNCLE_API_KEY` | API key. Use the TEST key in development: the key decides test or live mode. Never commit it. |
| `AUTOUNCLE_BASE_URL` | API base URL (no default until verified). |
| `AUTOUNCLE_MARKET` | Market to value in (no default; see question 4). |
| `AUTOUNCLE_TIMEOUT_SECONDS` | Request timeout (default 30). |
| `AUTOUNCLE_MAX_RETRIES` | Retries on network errors, 429 and 5xx (default 4), with exponential backoff (2 s, 4 s, 8 s, …), and `Retry-After` honoured up to 5 minutes. |
| `AUTOUNCLE_MIN_INTERVAL_SECONDS` | Minimum gap between requests (default 1). Requests are sent one at a time. |
| `APEX_USER_AGENT` | Sent as User-Agent if set; otherwise `APEXMarketReader/0.1 (APEX Collection Care; monthly valuations)`. |

## The job

- **Routing.** Each car's segment policy decides first whether AutoUncle is asked at all
  (oldtimers with enough market comparables are not; see
  [valuation-routing.md](valuation-routing.md)). `apex-mr valuations --explain` shows
  the decision per car without any request. After the run, the month's decision and
  combined result go to `valuation_decisions`.
- **Selection.** Cars not sold that have no `ok` or `no_valuation` row for the month.
  `error` and `skipped_unsupported` rows are retried on the next run, and their row for
  that month is replaced.
- **One request per car**, sequential, with an `Idempotency-Key` of the form
  `apex-<holding>-<YYYY-MM>-<timestamp>`. Retries of one attempt reuse the key.
- **Missing input** (make, model, model year, mileage and unit; the minimum is provisional):
  the car gets a `skipped_unsupported` row naming what is missing. No request is sent.
- **No valuation** (the service cannot value the car, which is common for classics):
  `no_valuation` with the service's reason. This is not a failure of the run.
- **Failures** (network, 429/5xx after retries, unexpected answers, any exception) are
  recorded as `error` on that car's row. The run continues with the next car.
- **Money** is NUMERIC in the currency returned. `value_eur` is the same amount for EUR,
  and is converted with the stored ECB rates (`fx_rates`, `apex-mr load-fx`) at the
  request date otherwise. Without a rate it stays empty and the original currency is
  kept.
- **Raw data.** `input_payload` and `raw_response` (JSONB) are stored for every request,
  so parsing can be re-run. Comparable listings stay inside `raw_response` for internal
  use only and are never republished.
- **Exit code** 1 if any car ended in `error`, 2 for a configuration problem.

`valuations.job.latest_valuation(session, holding_id)` returns the most recent `ok`
row, so a month with `no_valuation` never hides the last good value.

## `vehicle_valuations` (migration 0008)

| Column | Notes |
|---|---|
| `holding_id` | The client's car (`holdings.id`, CASCADE). The brief called it `vehicle_id`; `vehicles` is the market-side table, so the column is named after `holdings`. |
| `source`, `valuation_month` | `autouncle`, and the first day of the month. Unique with `holding_id`. |
| `requested_at`, `status` | `ok` / `no_valuation` / `error` / `skipped_unsupported`. |
| `market`, `estimated_value`, `currency`, `value_eur` | NUMERIC(14,2). An `ok` row must have a value and a currency. |
| `range_80_low` … `range_99_high` | NUMERIC(14,2), when returned. |
| `precision_grade`, `price_rating` | As returned. |
| `mileage_used`, `mileage_unit_used` | The odometer reading sent (the last known mileage of the holding). |
| `input_payload`, `raw_response` | JSONB, the full request and response. |
| `http_status`, `api_calls`, `error_message` | Diagnostics: requests used, including retries. |
| `input_fingerprint` | Migration 0012: hash of the car's input. A change lifts the no_valuation cooldown. |

## Scheduling

The repository has no scheduler, so nothing was added. Run it from cron on the host on
the 1st of each month at 06:00 Brussels time:

```cron
CRON_TZ=Europe/Brussels
55 5 1 * * cd /srv/apexmarketreader && uv run apex-mr classify-vehicles >> logs/valuations.log 2>&1
0 6 1 * * cd /srv/apexmarketreader && uv run apex-mr valuations >> logs/valuations.log 2>&1
```

`CRON_TZ` is supported by cronie (most Linux distributions). On a cron without it, run the
host in `Europe/Brussels` or convert the time. A missed run is safe to repeat: cars
already valued that month are not requested again.

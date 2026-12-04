# Prices in EUR at the ECB rate of the sale date

Every price keeps its original amount and currency (`observations.price_amount_minor`,
`currency`, never changed). Next to them it is stored in EUR at the ECB reference rate
of the sale date:

| Column | Meaning |
|---|---|
| `price_eur` | NUMERIC(16,2): the price in EUR. |
| `fx_rate` | EUR per unit of the original currency (1 for EUR). |
| `fx_rate_date` | The ECB date whose rate was used: the sale date, or the last ECB day before it for weekends and holidays (at most 7 days back). |
| `fx_provider` | `ECB`, or `identity` for prices already in EUR. |

Converting at today's rate would distort historical trends, so the sale date's rate is
used. Rates are never blended across providers: the provider is always the ECB.

## Commands

```bash
uv run apex-mr fx-backfill            # convert every price without price_eur
uv run apex-mr fx-backfill --all      # recompute all (e.g. after loading older rates)
uv run apex-mr fx-backfill --no-fetch # stored rates only, no HTTP
uv run apex-mr load-fx data/fx/ecb-eurofxref-2025.csv   # bulk ECB CSV, unchanged
```

New records get their EUR fields automatically. Normalisation (`import-csv`, `ingest`,
`reparse`, `renormalise`) converts from stored rates with no network access. Then
`import-csv` and `ingest` fetch any rates still missing and convert those records too
(`APEX_FX_FETCH_ON_INGEST`, default on; the test suite turns it off).

## Source: Frankfurter, provider ECB

Verified on 2026-12-04 against https://frankfurter.dev/llms.txt and the OpenAPI contract
https://api.frankfurter.dev/v2/openapi.json (v2.1.1). Older `api.frankfurter.app`
examples were not used.

- Base URL `https://api.frankfurter.dev/v2` (`APEX_FX_BASE_URL`). No key, no quotas.
  It is rate-limited against abuse, and caching rates in your own database is allowed.
- `GET /providers/ECB/rates?from=…&to=…&base=EUR&quotes=USD,GBP`: one provider only.
  The answer is a list of `{"date", "base", "quote", "rate"}` records, where `rate` is
  units of `quote` per 1 EUR. ECB business days only. `date=` asks for a single day.
- `GET /currencies?providers=ECB`: the ECB currencies with `start_date`/`end_date`.
  An unknown currency in `quotes` fails the whole request (`422`, `{"message":
  "invalid currency: XYZ"}`), so currencies are checked first. A price in a currency
  the ECB does not publish is skipped (`currency_not_published_by_ecb`).

## Cache and request volume

- `fx_rates` (one ECB rate per date and currency) is the cache. A date with a stored
  rate in its 8-day window (the date and the 7 days before it) is never fetched again.
  Stored rates are never overwritten.
- Missing windows are merged into a few range requests (windows less than 31 days
  apart share one request, with all currencies of the gap), never one request per
  record.
- `fx_fetches` keeps every request: URL, range, currencies, HTTP status, the raw JSON
  response and any error. Each fetched rate points to its fetch (`fx_rates.fetch_id`).
  A range that was asked about after it had passed, and gave no rate, is not asked
  again.
- The client sends `APEX_USER_AGENT` (or `APEXMarketReader/0.1 (APEX Collection Care;
  ECB rates)`), uses `APEX_HTTP_TIMEOUT_SECONDS`, and retries network errors, 429 and
  5xx `APEX_HTTP_MAX_RETRIES` times with exponential backoff (honouring `Retry-After`).

## Not converted yet

Only `observations.price_*` is converted. These keep their existing on-the-fly
conversion from the same `fx_rates` table: estimates, `holdings` acquisition and sale
prices, and `holding_valuations`. `vehicle_valuations.value_eur` uses the stored rates
at request time.

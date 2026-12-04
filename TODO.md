# To do

Open items that block features already built. Each one says what is needed from you,
the steps, and how to check it is done. Remove an item when its check passes.

## 1. AutoUncle: make live valuations work

The job, table, `apex-mr valuations` command, cron line and tests exist, but the API
contract is unverified (docs behind a Cloudflare challenge), so every real run is
refused; only `--dry-run` / `--explain` work. See [docs/autouncle.md](docs/autouncle.md).

**Needed from you:** the AutoUncle API documentation (a PDF, export or a reachable
link) and a TEST API key.

Steps:
- [ ] Get the API docs and confirm: base URL, auth header, request fields, response
      schema (value, currency, ranges, precision grade), error/"no valuation" answers,
      rate limits, and whether the Belgian market is supported.
- [ ] Put the TEST key in `.env` as `AUTOUNCLE_API_KEY` (never commit it); set
      `AUTOUNCLE_BASE_URL` and `AUTOUNCLE_MARKET`.
- [ ] Write the verified contract in `src/apex_market_reader/valuations/autouncle.py`
      (replace `UNVERIFIED_CONTRACT`), with tests on a real-shaped response fixture.
- [ ] Fill `AUTOUNCLE_LOW_PRECISION_GRADES` from the documented precision scale
      (used by the routing fallback, [docs/valuation-routing.md](docs/valuation-routing.md)).
- [ ] Update docs/autouncle.md: remove the "NOT verified" status.

**Done when:** `uv run apex-mr valuations --vehicle-id <id>` stores an `ok` or
`no_valuation` row with a raw response, using the test key.

## 2. EU VIN decoder (vindecoder.eu): replace the stub

`EuDecoder` in `src/apex_market_reader/vin.py` is an interface stub: the provider's docs
could not be reached, so it never sends a request, even with credentials set. See
[docs/vin.md](docs/vin.md).

**Needed from you:** vindecoder.eu API docs and an account (key + secret); network
access to its host in the cloud environment (it is not on the allowlist).

Steps:
- [ ] Get the docs and confirm: base URL, how key + secret sign a request, response
      fields, error codes, limits and price per decode.
- [ ] Set `VIN_EU_API_KEY`, `VIN_EU_API_SECRET`, `VIN_EU_API_BASE_URL` in `.env`.
- [ ] Implement `EuDecoder.decode` (map to the same `decoded` keys as vPIC) and remove
      the "contract not verified" skip in `unavailable_reason`.
- [ ] Add tests with a real-shaped fixture (no real HTTP), and update docs/vin.md.

**Done when:** `uv run apex-mr decode-vin --vehicle-id <id> --provider eu` stores a
`vehicle_decodes` row with provider `eu` and a raw response for a European VIN.

## 3. HICP: finish the truncated brief

The HICP brief was cut off at "8. Tests with mocked HTTP and a small fixture of
real-shaped JSON-stat: parsing," and everything after that was never received. What
was visible is built and tested ([docs/hicp.md](docs/hicp.md), `tests/test_hicp.py`).

**Needed from you:** the rest of the brief (item 8 onwards).

Steps:
- [ ] Send the missing part of the brief.
- [ ] Compare it with what exists (parsing, 13-month refresh, rebase, deflate,
      real_return, `refresh-hicp`, cron) and implement anything missing.

**Done when:** every item of the full brief is implemented and tested.

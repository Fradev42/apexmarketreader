# VIN and chassis numbers

Each client car (`holdings`) can carry an identifier: a 17-character VIN or an older
chassis number. `decode-vin` classifies it, decodes VINs, and keeps the decoded values
as **suggestions** in `vehicle_decodes`. The manual fields (make, model, model_year)
are never overwritten automatically.

## Classification (`identifiers.py`)

| `identifier_type` | Rule |
| --- | --- |
| `vin17` | after removing spaces, dashes, dots and slashes and upper-casing: exactly 17 characters from `A-Z0-9` without `I`, `O`, `Q` |
| `chassis` | any other identifier. Usually a pre-1981 chassis number in the maker's own scheme, which cannot be decoded generically |
| `unknown` | no identifier |

The standard 17-character VIN (ISO 3779) applies from about 1981. The check digit
(position 9) is mandatory only in North America. European makers often put `Z` or
another character there, so a failing check digit is **reported, never treated as
invalid**. Position 10 (model year) is only a hint: it repeats every 30 years, and
many European VINs before 2000 do not use it.

The client file can give `identifier`. Without it, `chassis_number` is used, and
migration 0011 fills existing cars the same way. `chassis_number` itself stays as it
was.

## Pipeline (`vin.py`)

| Type | Steps |
| --- | --- |
| `vin17` | **offline** (WMI table, check digit, model-year candidates; no I/O) → **vPIC** → **EU**, only if configured *and* vPIC gave no clean (`ok`) decode |
| `chassis` | one `not_decodable` row, reason "pre-standard chassis number"; no request |
| `unknown` | nothing |

Statuses:

- `ok`: decoded cleanly (vPIC `ErrorCode` "0").
- `partial`: decoded with warnings. Typical for European VINs: vPIC codes 1, 5, 14
  and 400 alongside a make and model. Offline facts with a known WMI are also
  `partial`.
- `not_decodable`: nothing usable (vPIC returned no make; offline WMI not in the table;
  chassis numbers).
- `error`: the request failed after retries. It is tried again on the next run.

**Cache:** a provider is not asked again about an identifier it already answered with
any status except `error`. This holds even for another car with the same VIN, where
the earlier answer is copied without a request. `--force` asks again. `--all-missing`
selects cars whose current identifier has no answer yet from a remote provider; offline
facts alone don't count.

## Suggestions and mismatches

`vin.compare()` puts decoded values next to the manual fields, taking EU first, then
vPIC, then offline. Offline suggests only the make. Each field gets one state:

- `match` or `mismatch`: compared case-insensitively, ignoring punctuation
  (`PORSCHE` = `Porsche`; `911` ≠ `911 Carrera`).
- `conflict`: vPIC warning 12. The model year sent with the request contradicts
  position 10, and vPIC then echoes the year it was given, so its year proves nothing.
- `no_manual` or `no_decoded`: one side is missing.

Copying a suggestion onto the manual field is explicit:
`decode-vin --vehicle-id X --apply-field model_year`. This is limited to make, model
and model_year, and is refused on a `conflict`.

## Providers

### NHTSA vPIC: verified 2026-12-04

Sources: https://vpic.nhtsa.dot.gov/api/ (API 4.10) and its FAQ. Real calls were made
from this environment. The saved responses are in `tests/fixtures/vpic/`.

- Request: `GET https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValues/{vin}?format=json&modelyear=YYYY`.
  The docs say "it is recommended to always send in the model year", so the car's
  manual model_year is sent when known.
- Response: `{"Count", "Message", "SearchCriteria", "Results": [{...}]}`, with one flat
  record of about 150 keys. Kept as `decoded`: Make, Model, ModelYear, Series, Trim,
  BodyClass, Doors, EngineModel, EngineCylinders, DisplacementL (rounded to 0.1),
  FuelTypePrimary, TransmissionStyle, DriveType, PlantCountry, Manufacturer and
  VehicleType. Also kept: the `ErrorCode` list, `check_digit_ok` and
  `model_year_conflict`. The full response goes to `raw_response`.
- Limits: no key and no daily limit. An "automated traffic rate control mechanism"
  exists, and the FAQ asks for large batches at night or weekends (US Eastern time).
  Requests go one at a time, at least `APEX_VPIC_MIN_INTERVAL_SECONDS` apart
  (default 1). The batch endpoint `DecodeVINValuesBatch` (max 50) is not used: NHTSA
  recommends the standard decode API for programmed routines.
- Coverage: vehicles sold in the US. A European-only model may decode only partly, or
  not at all.

### EU decoder (vindecoder.eu): NOT verified, stub only

`vindecoder.eu` could not be reached from the build environment (the host isn't on the
network allowlist), so its request format, signing with key and secret, response
fields and limits are all unknown. `EuDecoder` implements the interface but never
sends a request:

- without `VIN_EU_API_KEY`, `VIN_EU_API_SECRET` and `VIN_EU_API_BASE_URL` it is skipped
  with "not all set";
- with all three set it is still skipped, with "API contract not verified yet".

To finish it: read the provider's docs, implement `EuDecoder.decode` (mapping to the
same `decoded` keys), add tests with a real-shaped fixture, and remove the second
skip reason.

## Privacy

A VIN is not personal data on its own, but it should not be logged together with a
client's name. `decode-vin` output and log lines show only the car's id and VIN,
never the client.

## Commands

```bash
uv run apex-mr decode-vin --all-missing --dry-run       # classification + plan, no requests
uv run apex-mr decode-vin --all-missing                 # decode what has no answer yet
uv run apex-mr decode-vin --vehicle-id 49               # decode one car + comparison
uv run apex-mr decode-vin --vehicle-id 49 --provider vpic --force
uv run apex-mr decode-vin --vehicle-id 49 --apply-field make --apply-field model_year
```

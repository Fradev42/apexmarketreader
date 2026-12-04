# Segments and valuation routing

Every client car is valued monthly from one of two sources. Which source comes first
depends on the car's age segment. The routing decides whether AutoUncle is asked at all,
which cuts calls for classics where AutoUncle adds little.

## Sources

| Source | What it is |
| --- | --- |
| `market_comps` | Sales with a EUR price (`observations.price_eur`, status sold / sold after sale) of the same make and model, with a model year within 3 of the car's, over the last 36 months up to the valuation month. The value is the **median** EUR price. |
| `autouncle` | The monthly AutoUncle valuation in `vehicle_valuations` (docs/autouncle.md). |

**ALT / FNDATA.** The repository has no ALT or FNDATA integration: no adapter, no
client, no credentials, no docs. Market comparables come from whatever is loaded into
`observations` (CSV imports, adapters). ALT/FNDATA results would arrive the same way,
as a CSV export imported with `apex-mr import-csv` or as a future adapter, and would
then count as comparables automatically. No fields of either service were assumed.

## Segments (`valuations/segments.py`)

Age is the valuation year minus `first_registration_year`, or `model_year` when that
is missing.

| Segment | Age (default) | UI label |
| --- | --- | --- |
| `oldtimer` | ≥ 25 years | Oldtimer |
| `youngtimer` | 15–24 years | Youngtimer |
| `modern_exclusive` | < 15 years | Recent |

- Thresholds: `APEX_SEGMENT_OLDTIMER_MIN_AGE` and `APEX_SEGMENT_YOUNGTIMER_MIN_AGE`.
- `segment_computed` is derived from the age. A `segment_override` (with a required
  `segment_override_reason`) wins, and `segment_effective` is the segment that is used.
- A car with no year has no segment. It is not sent to AutoUncle, and the output says
  that a year is missing.

```bash
uv run apex-mr classify-vehicles [--dry-run] [--year 2026]
uv run apex-mr classify-vehicles --vehicle-id 58 --override oldtimer --reason "..."
uv run apex-mr classify-vehicles --vehicle-id 58 --clear-override
```

## Policy (data: `routing.POLICY`)

| Segment | Primary | AutoUncle is asked | Fallback |
| --- | --- | --- | --- |
| oldtimer | market_comps | only with fewer than `MIN_COMPS` (3) comps in 36 months, and at most **once per calendar quarter** (a later month in the quarter reuses that value) | autouncle |
| youngtimer | market_comps | every month; both values are kept side by side | autouncle |
| modern_exclusive | autouncle | every month | market_comps |

A source **falls short** when:

- `market_comps`: fewer than `MIN_COMPS` comparables.
- `autouncle`: no row, a status other than `ok`, no EUR value, or a `precision_grade`
  listed in `AUTOUNCLE_LOW_PRECISION_GRADES`.

The primary source is used unless it falls short. If it does, the fallback is used
whenever it has a value, and the reason notes it when the fallback also falls short.
The primary is used anyway only as a last resort. Values are **never blended**: the
month's result is the primary source and its value (`value_used_eur`), with the other
source's value alongside (`other_value_eur`).

**Negative cache.** After a `no_valuation` from AutoUncle, the car is not sent again for
`NO_VALUATION_COOLDOWN_MONTHS` (3), in any segment. The cooldown is lifted at once when
the car's **input fingerprint** changes. The fingerprint is a SHA-256 hash of make,
model, variant, model year, first registration year, mileage and unit, and is stored on
each `vehicle_valuations` row.

## Settings

| Variable | Default | Note |
| --- | --- | --- |
| `APEX_VALUATION_MIN_COMPS` | 3 | Open question: placeholder until tuned on real data. |
| `APEX_VALUATION_COMPS_WINDOW_MONTHS` | 36 | |
| `APEX_NO_VALUATION_COOLDOWN_MONTHS` | 3 | |
| `AUTOUNCLE_LOW_PRECISION_GRADES` | empty | **Placeholder.** AutoUncle's precision scale isn't verified (docs/autouncle.md). While this is empty, "low precision" never triggers. |

## In the monthly job

`apex-mr valuations` routes each car before any request, and counts the cars it does not
send as `routed`. After the run, it writes one `valuation_decisions` row per car and
month with the decision, the reason and the combined result. Running the month again
rewrites that row.

```bash
uv run apex-mr valuations --explain [--month 2026-12] [--vehicle-id 58]
```

`--explain` prints the segment, the comparables (count and median), and the AutoUncle
decision (`call` / `skip` / `reuse`) with its reason. It sends no requests, writes
nothing and needs no key.

## UI

On the client page:

- each car card adds the segment label (Oldtimer / Youngtimer / Recent) to its subtitle;
- the car's detail page shows "Segment" and "Waardebron": the source used in the latest
  month and its value, with the other source's value "ter vergelijking".

# Belgian HICP: real values and real returns

`apex-mr refresh-hicp` loads Belgium's monthly all-items HICP from Eurostat into
`price_index`. With it, any EUR amount can be shown nominally and "in today's euros",
and a value change can be shown as both nominal and real return.

```python
from apex_market_reader.hicp import deflate, real_return

deflate(session, Decimal("98900"), dt.date(2025, 5, 17))        # -> real_eur, months, indices
real_return(session, 90000, dt.date(2020, 1, 15), 120000, dt.date(2026, 10, 1))
```

- `real = nominal_eur × HICP(target month) / HICP(price month)`. The target month
  defaults to the latest month available.
- A price or target month after the latest index month uses the latest index, and the
  result is `provisional`. So is any result that uses an estimated (`e`) or provisional
  (`p`) index value. `notes` says why.
- A month before the series starts (1996-01) raises `HicpError`.
- `real_return` gives the nominal %, the real % and the index values and months used.

## Verified Eurostat details (2026-12-04)

| Item | Value |
|---|---|
| Endpoint | `GET https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/{dataset}?lang=EN&...` (`APEX_EUROSTAT_BASE_URL`); JSON-stat 2.0, public, no key |
| Filters | any dimension as `&dim=code`; time with `sinceTimePeriod=`, `untilTimePeriod=`, `lastTimePeriod=N`, `time=` |
| Dataset | **`prc_hicp_minr`**. `prc_hicp_midx` from the brief is discontinued: it is labelled "(1996-2025)", was last updated 2026-02-06, and points to `prc_hicp_minr` (`APEX_HICP_DATASET`) |
| Dimensions | `freq=M`, `unit`, `coicop18`, `geo=BE`, `time` (`YYYY-MM`) |
| All-items | `coicop18=TOTAL`. `coicop=CP00` belongs to the old dataset |
| Units | `I25` "Index, 2025=100", `I15` "Index, 2015=100", plus rates of change (`RCH_M`, `RCH_A`, `RCH_MV12MAVR`) |
| Base year | Not hardcoded. Every unit is requested and the index unit with the most recent base is used. Today that is 2025 (`I25`; the 2025 average is exactly 100.00) |
| Flags | `status` per value, labels in `extension.status.label`. Seen: `e` = estimated (the latest month) |
| Coverage | BE all-items 1996-01 … 2026-11 (371 months) |
| Release timing | Observed only: the response stamped 2026-12-01 already held November 2026 as an estimate. No release calendar was read |

## Refresh

- The first run fetches the full series. Later runs fetch from 12 months before the
  last stored month, so the last 13 months are always re-read, and values or flags
  Eurostat revised are updated.
- If the most recent base year changes (a rebase), the full series is fetched again
  and replaces the old one. Values of different bases are never mixed.
- Every response is kept in `price_index_fetches` (URL, HTTP status, Eurostat's
  `updated`, raw JSON), and each value points to its fetch.
- The client sends `APEX_USER_AGENT`, uses the HTTP timeout and retries 429/5xx with
  backoff (`apiclient.py`, shared with the FX client).

`cpi_index` (an earlier placeholder, never filled) is not used. `price_index` replaces it.

## Schedule

There is no scheduler in the repository. Run from cron on the 20th of each month at
07:00 Brussels time, after Eurostat's monthly release:

```cron
CRON_TZ=Europe/Brussels
0 7 20 * * cd /srv/apexmarketreader && uv run apex-mr refresh-hicp >> logs/hicp.log 2>&1
```

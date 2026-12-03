# Watchlist

The watchlist is the list of vehicle models APEX Market Reader collects listings and
results for. Every source and ingest path uses it, so requests (paid API calls, page
fetches) are only spent on models that matter.

The list is **data, not code**: it lives in [`config/watchlist.yaml`](../config/watchlist.yaml).
Adding, removing or tuning a model is an edit to that file followed by `apex-mr rematch`.
No code change is needed. Bump `version` when you change the matching rules, because
observations record which version matched them.

```bash
uv run apex-mr watchlist list
uv run apex-mr watchlist match "1995 Porsche 911 Carrera 2 (993)" --year 1995
uv run apex-mr rematch [--source NAME]
```

`watchlist match` prints the result and every candidate with the reason it matched or
was rejected, for example `- porsche-911-996-carrera-2-3-4: excluded by 'turbo'`. It
exits with 0 on a match and 1 otherwise.

## File format

```yaml
version: 1          # integer >= 1; stored on every observation and ingest run
updated: 2026-12-03 # optional
entries:
  - id: porsche-911-993            # slug, unique, at most 80 characters
    make: Porsche
    make_aliases: []               # optional: other spellings of the make (VW, Acura, ...)
    model: 911 (993)               # display name
    variants:                      # optional flags inside the entry (not separate entries)
      - {id: turbo, name: Turbo, keywords: [Turbo]}
    year_from: 1994                # inclusive
    year_to: 1998                  # inclusive
    tier: B                        # A, B, C or D
    priority: 1                    # 1 every run, 2 weekly, 3 monthly
    aliases: ["993"]               # at least one must appear
    include_keywords: []           # if set, at least one must appear
    exclude_keywords: [Backdate]   # none may appear
    notes: ...
    source_refs: [internal report Dec 2026]
```

The loader (`watchlist.load_watchlist`) validates strictly and **fails loudly**: an
unknown field, a bad tier or priority, `year_from` after `year_to`, a repeated id, an
empty alias list or an alias that is also an exclude keyword stops the command with a
message naming the file, the entry and the field. Quote numeric aliases (`"964"`), or
YAML reads them as numbers and validation rejects them.

## Matching

`match_watchlist(make, model, variant, year, title) -> entry | None`:

1. All text (make, model, variant, title) is normalised: lower case, accents removed,
   punctuation turned into spaces. `GT-R` = `gt r`, `2.7` = `2 7`, `Flügeltürer` =
   `flugelturer`. Phrases match as whole words, so `M3` does not match inside `M30`.
2. The make (or a make alias) and at least one alias must appear.
3. The year is the `year` argument, else a year at the start of the title
   ("1995 Porsche ..."). If there is a year, it must be inside `year_from`..`year_to`.
   With no year at all, the year check is skipped.
4. If the entry has include keywords, one must appear. No exclude keyword may appear.
5. If several entries match, the one whose matching alias is longest wins. Two equally
   specific matches are ambiguous and give **no match**: the matcher never guesses.
6. The first variant whose keyword appears is recorded as `watchlist_variant`.

At normalise time the CSV `body_style` takes the place of the title, so a row with model
`300 SL` and body style `Roadster` matches the roadster entry.

Choices in the current file:

- **300 SL** and **F430** are two entries each (Gullwing / Roadster, coupé / Spider),
  which brings the list to 25 entries. A bare "300 SL" with no body style is not
  matched. The F430 Scuderia and the Scuderia Spider 16M are variant flags.
- The 996 entry is the Carrera 2 3.4 only: Turbo, GT2, GT3, Targa, Carrera 4 and 3.6
  are excluded.
- Golf GTI Mk2 excludes every other generation by name (Mk1, Mk7, Golf IV, ...) as well
  as by year.
- Backdates, restomods, replicas and recreations are excluded where they are common.

## What uses it

| Path | Behaviour |
|---|---|
| Every normalise (CSV import, `ingest`, `reparse`, `renormalise`) | Sets `observations.watchlist_id`, `watchlist_version` and `watchlist_variant`. |
| `apex-mr rematch` | Recomputes those three columns for stored observations from their normalised fields. It does not parse raw data and makes no requests. |
| Query sources (`supports_queries = True`, e.g. an API with search parameters) | Requests are built only from watchlist entries, as planned below. They are never asked for everything. |
| CSV and bulk sources | Everything is ingested and marked matched or unmatched (`records_matched` / `records_unmatched` in the run log). |
| `ONLY_WATCHLIST` | When on, a record that matches no entry gets no observation. Its raw document is kept with `normalisation_status = 'skipped'`, so nothing fetched is ever dropped, and a later `reparse` after a watchlist change picks it up. |

`ONLY_WATCHLIST` is `APEX_ONLY_WATCHLIST` in `.env` (all settings carry the `APEX_`
prefix). Unset, it is on for paid sources (`paid = True` on the adapter) and off for the
rest. `true` or `false` forces it for every source; `apex-mr ingest --only-watchlist` /
`--no-only-watchlist` overrides it for one run.

## Request budget and cadence

Every run that fetches over HTTP has a request budget: `APEX_MAX_REQUESTS_PER_RUN`
(default 20), or the source's entry in `APEX_MAX_REQUESTS_PER_RUN_BY_SOURCE` (JSON,
keyed on the adapter name), or `apex-mr ingest --max-requests N`. The HTTP client stops
at the budget (`BudgetExhausted`). The run is then logged as `partial` with the error
"request budget of N reached". Cached answers do not count.

For query sources, the planner (`sources/planner.py`) decides which entries to ask
about:

| Priority | Asked |
|---|---|
| 1 | every run |
| 2 | when last asked 7 days ago or more |
| 3 | when last asked 30 days ago or more |

(A run may start up to an hour early and still count as due.) Due entries are taken in
priority order. Within a priority, the least recently asked comes first, so a small
budget still rotates through all of them. Planning stops when the budget is used up
(one request is kept back for robots.txt). The rest wait for the next run. "Last asked"
comes from `ingest_runs.queries` of earlier runs for the same source.

The run log (`ingest_runs`) records the plan against what was spent:

| Column | Meaning |
|---|---|
| `watchlist_version` | The watchlist used. |
| `request_budget` | The cap for this run. |
| `requests_planned` | Requests the planner expected to spend (query sources). |
| `http_requests` | Requests actually sent. |
| `queries` | `[{"watchlist_id", "requests"}]`: one row per entry asked about, with the requests it cost. |
| `records_matched`, `records_unmatched`, `records_skipped` | The watchlist outcome per record. |

`apex-mr ingest` prints the same figures:
`requests: budget X, planned Y, spent Z`.

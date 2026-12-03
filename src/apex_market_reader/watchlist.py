"""The watchlist: which vehicle models APEX Market Reader collects data for.

The list itself is data (``config/watchlist.yaml``, see ``docs/watchlist.md``); this
module loads it with strict validation and matches records against it.

Matching compares text case-, accent- and punctuation-insensitively, as whole words
("GT-R" = "gt r", "2.7" = "2 7", "Flügeltürer" = "flugelturer"). An entry matches a
record when its make (or a make alias) and one of its aliases appear, the year is inside
its bounds, at least one include keyword appears (if it has any) and no exclude keyword
does. When several entries match, the one with the longest alias wins; two equally
specific matches are ambiguous and give no match rather than a guess.
"""

import datetime as dt
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from apex_market_reader.config import get_settings

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

SLUG = r"^[a-z0-9]+(-[a-z0-9]+)*$"
TIERS = ("A", "B", "C", "D")


class WatchlistError(ValueError):
    """The watchlist file cannot be used. ``str(err)`` names the file and the entry."""


def normalise_text(value: str | None) -> str:
    """Lower case, no accents, punctuation as spaces, single spaces."""
    if not value:
        return ""
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^0-9a-z]+", " ", plain).split())


def _contains(haystack: str, phrase: str) -> bool:
    """Whole-word phrase containment on normalised text."""
    return bool(phrase) and f" {phrase} " in f" {haystack} "


def _phrases(values: Iterable[str], field: str) -> list[str]:
    out = []
    for value in values:
        norm = normalise_text(value)
        if not norm:
            raise ValueError(f"{field}: {value!r} is empty once normalised")
        out.append(norm)
    return out


class Variant(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=SLUG)
    name: str = Field(min_length=1)
    keywords: list[str] = Field(min_length=1)

    @field_validator("keywords")
    @classmethod
    def _check_keywords(cls, v: list[str]) -> list[str]:
        _phrases(v, "keywords")
        return v


class WatchlistEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=SLUG, max_length=80)
    make: str = Field(min_length=1)
    make_aliases: list[str] = Field(default_factory=list)
    model: str = Field(min_length=1)
    variants: list[Variant] = Field(default_factory=list)
    year_from: int = Field(ge=1885, le=2100)
    year_to: int = Field(ge=1885, le=2100)
    tier: Literal["A", "B", "C", "D"]
    priority: Literal[1, 2, 3]
    aliases: list[str] = Field(min_length=1)
    include_keywords: list[str] = Field(default_factory=list)
    exclude_keywords: list[str] = Field(default_factory=list)
    notes: str | None = None
    source_refs: list[str] = Field(default_factory=list)

    @field_validator("make_aliases", "aliases", "include_keywords", "exclude_keywords")
    @classmethod
    def _check_phrases(cls, v: list[str]) -> list[str]:
        _phrases(v, "phrase")
        return v

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.year_from > self.year_to:
            raise ValueError(f"year_from {self.year_from} is after year_to {self.year_to}")
        ids = [v.id for v in self.variants]
        if len(set(ids)) != len(ids):
            raise ValueError("variant ids repeat")
        clash = set(_phrases(self.aliases, "aliases")) & set(
            _phrases(self.exclude_keywords, "exclude_keywords")
        )
        if clash:
            raise ValueError(f"alias(es) also excluded: {', '.join(sorted(clash))}")
        return self

    # Normalised forms, computed on use (the model is frozen and small).
    @property
    def makes(self) -> list[str]:
        return [normalise_text(m) for m in (self.make, *self.make_aliases)]

    @property
    def label(self) -> str:
        return f"{self.make} {self.model}"


class Watchlist(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = Field(ge=1)
    updated: dt.date | None = None
    entries: list[WatchlistEntry] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> Self:
        seen: set[str] = set()
        for e in self.entries:
            if e.id in seen:
                raise ValueError(f"entry id {e.id!r} repeats")
            seen.add(e.id)
        return self

    def by_id(self) -> dict[str, WatchlistEntry]:
        return {e.id: e for e in self.entries}

    def by_priority(self) -> list[WatchlistEntry]:
        return sorted(self.entries, key=lambda e: (e.priority, e.tier, e.id))


def _describe(exc: ValidationError, raw: object) -> str:
    entries = raw.get("entries") if isinstance(raw, dict) else None
    lines = []
    for err in exc.errors():
        loc = list(err["loc"])
        where = ".".join(str(p) for p in loc) or "file"
        if len(loc) >= 2 and loc[0] == "entries" and isinstance(loc[1], int):
            entry = entries[loc[1]] if isinstance(entries, list) and loc[1] < len(entries) else {}
            name = entry.get("id", "?") if isinstance(entry, dict) else "?"
            where = f"entry {loc[1]} ({name})" + "".join(f".{p}" for p in loc[2:])
        lines.append(f"{where}: {err['msg'].removeprefix('Value error, ')}")
    return "; ".join(lines)


def load_watchlist(path: Path) -> Watchlist:
    """Load and validate a watchlist file. Raises :class:`WatchlistError` on any problem."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise WatchlistError(f"cannot read {path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise WatchlistError(f"{path} is not valid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise WatchlistError(f"{path}: expected a mapping with 'version' and 'entries'")
    try:
        return Watchlist.model_validate(raw)
    except ValidationError as exc:
        raise WatchlistError(f"{path}: {_describe(exc, raw)}") from exc


@lru_cache
def get_watchlist(path: Path | None = None) -> Watchlist:
    """The configured watchlist (``APEX_WATCHLIST_PATH``), loaded once per process."""
    return load_watchlist(path or get_settings().apex_watchlist_path)


# --------------------------------------------------------------------------- matching


@dataclass(frozen=True)
class Candidate:
    """How one entry fared against a record (for `watchlist match` and the tests)."""

    entry: WatchlistEntry
    alias: str  # the normalised alias that hit
    ok: bool
    reason: str
    variant: Variant | None = None


@dataclass(frozen=True)
class Match:
    entry: WatchlistEntry
    alias: str
    variant: Variant | None


_LEADING_YEAR = re.compile(r"^\s*(18[89]\d|19\d\d|20\d\d)\b")


def _year(year: int | None, title: str | None) -> int | None:
    if year is not None:
        return year
    found = _LEADING_YEAR.match(title or "")  # only a year at the start: "1995 Porsche ..."
    return int(found.group(1)) if found else None


def explain(
    make: str | None,
    model: str | None,
    variant: str | None,
    year: int | None,
    title: str | None,
    watchlist: Watchlist | None = None,
) -> list[Candidate]:
    """Every entry whose make and an alias appear, with whether it matches and why."""
    wl = watchlist or get_watchlist()
    hay = normalise_text(" ".join(p for p in (make, model, variant, title) if p))
    year = _year(year, title)
    out: list[Candidate] = []
    for entry in wl.entries:
        if not any(_contains(hay, m) for m in entry.makes):
            continue
        hits = [a for a in _phrases(entry.aliases, "aliases") if _contains(hay, a)]
        if not hits:
            continue
        alias = max(hits, key=len)
        found_variant = next(
            (
                v
                for v in entry.variants
                if any(_contains(hay, k) for k in _phrases(v.keywords, "keywords"))
            ),
            None,
        )
        excluded = [k for k in _phrases(entry.exclude_keywords, "exclude") if _contains(hay, k)]
        includes = _phrases(entry.include_keywords, "include")
        if year is not None and not entry.year_from <= year <= entry.year_to:
            ok, reason = False, f"year {year} outside {entry.year_from}-{entry.year_to}"
        elif excluded:
            ok, reason = False, f"excluded by {excluded[0]!r}"
        elif includes and not any(_contains(hay, k) for k in includes):
            ok, reason = False, f"needs one of: {', '.join(entry.include_keywords)}"
        else:
            ok, reason = True, f"alias {alias!r}" + ("" if year is not None else " (no year)")
        out.append(Candidate(entry, alias, ok, reason, found_variant if ok else None))
    return out


def find_match(
    make: str | None,
    model: str | None,
    variant: str | None,
    year: int | None,
    title: str | None,
    watchlist: Watchlist | None = None,
) -> Match | None:
    """The best-matching entry with the alias and variant that matched, or ``None``."""
    ok = [c for c in explain(make, model, variant, year, title, watchlist) if c.ok]
    if not ok:
        return None
    ok.sort(key=lambda c: (-len(c.alias), c.entry.priority, c.entry.id))
    if len(ok) > 1 and len(ok[0].alias) == len(ok[1].alias):
        return None  # two equally specific entries: ambiguous, never guess
    best = ok[0]
    return Match(best.entry, best.alias, best.variant)


def match_watchlist(
    make: str | None,
    model: str | None,
    variant: str | None,
    year: int | None,
    title: str | None,
    watchlist: Watchlist | None = None,
) -> WatchlistEntry | None:
    """The watchlist entry this record belongs to, or ``None``."""
    found = find_match(make, model, variant, year, title, watchlist)
    return found.entry if found else None


def match_fields(
    make: str | None,
    model: str | None,
    variant: str | None,
    body_style: str | None,
    model_year: int | None,
    first_registration_year: int | None = None,
    watchlist: Watchlist | None = None,
) -> dict[str, object]:
    """The ``watchlist_*`` columns of an observation with these values.

    Used at normalise time and by ``apex-mr rematch``, so both give the same answer.
    The body style takes the place of a title ("Roadster", "Coupé").
    """
    wl = watchlist or get_watchlist()
    found = find_match(make, model, variant, model_year or first_registration_year, body_style, wl)
    return {
        "watchlist_id": found.entry.id if found else None,
        "watchlist_version": wl.version,
        "watchlist_variant": found.variant.id if found and found.variant else None,
    }


@dataclass
class RematchSummary:
    total: int = 0
    matched: int = 0
    unmatched: int = 0
    changed: int = 0
    by_entry: dict[str, int] | None = None


def rematch(
    session: "Session", source_name: str | None = None, watchlist: Watchlist | None = None
) -> RematchSummary:
    """Recompute ``watchlist_*`` on stored observations (all, or one source's). Commits.

    Reads only the normalised columns: no raw data is parsed and nothing is fetched.
    """
    from sqlalchemy import select

    from apex_market_reader.models import Observation, Source

    wl = watchlist or get_watchlist()
    query = select(Observation).order_by(Observation.id)
    if source_name is not None:
        source_id = session.scalar(select(Source.id).where(Source.name == source_name))
        if source_id is None:
            raise LookupError(f"unknown source {source_name!r}")
        query = query.where(Observation.source_id == source_id)
    summary = RematchSummary(by_entry={})
    for obs in session.scalars(query):
        fields = match_fields(
            obs.make,
            obs.model,
            obs.variant,
            obs.body_style,
            obs.model_year,
            obs.first_registration_year,
            wl,
        )
        summary.total += 1
        if (obs.watchlist_id, obs.watchlist_variant, obs.watchlist_version) != (
            fields["watchlist_id"],
            fields["watchlist_variant"],
            fields["watchlist_version"],
        ):
            summary.changed += 1
            for key, value in fields.items():
                setattr(obs, key, value)
        entry_id = fields["watchlist_id"]
        if entry_id is None:
            summary.unmatched += 1
        else:
            summary.matched += 1
            assert summary.by_entry is not None
            summary.by_entry[str(entry_id)] = summary.by_entry.get(str(entry_id), 0) + 1
    session.commit()
    return summary

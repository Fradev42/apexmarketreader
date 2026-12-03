"""The source registry: which auction sources may be fetched automatically, and why.

This is the machine-readable twin of the research table in ``docs/sources.md``; keep the
two in step. Every HTTP adapter must have an entry here under its ``name``, and the
runner and the CLI refuse to fetch unless :func:`fetch_refusal` returns ``None``:

* ``excluded``     - robots.txt or the terms rule automated access out. Always refused,
                     whatever ``permission`` says: once permission or a licence covers
                     the source, change its status and reason here (and in the docs).
* ``unverified``   - robots.txt and/or the terms could not be read.
* ``not_eligible`` - checked, but something still stands in the way (see ``reason``).
* ``eligible``     - robots.txt and terms both checked and both allow it.

``unverified`` and ``not_eligible`` sources may be fetched only with ``permission``
``granted`` or ``licence``. Record only what was actually read, with the date.
"""

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum


class SourceStatus(StrEnum):
    EXCLUDED = "excluded"
    UNVERIFIED = "unverified"
    NOT_ELIGIBLE = "not_eligible"
    ELIGIBLE = "eligible"


class Permission(StrEnum):
    NONE = "none"
    REQUESTED = "requested"
    GRANTED = "granted"  # written permission from the source
    LICENCE = "licence"  # a licensed feed or API


@dataclass(frozen=True)
class RegistryEntry:
    key: str  # the name used on the command line: apex-mr ingest <key>
    name: str  # sources.name
    site: str
    status: SourceStatus
    reason: str
    robots_checked_at: dt.date | None = None
    terms_checked_at: dt.date | None = None
    permission: Permission = Permission.NONE


class RegistryError(ValueError):
    """The registry contradicts its own rules."""


CHECKED = dt.date(2026, 12, 3)
_NOT_RETRIEVED = "robots.txt and terms of use could not be retrieved"

ENTRIES: tuple[RegistryEntry, ...] = (
    RegistryEntry(
        "artcurial",
        "Artcurial",
        "artcurial.com",
        SourceStatus.EXCLUDED,
        "robots.txt disallows /motorcars, /en/motorcars and /fr/motorcars for User-agent *",
        robots_checked_at=CHECKED,
    ),
    RegistryEntry(
        "catawiki",
        "Catawiki",
        "catawiki.com",
        SourceStatus.EXCLUDED,
        "General Terms (valid from 2026-09-15), Article 9, prohibit scraping the website",
        terms_checked_at=CHECKED,
    ),
    RegistryEntry(
        "gooding",
        "Gooding Christie's",
        "goodingco.com",
        SourceStatus.NOT_ELIGIBLE,
        "robots.txt allows everything, but the terms of use could not be retrieved",
        robots_checked_at=CHECKED,
    ),
    RegistryEntry(
        "rm-sothebys", "RM Sotheby's", "rmsothebys.com", SourceStatus.UNVERIFIED, _NOT_RETRIEVED
    ),
    RegistryEntry("bonhams", "Bonhams", "bonhams.com", SourceStatus.UNVERIFIED, _NOT_RETRIEVED),
    RegistryEntry(
        "broad-arrow",
        "Broad Arrow",
        "broadarrowauctions.com",
        SourceStatus.UNVERIFIED,
        _NOT_RETRIEVED,
    ),
    RegistryEntry(
        "collecting-cars",
        "Collecting Cars",
        "collectingcars.com",
        SourceStatus.UNVERIFIED,
        _NOT_RETRIEVED,
    ),
    RegistryEntry(
        "bring-a-trailer",
        "Bring a Trailer",
        "bringatrailer.com",
        SourceStatus.UNVERIFIED,
        _NOT_RETRIEVED,
    ),
)


def validate(entries: tuple[RegistryEntry, ...]) -> dict[str, RegistryEntry]:
    """Index the entries by key, refusing a registry that breaks its own rules."""
    out: dict[str, RegistryEntry] = {}
    for e in entries:
        if e.key in out:
            raise RegistryError(f"duplicate registry key {e.key!r}")
        if not e.reason.strip():
            raise RegistryError(f"{e.key}: a reason is required")
        if e.status is SourceStatus.ELIGIBLE and (
            e.robots_checked_at is None or e.terms_checked_at is None
        ):
            raise RegistryError(
                f"{e.key}: eligible needs both robots_checked_at and terms_checked_at"
            )
        out[e.key] = e
    return out


REGISTRY: Mapping[str, RegistryEntry] = validate(ENTRIES)


def fetch_refusal(entry: RegistryEntry | None, key: str = "") -> str | None:
    """Why fetching from this source is refused, or ``None`` when it is allowed."""
    if entry is None:
        return f"{key or 'this source'} is not in the source registry (sources/registry.py)"
    if entry.status is SourceStatus.EXCLUDED:
        return f"excluded: {entry.reason}"
    if entry.status is SourceStatus.ELIGIBLE:
        return None
    if entry.permission in (Permission.GRANTED, Permission.LICENCE):
        return None
    label = entry.status.value.replace("_", " ")
    return f"{label}: {entry.reason} (permission: {entry.permission.value})"

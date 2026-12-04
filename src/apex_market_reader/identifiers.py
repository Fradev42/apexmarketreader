"""Vehicle identifiers: normalise, classify (vin17 / chassis / unknown) and offline hints.

Pure functions, no I/O. The 17-character VIN (ISO 3779) is used from about 1981; before
that every maker had its own chassis-number scheme, which cannot be decoded generically.

The check digit (position 9) is mandatory in North America only. European makers often
put a filler (``Z``) or another character there, so a check-digit mismatch is reported
as information and never makes a European VIN invalid.
"""

import re
from dataclasses import dataclass

from apex_market_reader.enums import IdentifierType

VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")  # no I, O or Q
_STRIP = re.compile(r"[\s\-./]+")

_TRANSLIT = {
    **{str(d): d for d in range(10)},
    **dict(zip("ABCDEFGH", range(1, 9), strict=True)),
    **dict(zip("JKLMN", range(1, 6), strict=True)),
    "P": 7,
    "R": 9,
    **dict(zip("STUVWXYZ", range(2, 10), strict=True)),
}
_WEIGHTS = (8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2)
# Position 10: a 30-year cycle starting at A = 1980 (and 2010). I, O, Q, U, Z and 0 are
# never used there.
_YEAR_CODES = "ABCDEFGHJKLMNPRSTVWXY123456789"

# A small table of well-known World Manufacturer Identifiers (positions 1-3). A hint for
# comparison only: makers own several WMIs and the list is deliberately short.
WMI: dict[str, tuple[str, str]] = {
    "WP0": ("Porsche", "Germany"),
    "WP1": ("Porsche", "Germany"),
    "WDB": ("Mercedes-Benz", "Germany"),
    "WDD": ("Mercedes-Benz", "Germany"),
    "WBA": ("BMW", "Germany"),
    "WBS": ("BMW", "Germany"),  # BMW M
    "WAU": ("Audi", "Germany"),
    "WVW": ("Volkswagen", "Germany"),
    "ZFF": ("Ferrari", "Italy"),
    "ZAR": ("Alfa Romeo", "Italy"),
    "ZLA": ("Lancia", "Italy"),
    "ZFA": ("Fiat", "Italy"),
    "ZHW": ("Lamborghini", "Italy"),
    "ZAM": ("Maserati", "Italy"),
    "SAJ": ("Jaguar", "United Kingdom"),
    "SAL": ("Land Rover", "United Kingdom"),
    "SCF": ("Aston Martin", "United Kingdom"),
    "SCC": ("Lotus", "United Kingdom"),
    "SCB": ("Bentley", "United Kingdom"),
    "SCA": ("Rolls-Royce", "United Kingdom"),
    "VF1": ("Renault", "France"),
    "VF3": ("Peugeot", "France"),
    "VF7": ("Citroën", "France"),
    "YV1": ("Volvo", "Sweden"),
    "1HG": ("Honda", "United States"),
    "JHM": ("Honda", "Japan"),
}


def normalise(raw: str | None) -> str | None:
    """Upper case, spaces, dashes, dots and slashes removed; None when nothing is left."""
    if raw is None:
        return None
    out = _STRIP.sub("", raw).upper()
    return out or None


def classify(raw: str | None) -> tuple[IdentifierType, str | None]:
    """(type, normalised): 17 valid characters is a VIN, anything else a chassis number."""
    norm = normalise(raw)
    if norm is None:
        return IdentifierType.UNKNOWN, None
    if VIN_RE.match(norm):
        return IdentifierType.VIN17, norm
    return IdentifierType.CHASSIS, norm


def check_digit(vin: str) -> str:
    """The expected position-9 character of a VIN (``0``-``9`` or ``X``)."""
    total = sum(_TRANSLIT[c] * w for c, w in zip(vin, _WEIGHTS, strict=True))
    rem = total % 11
    return "X" if rem == 10 else str(rem)


def model_year_candidates(vin: str) -> list[int]:
    """Years position 10 can stand for (a hint only: it repeats every 30 years and many
    European VINs before 2000 did not use it)."""
    idx = _YEAR_CODES.find(vin[9])
    return [] if idx < 0 else [1980 + idx, 2010 + idx]


@dataclass(frozen=True)
class OfflineFacts:
    wmi: str
    make: str | None
    country: str | None
    check_digit_expected: str
    check_digit_ok: bool
    model_year_candidates: list[int]

    def as_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "wmi": self.wmi,
            "check_digit_expected": self.check_digit_expected,
            "check_digit_ok": self.check_digit_ok,
            "model_year_candidates": self.model_year_candidates,
        }
        if self.make:
            out["make"] = self.make
        if self.country:
            out["plant_country"] = self.country
        return out


def offline_facts(vin: str) -> OfflineFacts:
    """What can be read from a VIN without any lookup."""
    make, country = WMI.get(vin[:3], (None, None))
    expected = check_digit(vin)
    return OfflineFacts(
        wmi=vin[:3],
        make=make,
        country=country,
        check_digit_expected=expected,
        check_digit_ok=vin[8] == expected,
        model_year_candidates=model_year_candidates(vin),
    )

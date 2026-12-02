"""Make and model name normalisation.

Deliberately small. To grow it, add entries to ``CANONICAL_MAKES`` (official spelling),
``MAKE_ALIASES`` (common variants) or ``MODEL_ALIASES``; keys are compared after
lower-casing and collapsing whitespace. Re-run ``apex-mr renormalise`` afterwards.
"""

import re

# Official spellings, so "bmw" becomes "BMW" and "de tomaso" becomes "De Tomaso".
CANONICAL_MAKES: tuple[str, ...] = (
    "AC",
    "Alfa Romeo",
    "Alpine",
    "Aston Martin",
    "Austin-Healey",
    "Bentley",
    "BMW",
    "Bugatti",
    "Citroën",
    "De Tomaso",
    "Ferrari",
    "Ford",
    "Jaguar",
    "Lamborghini",
    "Lancia",
    "Land Rover",
    "Lotus",
    "Maserati",
    "McLaren",
    "Mercedes-Benz",
    "MG",
    "Porsche",
    "Rolls-Royce",
    "Triumph",
    "TVR",
    "Volkswagen",
)

MAKE_ALIASES: dict[str, str] = {
    "alfa": "Alfa Romeo",
    "aston": "Aston Martin",
    "austin healey": "Austin-Healey",
    "citroen": "Citroën",
    "detomaso": "De Tomaso",
    "mercedes": "Mercedes-Benz",
    "mercedes benz": "Mercedes-Benz",
    "merc": "Mercedes-Benz",
    "rolls royce": "Rolls-Royce",
    "vw": "Volkswagen",
}

# (canonical make, lower-cased model) -> canonical model.
MODEL_ALIASES: dict[tuple[str, str], str] = {
    ("Mercedes-Benz", "300sl"): "300 SL",
    ("Mercedes-Benz", "280sl"): "280 SL",
    ("Jaguar", "e type"): "E-Type",
    ("Jaguar", "etype"): "E-Type",
    ("Volkswagen", "kafer"): "Beetle",
    ("Volkswagen", "käfer"): "Beetle",
}

_WS = re.compile(r"\s+")


def collapse_ws(value: str) -> str:
    return _WS.sub(" ", value).strip()


def _key(value: str) -> str:
    return collapse_ws(value).casefold()


_CANONICAL_BY_KEY: dict[str, str] = {_key(m): m for m in CANONICAL_MAKES}
_CANONICAL_BY_KEY.update({_key(alias): canonical for alias, canonical in MAKE_ALIASES.items()})
_MODEL_BY_KEY: dict[tuple[str, str], str] = {
    (make, _key(model)): canonical for (make, model), canonical in MODEL_ALIASES.items()
}


def _tidy_case(value: str) -> str:
    """Leave mixed case alone; title-case input that is all-lower or all-upper."""
    if value.islower() or value.isupper():
        return value.title()
    return value


def normalise_make(raw: str) -> str:
    cleaned = collapse_ws(raw)
    key = cleaned.casefold()
    if key in _CANONICAL_BY_KEY:
        return _CANONICAL_BY_KEY[key]
    # Also try with hyphens treated as spaces ("Rolls-Royce" vs "rolls royce").
    dehyphened = key.replace("-", " ")
    if dehyphened in _CANONICAL_BY_KEY:
        return _CANONICAL_BY_KEY[dehyphened]
    return _tidy_case(cleaned)


def normalise_model(make: str, raw: str) -> str:
    """Model names are kept as written (they carry meaningful case, e.g. "SL", "GTB")
    apart from whitespace, unless an alias exists for the make."""
    cleaned = collapse_ws(raw)
    return _MODEL_BY_KEY.get((make, cleaned.casefold()), cleaned)

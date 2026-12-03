"""Dutch (Flemish) wording for the pages: labels for statuses and simple plurals.

Numbers, percentages, dates and amounts are written by ``formatting.py``. Code and
identifiers stay English; only what a reader sees is Dutch.
"""

from apex_market_reader.enums import (
    AdviceType,
    HoldingStatus,
    RestorationStatus,
    ResultStatus,
    TriState,
)

RESULT_LABELS = {
    ResultStatus.SOLD: "Verkocht",
    ResultStatus.SOLD_AFTER_SALE: "Verkocht na veiling",
    ResultStatus.NOT_SOLD: "Niet verkocht",
    ResultStatus.WITHDRAWN: "Ingetrokken",
    ResultStatus.FOR_SALE: "Te koop",
    ResultStatus.UNKNOWN: "Onbekend",
}
HOLDING_STATUS_LABELS = {
    HoldingStatus.IN_COLLECTION: "In collectie",
    HoldingStatus.FOR_SALE: "Te koop",
    HoldingStatus.SOLD: "Verkocht",
}
ADVICE_LABELS = {
    AdviceType.KEEP: "Behouden",
    AdviceType.PLAN_MAINTENANCE: "Onderhoud plannen",
    AdviceType.CONSIDER_SELLING: "Verkoop overwegen",
    AdviceType.ACQUISITION_OPPORTUNITY: "Aankoop-opportuniteit",
}
TRISTATE_LABELS = {TriState.YES: "Ja", TriState.NO: "Nee", TriState.UNKNOWN: "Onbekend"}
RESTORATION_LABELS = {
    RestorationStatus.CONCOURS: "Concoursstaat",
    RestorationStatus.ORIGINAL: "Origineel",
    RestorationStatus.PARTIALLY_RESTORED: "Gedeeltelijk gerestaureerd",
    RestorationStatus.FULLY_RESTORED: "Volledig gerestaureerd",
    RestorationStatus.RESTOMOD: "Restomod",
    RestorationStatus.PROJECT: "Restauratieproject",
    RestorationStatus.UNKNOWN: "Onbekend",
}


def lots(n: int) -> str:
    return f"{n} {'lot' if n == 1 else 'lots'}"


def cars(n: int) -> str:
    return f"{n} {'wagen' if n == 1 else 'wagens'}"

"""Find amounts in generated HTML that do not go through the money helper."""

import re
from html.parser import HTMLParser

# A currency symbol or code next to a number: "€ 1.234", "GBP 98.500", "US$ 5", "CHF -3".
AMOUNT = re.compile(
    r"(?:€|£|US\$|JP¥|\b(?:EUR|GBP|USD|CHF|JPY)\b)[\s\u00a0]?[-\u2212+]?\d"
    r"|\d[\d.,]*[\s\u00a0]?(?:€|£)"
)
VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "source",
    "track",
    "wbr",
}


class _Scan(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[bool] = []  # per open element: is text inside it helper output?
        self.skip = 0  # inside <script>/<style>
        self.found: list[str] = []

    def _inside(self) -> bool:
        return any(self.stack)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        # The helper's output, a template it fills in, or the raw source row (shown
        # verbatim on purpose: stored source data is never reformatted).
        managed = "money" in classes or a.get("data-money-target") == "text" or "data-ruw" in a
        templated_attr = a.get("data-money-target")
        for name, value in attrs:
            if (
                value
                and name != templated_attr
                and not name.startswith("data-")
                and not self._inside()
                and AMOUNT.search(value)
            ):
                self.found.append(f"<{tag} {name}=...> {value[:80]}")
        if tag in ("script", "style"):
            self.skip += 1
        if tag not in VOID:
            self.stack.append(managed)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self.skip -= 1
        if tag not in VOID and self.stack:
            self.stack.pop()

    def handle_data(self, data: str) -> None:
        if self.skip or self._inside():
            return
        for m in AMOUNT.finditer(data):
            start = max(m.start() - 30, 0)
            self.found.append(data[start : m.end() + 20].replace("\n", " "))


def stray_amounts(html: str) -> list[str]:
    scan = _Scan()
    scan.feed(html)
    return scan.found

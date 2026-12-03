"""The shared page layout and the building blocks every page uses.

One base layout (:func:`page`): the top bar with the APEX logo (top left, links home),
the main navigation (Overzicht, Klanten, Markt, Systeem with a problem badge) with the
active page marked and, on the right, the status chip (:func:`status_chip`: when the data
was built and whether it is in order); then the content; then a calm footer (brand, data
date, Systeem).
Shared components: the tooltip (:func:`tooltip`), two non-interactive labels
(:func:`pill`, neutral; :func:`badge`, a status with a tone). Plus: KPI tiles, signed
deltas (sign + arrow + colour, never colour alone), the photo slot with its branded
placeholder, the value-over-time chart (server-rendered SVG with a data table fallback)
and allocation bars.

All visible text is Dutch. Styling lives in one stylesheet, ``assets/apex.css``, built
from ``static/apex-thema.css`` (brand tokens) + ``static/app.css`` (layout and
components) + ``static/markt.css`` (market charts and tables).
"""

import datetime as dt
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from html import escape
from pathlib import Path

from apex_market_reader.formatting import (
    format_date,
    format_datetime_local,
    format_datetime_short,
    format_datetime_utc,
    format_pct,
    format_pct_change,
    whole,
)
from apex_market_reader.money import (
    AGGREGATE,
    aggregate,
    axis_label,
    money,
    rates_script,
    titled,
)
from apex_market_reader.system_report import BuildStatus

LOGO_FILE = "assets/apex-logo.svg"  # the official logo: APEX | Collection Care, horizontal
FAVICON_FILE = "assets/apex-favicon.svg"  # its "A" on a rounded brand-green square
STYLESHEET = "assets/apex.css"
FORMAT_SCRIPT = "assets/opmaak.js"  # formatting (twin of formatting.py)
CURRENCY_SCRIPT = "assets/valuta.js"
# Runs in <head>, before anything is drawn: marks that JS runs (the currency setting is
# only shown then) and, when another currency was chosen before, hides the amounts until
# valuta.js has converted them, so EUR never flashes. A timer lifts that if it fails.
HEAD_SCRIPT = (
    "(function(){var d=document.documentElement;d.classList.add('js');"
    "try{var v=localStorage.getItem('apex-valuta');if(v&&v!=='EUR'){"
    "d.setAttribute('data-valuta-wacht','');"
    "setTimeout(function(){d.removeAttribute('data-valuta-wacht')},2000)}}catch(e){}"
    # A section drawer the reader closed stays closed (static/lade.js), without a flash.
    "try{if(localStorage.getItem('apex-lade')==='dicht')d.setAttribute('data-lade-dicht','')}"
    "catch(e){}})();"
)
# The logo's viewBox is 506.51 x 40.36.
LOGO_WIDTH, LOGO_HEIGHT = 507, 40

# Systeem ("is the data correct and fresh") is a menu item like the others; it carries the
# problem badge, and the status chip at the right of the top bar links there too.
SYSTEM = ("systeem", "Systeem", "systeem/")
NAV = (
    ("overzicht", "Overzicht", ""),
    ("klanten", "Klanten", "klanten/"),
    ("markt", "Markt", "markt/"),
    SYSTEM,
)
# How each status looks, everywhere it is shown (chip, badge, Samenvatting): a word, a
# badge tone and an icon, so colour is never the only signal.
STATUS_LOOK = {
    "ok": ("OK", "success", "\u2713"),
    "aandacht": ("Aandacht nodig", "warning", "!"),
    "fout": ("Fout", "error", "\u2715"),
}
# On a narrow screen the menu scrolls sideways; bring the current page's item into view.
MENU_SCRIPT = (
    "(function(){var a=document.querySelector('.hoofdmenu [aria-current]');"
    "if(a){var u=a.closest('ul');u.scrollLeft=Math.max(0,a.offsetLeft+a.offsetWidth-u.clientWidth)}"
    "})();"
)
# The age check of the status chip (static/status.js), inlined in every page.
STATUS_SCRIPT = (Path(__file__).parent / "static" / "status.js").read_text(encoding="utf-8")
# The section drawer (drawer_page), inlined on the pages that use it.
DRAWER_SCRIPT = (Path(__file__).parent / "static" / "lade.js").read_text(encoding="utf-8")


INFO_ICON = (
    '<svg class="info-icoon" viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" '
    'focusable="false" fill="none" stroke="currentColor" stroke-width="1.8" '
    'stroke-linecap="round"><circle cx="12" cy="12" r="9.5"/><path d="M12 11v6"/>'
    '<circle cx="12" cy="7.6" r="0.6" fill="currentColor"/></svg>'
)
# Tooltips open on hover and on keyboard focus with CSS alone (so without JS too). This
# adds what CSS cannot: Escape closes them (WCAG 1.4.13) and a tap toggles them on touch.
TOOLTIP_SCRIPT = (
    "(function(){var d=document;"
    "function tips(){return d.querySelectorAll('.tip')}"
    "d.addEventListener('keydown',function(e){if(e.key==='Escape')tips().forEach(function(t){"
    "t.removeAttribute('data-open');t.setAttribute('data-dicht','')})});"
    "d.addEventListener('focusin',function(e){var t=e.target.closest&&e.target.closest('.tip');"
    "if(t)t.removeAttribute('data-dicht')});"
    "d.addEventListener('pointerover',function(e){var t=e.target.closest&&"
    "e.target.closest('.tip');if(t)t.removeAttribute('data-dicht')});"
    "d.addEventListener('click',function(e){var k=e.target.closest&&e.target.closest('.tip-knop');"
    "tips().forEach(function(t){if(!k||k.parentNode!==t)t.removeAttribute('data-open')});"
    "if(k){var t=k.parentNode;t.removeAttribute('data-dicht');"
    "t.toggleAttribute('data-open')}})})();"
)


@dataclass(frozen=True)
class Chrome:
    """What the top bar and footer show; the same on every page of one build."""

    built_at: dt.datetime
    fonts: tuple[str, ...] = ()  # stylesheet hrefs of the self-hosted web fonts
    data_until: dt.date | None = None  # the latest sale or valuation date (footer)
    data_basis: str = ""  # which of the two it is, in words (footer tooltip)
    status: BuildStatus = field(default_factory=lambda: BuildStatus(0))  # header chip, badge
    warn_hours: int = 48  # the chip's age thresholds (config), read by static/status.js
    error_hours: int = 168


def tooltip(
    text: str,
    *,
    tip_id: str,
    label: str = "Meer uitleg",
    trigger: str = "",
    align: str = "rechts",
    html: bool = False,
) -> str:
    """A small accessible tooltip: a button (the ⓘ icon, or ``trigger`` HTML) described by
    a ``role="tooltip"`` text. It shows on hover and on keyboard focus, a tap toggles it,
    Escape closes it. ``align`` ("rechts"/"links") is the edge the bubble lines up with.
    ``label`` names an icon-only trigger for screen readers. ``html=True``: ``text`` is
    already safe HTML (e.g. an amount from the money helper, so it converts too)."""
    name = "" if trigger else f' aria-label="{escape(label)}"'
    kind = " tip-knop--tekst" if trigger else ""
    return (
        f'<span class="tip tip--{align}"><button type="button" class="tip-knop{kind}"{name} '
        f'aria-describedby="{tip_id}">{trigger or INFO_ICON}</button>'
        f'<span class="tip-tekst" role="tooltip" id="{tip_id}">{text if html else escape(text)}'
        "</span></span>"
    )


def unbroken(text: str) -> str:
    """Escaped text in which no hyphenated word ("Mercedes-Benz", "E-Type") can break at
    its hyphen: each such word sits in a nowrap span. Lines still break between words."""
    words = []
    for word in text.split(" "):
        safe = escape(word)
        words.append(f'<span class="nobr">{safe}</span>' if "-" in word else safe)
    return " ".join(words)


def monogram(make: str) -> str:
    """A small neutral 40 px disc with the make's initial: stands in for a car photo in
    compact lists while there is none (decorative; the row names the car)."""
    initial = escape((make.strip()[:1] or "?").upper())
    return f'<span class="monogram" aria-hidden="true">{initial}</span>'


def missing(why: str) -> str:
    """The one way to show a missing value: a muted dash that explains itself (hover, and
    for screen readers)."""
    return (
        f'<span class="leeg" title="{escape(why)}"><span aria-hidden="true">—</span>'
        f'<span class="visueel-verborgen">{escape(why)}</span></span>'
    )


def pill(text: str, title: str = "") -> str:
    """A quiet, non-interactive marker (``Fictieve voorbeeldklant``):
    muted text on a soft fill, no border, nothing that looks clickable."""
    t = f' title="{escape(title)}"' if title else ""
    return f'<span class="pill pill--neutral"{t}>{escape(text)}</span>'


STATUS_TONES = ("success", "warning", "error", "neutral")


def badge(text: str, tone: str, title: str = "") -> str:
    """A status label with a tone (success, warning, error, neutral): a soft fill, no
    border. The word itself carries the meaning; the colour only supports it."""
    if tone not in STATUS_TONES:
        raise ValueError(f"unknown badge tone {tone!r}")
    t = f' title="{escape(title)}"' if title else ""
    return f'<span class="badge badge--status badge--{tone}"{t}>{escape(text)}</span>'


def problem_badge(count: int, state: str) -> str:
    """``●2`` in the colour of ``state`` (aandacht / fout), with a visually hidden
    "(2 problemen)"; nothing when ``count`` is 0. The header badge and the section drawer
    use the same one."""
    if not count:
        return ""
    words = f"{count} {'probleem' if count == 1 else 'problemen'}"
    return (
        f'<span class="probleembadge" data-status="{state}" aria-hidden="true">'
        f'\u25cf{count}</span><span class="visueel-verborgen"> ({words})</span>'
    )


def status_chip(root: str, chrome: Chrome) -> str:
    """``Data · 3 dec. 18:10 ✓``: when the site was built and whether the data is in order,
    linking to Systeem. The state is set at build time; static/status.js can only raise it
    when the build is old."""
    st = chrome.status
    label, _tone, icon = STATUS_LOOK[st.state]
    built = chrome.built_at.astimezone(dt.UTC)
    explain = f"Gegevens opgebouwd op {format_datetime_local(built)}"
    explain += " \u00b7 " + ("; ".join(st.reasons) if st.reasons else "alles in orde")
    return (
        f'<a class="statuschip" href="{root}{SYSTEM[2]}" data-status="{st.state}" '
        f'data-built-at="{built.strftime("%Y-%m-%dT%H:%M:%SZ")}" '
        f'data-warn-after-hours="{chrome.warn_hours}" '
        f'data-error-after-hours="{chrome.error_hours}" '
        f'title="{escape(explain)}" aria-label="{escape(f"Status: {label}. {explain}")}">'
        f'<span class="statuschip-tekst">Data \u00b7 {format_datetime_short(built)}</span>'
        f'<span class="statuschip-icoon" aria-hidden="true">{icon}</span></a>'
    )


def _topbar(root: str, active: str, chrome: Chrome) -> str:
    items = []
    for key, label, href in NAV:
        current = ' aria-current="page"' if key == active else ""
        extra = problem_badge(chrome.status.issues, chrome.status.state) if key == SYSTEM[0] else ""
        items.append(f'<li><a href="{f"{root}{href}" or "./"}"{current}>{label}{extra}</a></li>')
    # The right-hand group: the chip now; room for a search control later.
    return f"""<header class="topbalk">
<div class="wrap topbalk-in">
<a class="merk" href="{root or "./"}"><picture>
  <source media="(max-width: 40em)" srcset="{root}{FAVICON_FILE}" width="64" height="64">
  <img src="{root}{LOGO_FILE}" alt="APEX Collection Care — naar het overzicht"
  width="{LOGO_WIDTH}" height="{LOGO_HEIGHT}"></picture></a>
<nav class="hoofdmenu" aria-label="Hoofdmenu"><ul>{"".join(items)}</ul></nav>
<div class="topbalk-rechts">{status_chip(root, chrome)}</div>
</div>
</header>"""


def _footer(root: str, chrome: Chrome) -> str:
    if chrome.data_until:
        basis = tooltip(
            f"De {chrome.data_basis}." if chrome.data_basis else "De jongste datum in de gegevens.",
            tip_id="gegevens-tot",
            label="Welke datum is dit?",
            align="links",
        )
        until = (
            f'Gegevens tot <time datetime="{chrome.data_until.isoformat()}">'
            f"{format_date(chrome.data_until)}</time>{basis}"
        )
    else:
        until = "Nog geen gegevens"
    built = (
        f'Opgebouwd op <time datetime="{chrome.built_at.isoformat(timespec="minutes")}">'
        f"{format_datetime_utc(chrome.built_at)}</time>"
    )
    return f"""<footer class="voet">
<div class="wrap voet-in">
<a class="voet-merk" href="{root or "./"}"><img src="{root}{LOGO_FILE}"
  alt="APEX Collection Care" width="{LOGO_WIDTH}" height="{LOGO_HEIGHT}"></a>
<p class="voet-meta"><span class="voet-datum">{until}</span><span>{built}</span>
<a href="{root}{SYSTEM[2]}">Systeem</a></p>
</div>
</footer>"""


@dataclass(frozen=True)
class DrawerLink:
    """One entry in a section drawer: the section's anchor, its name, an optional badge."""

    anchor: str
    label: str
    badge: str = ""  # HTML, e.g. problem_badge(...)


MENU_ICON = (
    '<svg class="lade-icoon" viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" '
    'focusable="false" fill="none" stroke="currentColor" stroke-width="2" '
    'stroke-linecap="round"><path d="M4 7h16M4 12h16M4 17h16"/></svg>'
)


def drawer_page(
    groups: Sequence[tuple[str, Sequence[DrawerLink]]],
    content: str,
    *,
    label: str = "Op deze pagina",
) -> str:
    """A long page with a section drawer: a left menu of its sections in titled groups,
    next to ``content`` (the page's sections, each with ``id`` = its anchor).

    Wide screens: a sticky left column, open by default, collapsible with the "Inhoud"
    button (remembered). Narrow screens: closed, opens over the page. Without JS: a plain
    list of links (top on narrow, left column on wide). Pass :data:`DRAWER_SCRIPT` as the
    page's ``script``. Styles: ``.lade-*`` in app.css."""
    parts = []
    for i, (title, links) in enumerate(groups):
        items = "".join(
            f'<li><a href="#{escape(link.anchor)}"><span class="lade-label">{escape(link.label)}'
            f"</span>{link.badge}</a></li>"
            for link in links
        )
        parts.append(
            f'<h3 class="lade-groep" id="lade-groep-{i}">{escape(title)}</h3>'
            f'<ul aria-labelledby="lade-groep-{i}">{items}</ul>'
        )
    return f"""<div class="lade-pagina" data-lade>
<div class="lade-achtergrond" hidden></div>
<nav id="lade" class="lade" aria-label="{escape(label)}">
<div class="lade-kop"><h2 class="lade-titel">{escape(label)}</h2>
<button type="button" class="lade-sluit">Sluiten</button></div>
{"".join(parts)}
</nav>
<div class="lade-inhoud">
<div class="lade-balk"><button type="button" class="lade-knop" aria-controls="lade"
  aria-expanded="true" hidden>{MENU_ICON}<span>Inhoud</span></button></div>
{content}
</div>
</div>"""


def page(
    title: str,
    body: str,
    *,
    root: str,
    active: str,
    chrome: Chrome,
    script: str = "",
    description: str = "",
) -> str:
    """A complete HTML page on the shared layout. ``root`` leads back to the site root
    (``""``, ``"../"``, ``"../../"``), so the site works from any folder."""
    fonts = "".join(
        f'<link rel="stylesheet" href="{escape(root + href)}">\n' for href in chrome.fonts
    )
    js = f"<script>{script}</script>\n" if script else ""
    meta = f'<meta name="description" content="{escape(description)}">\n' if description else ""
    return f"""<!doctype html>
<html lang="nl-BE"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
{meta}<title>{escape(title)} · APEX Collection Care</title>
<script>{HEAD_SCRIPT}</script>
<link rel="icon" href="{root}{FAVICON_FILE}" type="image/svg+xml">
{fonts}<link rel="stylesheet" href="{root}{STYLESHEET}">
</head>
<body>
<a class="naar-inhoud" href="#inhoud">Naar de inhoud</a>
{_topbar(root, active, chrome)}
<main id="inhoud">
{body}
</main>
{_footer(root, chrome)}
{rates_script()}
<script>{TOOLTIP_SCRIPT}</script>
<script>{STATUS_SCRIPT}</script>
<script>{MENU_SCRIPT}</script>
<script src="{root}{FORMAT_SCRIPT}"></script>
<script src="{root}{CURRENCY_SCRIPT}"></script>
{js}</body></html>
"""


# --------------------------------------------------------------------------- small blocks


def delta(minor: int | None, pct: float | None, *, stacked: bool = False) -> str:
    """``▲ +€ 20.000 (+32%)`` in green or ``▼ \u2212€ 2.500 (\u22128%)`` in bordeaux. The sign and
    the arrow say it without colour; zero gets no arrow."""
    if minor is None:
        return '<span class="delta delta--leeg">niet te berekenen</span>'
    if whole(abs(minor), "EUR") == 0:
        kind, arrow = "nul", ""
    else:
        kind, arrow = ("plus", "▲") if minor > 0 else ("min", "▼")
    mark = f'<span class="delta-pijl" aria-hidden="true">{arrow}</span> ' if arrow else ""
    pct_cls = "delta-pct delta-pct--onder" if stacked else "delta-pct"
    pct_text = (
        f' <span class="{pct_cls}">({format_pct_change(pct)})</span>' if pct is not None else ""
    )
    amount = aggregate(minor, signed=True)
    return f'<span class="delta delta--{kind}">{mark}{amount}{pct_text}</span>'


def kpi(label: str, figure: str, sub: str = "", *, figure_class: str = "") -> str:
    cls = f"kpi-getal {figure_class}".strip()
    sub_html = f'<div class="kpi-sub">{sub}</div>' if sub else ""
    return (
        f'<div class="kaart kpi"><h3 class="kpi-label">{label}</h3>'
        f'<p class="{cls}">{figure}</p>{sub_html}</div>'
    )


# --------------------------------------------------------------------------- photos

# A generic two-door car in fine lines (no particular make or model), 3:2 like the photos.
_CAR = (
    '<svg class="foto-silhouet" viewBox="0 0 300 200" aria-hidden="true" focusable="false">'
    '<g fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" '
    'stroke-linecap="round">'
    '<path d="M38 126c0-9 6-15 20-17l34-5c14-15 32-24 58-25 27-1 47 7 64 24l29 4c13 2 '
    '21 9 21 19v6c0 4-3 6-7 6h-17"/>'
    '<path d="M64 138H45c-4 0-7-2-7-6v-6"/>'
    '<path d="M104 138h92"/>'
    '<path d="M100 104c14-13 30-19 50-19 21 0 36 6 50 19z"/>'
    '<path d="M150 85v19"/>'
    '<circle cx="84" cy="138" r="18"/><circle cx="84" cy="138" r="7"/>'
    '<circle cx="216" cy="138" r="18"/><circle cx="216" cy="138" r="7"/>'
    '<path d="M30 160h240" stroke-width="1"/>'
    "</g></svg>"
)


def photo(
    src: str | None,
    alt: str,
    name: str,
    *,
    size: str = "",
    eager: bool = False,
    decorative: bool = False,
) -> str:
    """A 3:2 photo slot. Without a photo: the branded placeholder (a fine-line car and
    the make and model in Caslon), never a broken image."""
    cls = f"foto foto--{size}" if size else "foto"
    if decorative:  # the surrounding link already names the car
        if src:
            return (
                f'<div class="{cls}"><img src="{escape(src)}" alt="" loading="lazy" '
                'decoding="async" width="1200" height="800"></div>'
            )
        return f'<div class="{cls} foto--leeg" aria-hidden="true">{_CAR}</div>'
    if src:
        loading = "eager" if eager else "lazy"
        return (
            f'<div class="{cls}"><img src="{escape(src)}" alt="{escape(alt)}" '
            f'loading="{loading}" decoding="async" width="1200" height="800"></div>'
        )
    return (
        f'<div class="{cls} foto--leeg" role="img" aria-label="Nog geen foto van '
        f'{escape(alt)}">{_CAR}<span class="foto-naam" aria-hidden="true">{escape(name)}'
        "</span></div>"
    )


# --------------------------------------------------------------------------- charts


def _nice_step(span: float, ticks: int = 4) -> int:
    raw = max(span / ticks, 1)
    magnitude = 10 ** math.floor(math.log10(raw))
    for factor in (1, 2, 2.5, 5, 10):
        if raw <= factor * magnitude:
            return int(factor * magnitude)
    return int(10 * magnitude)  # pragma: no cover


@dataclass(frozen=True)
class _Frame:
    width: int
    height: int
    left: int
    right: int
    top: int
    bottom: int
    font: int


_WIDE = _Frame(820, 340, 96, 24, 20, 44, 18)
_NARROW = _Frame(360, 300, 70, 14, 16, 40, 15)


def _line_svg(
    points: Sequence[tuple[dt.date, int]], frame: _Frame, title: str, desc: str, ident: str
) -> str:
    f = frame
    days = [p[0].toordinal() for p in points]
    values = [whole(p[1], "EUR") for p in points]
    d0, d1 = min(days), max(days)
    if d0 == d1:
        d0, d1 = d0 - 30, d1 + 30
    lo, hi = min(values), max(values)
    step = _nice_step((hi - lo) or max(hi, 1))
    y0 = max(0, math.floor(lo / step) * step)
    y1 = math.ceil(hi / step) * step
    if y1 == y0:
        y1 = y0 + step
    pw, ph = f.width - f.left - f.right, f.height - f.top - f.bottom

    def x(day: int) -> float:
        return f.left + (day - d0) / (d1 - d0) * pw

    def y(v: float) -> float:
        return f.top + (1 - (v - y0) / (y1 - y0)) * ph

    grid = []
    for v in range(int(y0), int(y1) + 1, step):
        yy = y(v)
        grid.append(
            f'<line class="raster" x1="{f.left}" x2="{f.width - f.right}" y1="{yy:.1f}" '
            f'y2="{yy:.1f}"/>'
            + axis_label(
                v * 100,
                "as-tekst",
                x=str(f.left - 10),
                y=f"{yy + f.font / 3:.1f}",
                text_anchor="end",
            )
        )
    first_year, last_year = dt.date.fromordinal(d0).year, dt.date.fromordinal(d1).year
    years = list(range(first_year + 1, last_year + 1))
    every = 1 if len(years) <= (6 if f is _WIDE else 3) else 2
    for n, year in enumerate(years):
        day = dt.date(year, 1, 1).toordinal()
        if n % every or not d0 <= day <= d1:
            continue
        xx = x(day)
        grid.append(
            f'<line class="raster raster--x" x1="{xx:.1f}" x2="{xx:.1f}" y1="{f.top}" '
            f'y2="{f.height - f.bottom}"/><text class="as-tekst" x="{xx:.1f}" '
            f'y="{f.height - f.bottom + f.font + 8}" text-anchor="middle">{year}</text>'
        )
    # A step line: a value holds until the next valuation (carried forward).
    path = [f"M{x(days[0]):.1f},{y(values[0]):.1f}"]
    for i in range(1, len(points)):
        path.append(f"H{x(days[i]):.1f}V{y(values[i]):.1f}")
    dots = "".join(
        f'<circle class="lijn-punt" cx="{x(dd):.1f}" cy="{y(v):.1f}" r="3.5"/>'
        for dd, v in zip(days, values, strict=True)
    )
    last_x, last_y = x(days[-1]), y(values[-1])
    end_label = (
        f'<text class="lijn-label" x="{last_x - 6:.1f}" y="{last_y - 12:.1f}" '
        f'text-anchor="end">{money(points[-1][1], "EUR", kind=AGGREGATE, tag="text")}</text>'
    )
    return f"""<svg class="lijngrafiek" viewBox="0 0 {f.width} {f.height}" role="img"
  aria-labelledby="{ident}-t {ident}-d" style="--letter:{f.font}px">
<title id="{ident}-t">{escape(title)}</title>{desc.replace("<desc", f'<desc id="{ident}-d"', 1)}
{"".join(grid)}
<line class="as-lijn" x1="{f.left}" x2="{f.width - f.right}" y1="{f.height - f.bottom}"
  y2="{f.height - f.bottom}"/>
<path class="lijn" d="{"".join(path)}"/>{dots}{end_label}
</svg>"""


def sparkline(points: Sequence[tuple[dt.date, int]]) -> str:
    """A small inline line of a total value over time, with its change in percent since
    the first point as text ("+31,4 % sinds 3 mrt. 2019"). The text carries the meaning;
    the line is decorative. Empty with fewer than two points or a first value of zero."""
    if len(points) < 2 or points[0][1] <= 0:
        return ""
    width, height, pad = 160, 40, 3
    start, end = points[0][0], points[-1][0]
    span = max((end - start).days, 1)
    low = min(v for _, v in points)
    high = max(v for _, v in points)
    rng = (high - low) or 1

    def xy(day: dt.date, value: int) -> tuple[float, float]:
        x = pad + (day - start).days / span * (width - 2 * pad)
        y = height - pad - (value - low) / rng * (height - 2 * pad)
        return round(x, 1), round(y, 1)

    coords = [xy(d, v) for d, v in points]
    line = " ".join(f"{x},{y}" for x, y in coords)
    last_x, last_y = coords[-1]
    pct = (points[-1][1] - points[0][1]) / points[0][1] * 100
    return (
        '<span class="sparklijn">'
        f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
        'aria-hidden="true" focusable="false">'
        f'<polyline points="{line}" fill="none" stroke="currentColor" stroke-width="2" '
        'stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/>'
        f'<circle cx="{last_x}" cy="{last_y}" r="3" fill="currentColor"/></svg>'
        f'<span class="sparklijn-tekst">{format_pct_change(pct)} sinds '
        f'<time datetime="{start.isoformat()}">{format_date(start)}</time></span></span>'
    )


def value_chart(
    points: Sequence[tuple[dt.date, int]],
    *,
    title: str,
    ident: str,
    table_caption: str,
    note: str = "",
) -> str:
    """Value over time as a step line (each value holds until the next one), with a
    wide and a narrow drawing (CSS shows one) and the numbers in a table below."""
    if not points:
        return '<p class="leeg-blok">Nog geen waarderingen.</p>'
    first, last = points[0], points[-1]
    template = (
        f"Van {{0}} op {format_date(first[0])} naar {{1}} op {format_date(last[0])}, "
        f"{len(points)} meetpunten."
    )
    amounts = [(first[1], "EUR", AGGREGATE), (last[1], "EUR", AGGREGATE)]
    desc = titled("desc", template, amounts)
    caption = titled("figcaption", template, amounts).replace(
        "<figcaption", '<figcaption class="visueel-verborgen"', 1
    )
    rows = "".join(
        f'<tr><td>{format_date(d)}</td><td class="bedrag">{aggregate(v)}</td></tr>'
        for d, v in points
    )
    note_html = f'<p class="grafiek-noot">{note}</p>' if note else ""
    return f"""<figure class="lijnfiguur">
<div class="grafiek-breed">{_line_svg(points, _WIDE, title, desc, ident + "-b")}</div>
<div class="grafiek-smal">{_line_svg(points, _NARROW, title, desc, ident + "-s")}</div>
{caption}
</figure>
{note_html}
<details class="cijfers"><summary>Toon de cijfers</summary>
<div class="tabel-wrap"><table class="tabel tabel--cijfers"><caption class="visueel-verborgen">
{escape(table_caption)}</caption><thead><tr><th scope="col">Datum</th>
<th scope="col" class="bedrag">Indicatieve waarde</th></tr></thead><tbody>{rows}</tbody>
</table></div></details>"""


def allocation_bars(rows: Sequence[tuple[str, int, int]], label: str) -> str:
    """Horizontal bars: (name, value in EUR cents, whole percent). The percentage and
    the amount are written next to every bar."""
    if not rows:
        return '<p class="leeg-blok">Geen waarden om te verdelen.</p>'
    items = "".join(
        f'<li class="verdeling-rij"><span class="verdeling-naam">{escape(name)}</span>'
        f'<span class="verdeling-waarde"><strong>{format_pct(pct / 100)}</strong> '
        f'<span class="zacht">{aggregate(minor)}</span></span>'
        f'<span class="verdeling-spoor" aria-hidden="true"><span class="verdeling-vulling" '
        f'style="width:{pct}%"></span></span></li>'
        for name, minor, pct in rows
    )
    return f'<ul class="verdeling" aria-label="{escape(label)}">{items}</ul>'

"""Every theme stays readable.

A palette is edited by changing one hex value, and the effect on text
that happens to sit on a different surface is invisible in the diff.
Daylight shipped with secondary text at 2.70:1 -- below the readability
threshold, in the one theme whose whole purpose is being readable in
bright light -- and nothing about the value looked wrong.

So the ratios are computed here from the theme table itself. The pairs
below are the foreground/background combinations the stylesheet actually
produces, listed explicitly rather than derived, so that adding a pair
is a decision someone makes rather than a side effect.

The bar is not "everything meets AA". Measuring the five palettes
showed 29 of 105 pairs below 4.5:1 -- tertiary text on every theme, and
the tone colours on Daylight. That is the design as drawn, and raising
all of it would be a redesign of five palettes rather than a fix.

So the assertion is: nothing gets worse, and nothing that currently
meets AA stops meeting it. The baseline below is the record. Entries
marked "below AA, accepted" are a deliberate, visible list rather than
an omission -- and they cannot drift further down without failing.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

THEMES_JS = Path(__file__).resolve().parent.parent / "frontend" / "src" / "themes.js"

AA_NORMAL = 4.5


# ══════════════════════════════════════════════════════════════════════
#  Colour maths
# ══════════════════════════════════════════════════════════════════════


def _channel(value: int) -> float:
    c = value / 255
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def luminance(hex_colour: str) -> float:
    h = hex_colour.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def contrast(foreground: str, background: str) -> float:
    a, b = luminance(foreground), luminance(background)
    high, low = max(a, b), min(a, b)
    return (high + 0.05) / (low + 0.05)


def composite(foreground: str, background: str, alpha: float) -> str:
    """Flatten a translucent fill onto its backdrop.

    Several surfaces in this interface are a tinted wash over a panel --
    `rgba(var(--win-rgb), .09)` and the like. Measuring against the
    token rather than the composited result reports a contrast nobody
    ever sees.
    """
    f, b = foreground.lstrip("#"), background.lstrip("#")
    parts = [
        round(int(f[i : i + 2], 16) * alpha + int(b[i : i + 2], 16) * (1 - alpha))
        for i in (0, 2, 4)
    ]
    return "#%02X%02X%02X" % tuple(parts)


# ══════════════════════════════════════════════════════════════════════
#  The theme table, read from the file the application uses
# ══════════════════════════════════════════════════════════════════════


def load_themes() -> dict[str, dict[str, str]]:
    source = THEMES_JS.read_text(encoding="utf-8")
    themes: dict[str, dict[str, str]] = {}
    for match in re.finditer(r"^  (\w+): \{$", source, re.M):
        name = match.group(1)
        block = source[match.end() : source.index("\n  },", match.end())]
        values = dict(re.findall(r'(\w+):\s*"(#[0-9A-Fa-f]{6})"', block))
        if values:
            themes[name] = values
    return themes


THEMES = load_themes()

# (foreground token, background token, where it appears)
#
# Backgrounds are panel surfaces; `panel` is what most text sits on.
PAIRS = [
    ("bone", "panel", "primary text on a panel"),
    ("bone", "panel2", "primary text on a raised surface"),
    ("bone", "void", "primary text on the page ground"),
    ("dim", "panel", "secondary text on a panel"),
    ("dim", "panel2", "secondary text on a raised surface"),
    ("dim", "void", "secondary text on the page ground"),
    ("dimmer", "panel", "tertiary text -- panel notes, captions"),
    ("dimmer", "panel2", "tertiary text on a raised surface"),
    ("dimmer", "void", "tertiary text on the page ground"),
    ("accent", "panel", "links and active rail items"),
    ("win", "panel", "positive money"),
    ("loss", "panel", "negative money"),
    ("warn", "panel", "warnings"),
]

# Text drawn on a translucent wash of its own colour: the tone tags, the
# grade pips, the matrix quadrants.
WASHED = [
    ("win", "panel", 0.09, "win tag"),
    ("loss", "panel", 0.09, "loss tag"),
    ("win", "panel", 0.18, "grade pip A/B"),
    ("warn", "panel", 0.18, "grade pip C"),
    ("loss", "panel", 0.18, "grade pip D/F"),
    ("win", "panel2", 0.11, "matrix, made money"),
    ("loss", "panel2", 0.11, "matrix, lost money"),
    ("warn", "panel2", 0.11, "matrix, got away with it"),
]


BASELINE: dict[str, float] = {
    "aurora:bone/panel": 16.2,
    "aurora:bone/panel2": 15.17,
    "aurora:bone/void": 17.06,
    "aurora:dim/panel": 7.0,
    "aurora:dim/panel2": 6.56,
    "aurora:dim/void": 7.37,
    "aurora:dimmer/panel": 3.5,  # below AA, accepted
    "aurora:dimmer/panel2": 3.27,  # below AA, accepted
    "aurora:dimmer/void": 3.68,  # below AA, accepted
    "aurora:accent/panel": 4.8,
    "aurora:win/panel": 9.88,
    "aurora:loss/panel": 5.17,
    "aurora:warn/panel": 11.38,
    "aurora:win~9/panel": 8.66,
    "aurora:loss~9/panel": 4.77,
    "aurora:win~18/panel": 7.17,
    "aurora:warn~18/panel": 7.94,
    "aurora:loss~18/panel": 4.27,  # below AA, accepted
    "aurora:win~11/panel2": 7.72,
    "aurora:loss~11/panel2": 4.33,  # below AA, accepted
    "aurora:warn~11/panel2": 8.65,
    "daylight:bone/panel": 17.85,
    "daylight:bone/panel2": 15.88,
    "daylight:bone/void": 16.04,
    "daylight:dim/panel": 5.76,
    "daylight:dim/panel2": 5.13,
    "daylight:dim/void": 5.18,
    "daylight:dimmer/panel": 5.17,
    "daylight:dimmer/panel2": 4.6,
    "daylight:dimmer/void": 4.65,
    "daylight:accent/panel": 6.29,
    "daylight:win/panel": 3.77,  # below AA, accepted
    "daylight:loss/panel": 4.7,
    "daylight:warn/panel": 3.19,  # below AA, accepted
    "daylight:win~9/panel": 3.39,  # below AA, accepted
    "daylight:loss~9/panel": 4.09,  # below AA, accepted
    "daylight:win~18/panel": 3.03,  # below AA, accepted
    "daylight:warn~18/panel": 2.63,  # below AA, accepted
    "daylight:loss~18/panel": 3.52,  # below AA, accepted
    "daylight:win~11/panel2": 2.96,  # below AA, accepted
    "daylight:loss~11/panel2": 3.54,  # below AA, accepted
    "daylight:warn~11/panel2": 2.53,  # below AA, accepted
    "miami:bone/panel": 14.88,
    "miami:bone/panel2": 13.15,
    "miami:bone/void": 16.32,
    "miami:dim/panel": 6.91,
    "miami:dim/panel2": 6.1,
    "miami:dim/void": 7.57,
    "miami:dimmer/panel": 4.0,  # below AA, accepted
    "miami:dimmer/panel2": 3.53,  # below AA, accepted
    "miami:dimmer/void": 4.38,  # below AA, accepted
    "miami:accent/panel": 4.84,
    "miami:win/panel": 9.79,
    "miami:loss/panel": 4.84,
    "miami:warn/panel": 11.32,
    "miami:win~9/panel": 8.09,
    "miami:loss~9/panel": 4.49,  # below AA, accepted (4.4996, a hair under)
    "miami:win~18/panel": 6.48,
    "miami:warn~18/panel": 7.36,
    "miami:loss~18/panel": 4.09,  # below AA, accepted
    "miami:win~11/panel2": 6.74,
    "miami:loss~11/panel2": 3.94,  # below AA, accepted
    "miami:warn~11/panel2": 7.84,
    "neon:bone/panel": 16.37,
    "neon:bone/panel2": 15.01,
    "neon:bone/void": 17.32,
    "neon:dim/panel": 7.38,
    "neon:dim/panel2": 6.77,
    "neon:dim/void": 7.82,
    "neon:dimmer/panel": 3.7,  # below AA, accepted
    "neon:dimmer/panel2": 3.39,  # below AA, accepted
    "neon:dimmer/void": 3.91,  # below AA, accepted
    "neon:accent/panel": 10.33,
    "neon:win/panel": 10.72,
    "neon:loss/panel": 5.5,
    "neon:warn/panel": 11.19,
    "neon:win~9/panel": 9.2,
    "neon:loss~9/panel": 5.07,
    "neon:win~18/panel": 7.4,
    "neon:warn~18/panel": 7.72,
    "neon:loss~18/panel": 4.53,
    "neon:win~11/panel2": 7.91,
    "neon:loss~11/panel2": 4.51,
    "neon:warn~11/panel2": 8.23,
    "solar:bone/panel": 16.63,
    "solar:bone/panel2": 15.6,
    "solar:bone/void": 17.45,
    "solar:dim/panel": 7.68,
    "solar:dim/panel2": 7.2,
    "solar:dim/void": 8.06,
    "solar:dimmer/panel": 4.12,  # below AA, accepted
    "solar:dimmer/panel2": 3.86,  # below AA, accepted
    "solar:dimmer/void": 4.32,  # below AA, accepted
    "solar:accent/panel": 7.85,
    "solar:win/panel": 12.27,
    "solar:loss/panel": 5.04,
    "solar:warn/panel": 12.08,
    "solar:win~9/panel": 10.29,
    "solar:loss~9/panel": 4.61,
    "solar:win~18/panel": 8.12,
    "solar:warn~18/panel": 8.02,
    "solar:loss~18/panel": 4.12,  # below AA, accepted
    "solar:win~11/panel2": 9.0,
    "solar:loss~11/panel2": 4.21,  # below AA, accepted
    "solar:warn~11/panel2": 8.82,
}


TOLERANCE = 0.01


def measured() -> dict[str, float]:
    """Every pair, computed from the theme file the application loads."""
    out: dict[str, float] = {}
    for theme, values in THEMES.items():
        for foreground, background, _ in PAIRS:
            out[f"{theme}:{foreground}/{background}"] = contrast(
                values[foreground], values[background]
            )
        for foreground, background, alpha, _ in WASHED:
            surface = composite(values[foreground], values[background], alpha)
            out[f"{theme}:{foreground}~{int(alpha * 100)}/{background}"] = contrast(
                values[foreground], surface
            )
    return out


def test_all_five_themes_are_loaded() -> None:
    """A check that reads nothing approves everything."""
    assert set(THEMES) == {"neon", "miami", "aurora", "daylight", "solar"}
    for name, values in THEMES.items():
        assert len(values) >= 15, f"{name} parsed only {len(values)} colours"


def test_the_baseline_covers_every_measured_pair() -> None:
    """An undeclared pair is one nobody has looked at."""
    current = set(measured())
    recorded = set(BASELINE)
    assert current == recorded, (
        f"not in the baseline: {sorted(current - recorded)}; "
        f"in the baseline but no longer measured: {sorted(recorded - current)}"
    )
    assert len(BASELINE) > 100, "the baseline is too small to be covering the themes"


def test_no_pair_has_got_worse() -> None:
    """The regression the file exists for.

    A palette is edited by changing one hex value, and the effect on
    text sitting on a different surface is invisible in the diff.
    """
    worse = []
    for key, ratio in sorted(measured().items()):
        if ratio < BASELINE[key] - TOLERANCE:
            worse.append(f"{key}: {ratio:.2f} was {BASELINE[key]:.2f}")
    assert not worse, "contrast regressed: " + "; ".join(worse)


def test_pairs_that_meet_aa_continue_to() -> None:
    """Anything already readable must stay readable."""
    fell = []
    for key, ratio in sorted(measured().items()):
        if BASELINE[key] >= AA_NORMAL and ratio < AA_NORMAL:
            fell.append(f"{key}: {ratio:.2f}")
    assert not fell, "these dropped below AA: " + "; ".join(fell)


def test_the_accepted_shortfalls_are_the_ones_we_recorded() -> None:
    """Surfaced deliberately, so the list is read rather than inherited."""
    accepted = {k for k, v in BASELINE.items() if v < AA_NORMAL}
    assert len(accepted) == 29, f"the set of accepted shortfalls changed: {len(accepted)}"
    # Daylight's tertiary text was the one that mattered and is fixed.
    assert not any(k.startswith("daylight:dimmer") for k in accepted)


def test_the_maths_agrees_with_known_values() -> None:
    """Anchored against figures anyone can check independently.

    Without this, an error in the luminance function would move every
    ratio in the same direction and the suite would still pass.
    """
    assert contrast("#000000", "#FFFFFF") == pytest.approx(21.0, abs=0.01)
    assert contrast("#FFFFFF", "#FFFFFF") == pytest.approx(1.0, abs=0.01)
    assert contrast("#777777", "#FFFFFF") == pytest.approx(4.48, abs=0.02)


def test_the_daylight_regression_would_be_caught() -> None:
    """The value this file was written because of.

    Daylight shipped `dimmer: #8695AF`, which is 2.70:1 on a raised
    surface -- in the one theme whose purpose is being readable in
    bright light. Pinned so restoring it fails rather than passes.
    """
    panel2 = THEMES["daylight"]["panel2"]
    assert contrast("#8695AF", panel2) < AA_NORMAL
    assert contrast(THEMES["daylight"]["dimmer"], panel2) >= AA_NORMAL


# ══════════════════════════════════════════════════════════════════════
#  The P&L calendar
# ══════════════════════════════════════════════════════════════════════
#
# A calendar day is a wash of the win or loss colour over the panel,
# with its figures in the theme's primary text colour on top. Unlike the
# washes above, the strength varies with the day's size, so it is
# checked across the whole span the component can draw rather than at
# one recorded point -- and against AA itself, not a baseline: these
# are the numbers the calendar exists to show.

PANELS_JSX = THEMES_JS.parent / "components" / "Panels.jsx"
EXTRA_JS = THEMES_JS.parent / "extra.js"


def _calendar_alpha(name: str) -> float:
    match = re.search(rf"^const {name} = ([0-9.]+);$", PANELS_JSX.read_text(encoding="utf-8"), re.M)
    assert match, f"{name} not found in Panels.jsx"
    return float(match.group(1))


def test_figures_on_every_calendar_day_meet_aa_in_every_theme() -> None:
    low, high = _calendar_alpha("MIN_ALPHA"), _calendar_alpha("MAX_ALPHA")
    assert 0 < low < high <= 1
    failures = []
    for theme, values in THEMES.items():
        for tone in ("win", "loss"):
            for step in range(round(low * 100), round(high * 100) + 1):
                surface = composite(values[tone], values["panel"], step / 100)
                ratio = contrast(values["bone"], surface)
                if ratio < AA_NORMAL:
                    failures.append(f"{theme} {tone} at {step}%: {ratio:.2f}")
        # A day that netted zero, and the blank days' numbers.
        if contrast(values["bone"], values["panel2"]) < AA_NORMAL:
            failures.append(f"{theme} break-even day")
        if contrast(values["dim"], values["panel"]) < AA_NORMAL:
            failures.append(f"{theme} day number on a blank day")
    assert not failures, "calendar figures below AA: " + "; ".join(failures)


def test_a_stronger_calendar_wash_would_be_caught() -> None:
    """The control: past about half strength the text fails somewhere.

    Measured when the cap was chosen -- Miami's green reaches 4.3:1 at
    50%, and switching to dark text above that leaves a band near the
    crossover where neither colour reaches 4.5. If this stops failing,
    the test above is not measuring what it says.
    """
    miami = THEMES["miami"]
    surface = composite(miami["win"], miami["panel"], 0.5)
    assert contrast(miami["bone"], surface) < AA_NORMAL
    assert contrast(miami["void"], surface) < AA_NORMAL


def test_the_month_total_is_large_enough_for_its_colour() -> None:
    """The month total is drawn in the tone colour on the panel.

    Daylight's green measures 3.77:1 on white -- below AA for body text,
    above it for large text (3:1 at 24px, or 18.66px bold). So the total
    must stay large: shrinking it would make it unreadable on Daylight
    without changing a colour.
    """
    css = EXTRA_JS.read_text(encoding="utf-8")
    rule = re.search(r"\.plc-total\{([^}]*)\}", css)
    assert rule, ".plc-total not found"
    size = float(re.search(r"font-size:([0-9.]+)px", rule.group(1)).group(1))
    bold = re.search(r"font-weight:(\d+)", rule.group(1))
    assert size >= 24 or (size >= 18.66 and bold and int(bold.group(1)) >= 700)
    for theme, values in THEMES.items():
        for tone in ("win", "loss"):
            assert contrast(values[tone], values["panel"]) >= 3.0, (theme, tone)

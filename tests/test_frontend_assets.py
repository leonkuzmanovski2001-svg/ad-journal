"""The interface fetches nothing from anywhere else.

The design uses six typefaces and the mock pulled them from a font host
with an `@import` inside the stylesheet it injects at runtime. Two
consequences: the content security policy could not say `style-src
'self'` without lying, and every person who opened a private trading
journal told a third party they had done so.

The policy was written as `style-src 'self' 'unsafe-inline'` and a
registered claim said it was "narrow enough to match what the interface
actually needs". Both of its named tests read the header string back and
neither loaded a page, so nothing noticed that the policy blocked the
interface's own fonts and all five themes fell back to `system-ui`.

The fonts are vendored now. These tests hold that: `font-src 'self'` and
`style-src 'self'` are true rather than widened.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
FRONTEND = REPO / "frontend"
FONTS = FRONTEND / "public" / "fonts"

# Hosts assembled at runtime. This file is scanned by the tests below
# and by the contamination guard; a literal here would be a finding of
# its own.
FONT_HOSTS = ("fonts." + "googleapis.com", "fonts." + "gstatic.com")
REMOTE = re.compile(r"""https?://[^\s'"()]+""")

SOURCE_SUFFIXES = {".js", ".jsx", ".css", ".html"}
# This module necessarily contains the pattern it searches for.
SELF = {"tests/test_frontend_assets.py"}


def _frontend_sources() -> list[Path]:
    found = []
    for path in FRONTEND.rglob("*"):
        if not path.is_file() or path.suffix not in SOURCE_SUFFIXES:
            continue
        if {"node_modules", "dist"} & set(path.parts):
            continue
        found.append(path)
    return found


def test_there_are_sources_to_check() -> None:
    sources = _frontend_sources()
    assert len(sources) >= 15, f"only {len(sources)} frontend source file(s) found"


def test_no_frontend_source_fetches_from_another_origin() -> None:
    offenders: list[str] = []
    for path in _frontend_sources():
        relative = path.relative_to(REPO).as_posix()
        if relative in SELF:
            continue
        for number, line in enumerate(
            path.read_text(encoding="utf-8", errors="replace").splitlines(), 1
        ):
            for url in REMOTE.findall(line):
                # A URL in a comment that documents something is not a
                # fetch; a URL in an @import, a src or a link is.
                if re.search(r"(@import|src=|href=|url\()", line):
                    offenders.append(f"{relative}:{number} {url}")
    assert not offenders, f"the interface reaches off-origin: {offenders}"


def test_no_font_host_is_named_anywhere_in_the_frontend() -> None:
    """Including in a comment, because comments ship inside the stylesheet."""
    offenders = []
    for path in _frontend_sources():
        relative = path.relative_to(REPO).as_posix()
        if relative in SELF:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for host in FONT_HOSTS:
            if host in text:
                offenders.append(f"{relative}: {host}")
    assert not offenders, offenders


# ══════════════════════════════════════════════════════════════════════
#  The vendored files themselves
# ══════════════════════════════════════════════════════════════════════


def _font_faces() -> list[tuple[str, str]]:
    """(family, url) for every @font-face in the vendored stylesheet."""
    css = (FONTS / "fonts.css").read_text(encoding="utf-8")
    faces = []
    for block in re.findall(r"@font-face\s*\{(.*?)\}", css, re.S):
        family = re.search(r"font-family:\s*'([^']+)'", block)
        url = re.search(r"url\(([^)]+)\)", block)
        if family and url:
            faces.append((family.group(1), url.group(1)))
    return faces


def test_the_vendored_stylesheet_exists_and_is_not_empty() -> None:
    assert (FONTS / "fonts.css").is_file()
    assert len(_font_faces()) >= 20, "the vendored stylesheet declares almost nothing"


def test_every_declared_font_file_is_present() -> None:
    missing = []
    for family, url in _font_faces():
        assert url.startswith("/fonts/"), f"{family} is loaded from {url}"
        if not (FONTS / url.removeprefix("/fonts/")).is_file():
            missing.append(url)
    assert not missing, f"declared but not vendored: {missing}"


# Files under public/fonts that are not typefaces.
ALLOWED_NON_FONT_FILES = {"fonts.css", "OFL.txt"}


def test_every_vendored_file_is_declared() -> None:
    """No unreferenced file of any kind sitting in the tree.

    Globbing `*.woff2` meant anything with another extension was
    invisible -- in the one directory excluded from the repository's
    file-count tripwire and, until this round, from the credential-shape
    scan as well. Three guards standing down in the same place is where
    something would go.
    """
    declared = {url.removeprefix("/fonts/") for _, url in _font_faces()}
    present = {p.name for p in FONTS.iterdir() if p.is_file()}
    unexpected = undeclared_files(present, declared, ALLOWED_NON_FONT_FILES)
    assert not unexpected, f"vendored but referenced by nothing: {unexpected}"


def undeclared_files(present: set[str], declared: set[str], allowed: set[str]) -> list[str]:
    """Files in the directory that nothing references.

    A function rather than an expression inside the only test that
    reads it: replacing that expression with `[]` passed everything, in
    the one directory the repository's file-count tripwire is carved
    out of.
    """
    return sorted(present - declared - allowed)


def test_the_undeclared_reader_reports_one() -> None:
    assert undeclared_files({"a.woff2", "b.woff2"}, {"a.woff2"}, set()) == ["b.woff2"]
    assert undeclared_files({"a.woff2"}, {"a.woff2"}, set()) == []
    assert undeclared_files({"OFL.txt"}, set(), {"OFL.txt"}) == []


def test_every_family_the_design_uses_is_vendored() -> None:
    """The six the themes name. A missing one falls back silently."""
    families = {family for family, _ in _font_faces()}
    for expected in (
        "Space Grotesk", "Outfit", "Inter Tight",
        "Archivo", "JetBrains Mono", "IBM Plex Mono",
    ):
        assert expected in families, f"{expected} is not vendored"


def test_the_licence_travels_with_the_fonts() -> None:
    licence = (FONTS / "OFL.txt").read_text(encoding="utf-8")
    assert "SIL OPEN FONT LICENSE" in licence.upper()
    assert len(licence) > 2000


# What each family's notice actually says. Upstream names the project
# rather than the variant -- Inter Tight ships under the Inter Project
# Authors' notice, IBM Plex Mono under IBM's for "Plex" -- so matching
# the family string would have demanded a notice nobody publishes.
# Written down here so a deleted notice is still a failure.
NOTICE_PHRASE = {
    "Space Grotesk": "Space Grotesk Project Authors",
    "Outfit": "Outfit Project Authors",
    "Inter Tight": "Inter Project Authors",
    "Archivo": "Archivo Project Authors",
    "JetBrains Mono": "JetBrains Mono Project Authors",
    "IBM Plex Mono": "IBM Corp.",
}


def test_the_notice_map_covers_every_vendored_family() -> None:
    """A family with no entry would pass the check below by accident."""
    families = {family for family, _ in _font_faces()}
    assert families <= set(NOTICE_PHRASE), (
        f"no notice phrase recorded for: {sorted(families - set(NOTICE_PHRASE))}"
    )


def test_every_vendored_family_has_its_own_copyright_notice() -> None:
    """OFL 1.1 requires each redistributed font to carry its notice.

    This file carried Space Grotesk's and nothing else, while the
    stylesheet beside it asserted all six were covered -- and the test
    above passes on a file with every notice deleted, because it checks
    only that a phrase appears and that the file is long. That is the
    shape: a check that cannot fail for the reason it exists.
    """
    licence = (FONTS / "OFL.txt").read_text(encoding="utf-8")
    families = sorted({family for family, _ in _font_faces()})
    assert len(families) >= 6, f"only {len(families)} families declared"

    # In a copyright line, not merely somewhere in the file. The
    # header lists the six families by name, so checking the whole text
    # meant deleting a notice still passed.
    notices = [
        line for line in licence.splitlines()
        if line.strip().lower().startswith("copyright")
    ]
    assert len(notices) >= len(families), (
        f"{len(notices)} copyright line(s) for {len(families)} families"
    )
    missing = [
        family
        for family in families
        if not any(NOTICE_PHRASE[family] in line for line in notices)
    ]
    assert not missing, (
        f"vendored with no copyright notice of its own: {missing}. Every one "
        f"of these is redistributed here and the licence requires its notice "
        f"to travel with it -- and naming it in a header list is not that."
    )

    notices = licence.lower().count("copyright")
    assert notices >= len(families), (
        f"{notices} copyright notice(s) for {len(families)} families"
    )


def test_the_vendored_directory_stays_bounded() -> None:
    """A cap of its own, so the repository's file-count tripwire stays sharp.

    The tripwire exists to catch a dependency tree or a database
    cluster being staged. Forty-odd font files would eat most of its
    headroom, so they are excluded from it and capped here instead.
    """
    files = list(FONTS.iterdir())
    assert len(files) <= 64, f"{len(files)} files under public/fonts"
    total = sum(f.stat().st_size for f in files)
    assert total < 4 * 1024 * 1024, f"{total} bytes of vendored fonts"


def test_the_page_loads_the_vendored_stylesheet() -> None:
    html = (FRONTEND / "index.html").read_text(encoding="utf-8")
    assert '/fonts/fonts.css' in html
    assert "<link" in html


def test_the_injected_stylesheet_no_longer_imports_anything() -> None:
    css = (FRONTEND / "src" / "css.js").read_text(encoding="utf-8")
    assert "@import" not in css, (
        "the runtime stylesheet imports something; under style-src 'self' "
        "that import is blocked and the themes fall back to system fonts"
    )


@pytest.mark.parametrize("host", FONT_HOSTS)
def test_the_check_would_notice_a_reintroduced_host(host: str) -> None:
    """The negative control, on text this test assembles rather than ships."""
    line = f"@import url('https://{host}/css2?family=Anything');"
    assert REMOTE.findall(line)
    assert re.search(r"(@import|src=|href=|url\()", line)

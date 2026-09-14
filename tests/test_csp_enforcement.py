"""The built bundle, checked against the policy the application sends.

An audit added an inline `<script>` and an inline `onclick` handler to
`index.html`. All five tests named against the content-security-policy
claim passed; a browser reported two violations. Three of those tests
had been added the round before, by a fix whose own docstring said the
previous failure was "reading the header back instead of loading
anything". The lesson was written down and not applied.

This module evaluates the real built artefact against the real header,
for the directives whose violations are visible without executing the
page: inline script, inline event handlers, `javascript:` URLs, any
resource loaded from another origin, a `<base href>` that re-points
every relative URL, a plugin element under `object-src 'none'`, and a
form posting to another origin.

Those last three were in the policy from the first round and evaluated
against nothing at all. `test_every_directive_in_the_policy_is_evaluated_against_the_page`
now fails when a directive is added and left unchecked.

What it is not
--------------

It is not a browser. It cannot see a violation that only happens at
runtime -- a script that injects another script, a style set through
`element.style` under a policy that forbade it, a `fetch` to an origin
`connect-src` excludes. `tests/test_claims.py` classifies this module as
structural, correctly, because it reads files rather than loading a
page. The verification table records browser enforcement as not
executed, and that row is the honest statement of what is missing.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from ad_journal.main import create_app
from conftest import make_settings

REPO = Path(__file__).resolve().parent.parent
FRONTEND = REPO / "frontend"
DIST = FRONTEND / "dist"
PUBLIC = FRONTEND / "public"


# ══════════════════════════════════════════════════════════════════════
#  The policy, from the application
# ══════════════════════════════════════════════════════════════════════


def served_policy() -> dict[str, list[str]]:
    """The header a response actually carries, parsed into directives."""
    client = TestClient(create_app(make_settings()), base_url="https://testserver")
    header = client.get("/healthz").headers.get("content-security-policy", "")
    parsed: dict[str, list[str]] = {}
    for directive in header.split(";"):
        parts = directive.split()
        if parts:
            parsed[parts[0]] = parts[1:]
    return parsed


def allowed_sources(policy: dict[str, list[str]], directive: str) -> list[str]:
    return policy.get(directive, policy.get("default-src", []))


# ══════════════════════════════════════════════════════════════════════
#  What the page contains
# ══════════════════════════════════════════════════════════════════════

INLINE_SCRIPT = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.S | re.I)
EVENT_HANDLER = re.compile(r"<[^>]*\son[a-z]+\s*=", re.I)
JAVASCRIPT_URL = re.compile(r"""(?:href|src|action)\s*=\s*['"]?\s*javascript:""", re.I)
ELEMENT_SOURCE = re.compile(
    r"""<(?:script|link|img|iframe|source|audio|video)[^>]*?(?:src|href)\s*=\s*['"]([^'"]+)['"]""",
    re.I,
)
CSS_URL = re.compile(r"""url\(\s*['"]?([^'")]+)""", re.I)

# Three directives were in the policy and evaluated against nothing.
# `base-uri`, `object-src` and `form-action` were sent on every
# response and no test ever looked at the page for a `<base>`, an
# `<object>` or a form posting somewhere else. A directive nothing
# checks is a directive that can be quietly contradicted by the page it
# is meant to constrain -- which is the shape of the whole finding this
# module was written for.
BASE_TAG = re.compile(r"""<base[^>]*\bhref\s*=\s*['"]?([^'">\s]+)""", re.I)
OBJECT_TAG = re.compile(r"<(object|embed|applet)[\s>]", re.I)
FORM_ACTION = re.compile(r"""<form[^>]*\baction\s*=\s*['"]?([^'">\s]+)""", re.I)
CSS_IMPORT = re.compile(r"""@import\s+(?:url\()?\s*['"]([^'"]+)""", re.I)


def pages_to_check() -> list[Path]:
    """Every page there is: the source, and the build when one exists.

    This module used to look only at `frontend/dist`, which is a build
    artefact and is not committed -- so on any fresh clone the four
    checks below skipped, including three that a registered claim names
    as holding it up. They ran on the machine that wrote them and
    nowhere else, which is the shape this whole exercise is about. CI
    did not save them either: the suite ran before the frontend build.

    The source page is what the build is made from, so an inline script
    or an inline handler is in both. Checking it means these never
    skip; checking the build as well means the artefact that actually
    ships is covered wherever one has been made.
    """
    found = [FRONTEND / "index.html"]
    found += sorted(DIST.glob("*.html"))
    return [path for path in found if path.is_file()]


def built_stylesheets() -> list[Path]:
    return sorted(DIST.rglob("*.css")) + sorted(PUBLIC.rglob("*.css"))


def is_same_origin(url: str) -> bool:
    """A reference a browser would resolve against this origin."""
    # `//host/path` is protocol-relative and goes to another origin, so
    # it has to be rejected before the leading-slash shortcut below.
    if url.startswith("//"):
        return False
    if url.startswith(("/", "./", "../", "#", "?")):
        return True
    return not re.match(r"^[a-z][a-z0-9+.-]*:", url, re.I)


@pytest.fixture(scope="module")
def built() -> list[Path]:
    """Never skips. The source page is always there to check."""
    pages = pages_to_check()
    assert pages, (
        "there is no page to check at all -- not even frontend/index.html, "
        "which is committed"
    )
    return pages


def test_a_page_is_always_available_to_check() -> None:
    """The floor. These checks used to skip on every clone."""
    pages = pages_to_check()
    assert pages, "nothing to check"
    assert any(p.name == "index.html" and p.parent == FRONTEND for p in pages), (
        "the committed source page is not among the pages being checked, so "
        "this module is back to depending on a build artefact"
    )


def test_the_built_artefact_is_checked_when_there_is_one() -> None:
    """And a note when there is not, rather than a silent narrowing."""
    built_pages = sorted(DIST.glob("*.html"))
    checked = pages_to_check()
    if built_pages:
        assert all(page in checked for page in built_pages)
    else:
        # Not a failure: a checkout with no build is ordinary. The
        # source page carries the same inline content, so the checks
        # still run against something real.
        assert len(checked) >= 1


# ══════════════════════════════════════════════════════════════════════
#  The checks
# ══════════════════════════════════════════════════════════════════════


def test_the_policy_is_served_and_has_directives() -> None:
    policy = served_policy()
    assert policy, "no content-security-policy header was sent"
    assert "script-src" in policy


def test_the_built_page_has_no_inline_script(built) -> None:
    """The first of the two violations an audit demonstrated."""
    offenders = []
    for page in built:
        text = page.read_text(encoding="utf-8", errors="replace")
        for body in INLINE_SCRIPT.findall(text):
            if body.strip():
                offenders.append(f"{page.name}: {body.strip()[:60]}")
    assert not offenders, (
        f"inline script in the built page, and script-src is "
        f"{allowed_sources(served_policy(), 'script-src')}: {offenders}"
    )


def test_the_built_page_has_no_inline_event_handler(built) -> None:
    """The second. `onclick=` is inline script as far as a browser cares."""
    offenders = [
        f"{page.name}: {match.group(0)[:60]}"
        for page in built
        for match in EVENT_HANDLER.finditer(
            page.read_text(encoding="utf-8", errors="replace")
        )
    ]
    assert not offenders, offenders


def test_the_built_page_has_no_javascript_url(built) -> None:
    offenders = [
        page.name
        for page in built
        if JAVASCRIPT_URL.search(page.read_text(encoding="utf-8", errors="replace"))
    ]
    assert not offenders, offenders


def test_every_resource_the_page_references_is_same_origin(built) -> None:
    """`default-src 'self'` and every directive under it name one origin."""
    policy = served_policy()
    offenders = []
    for page in built:
        for url in ELEMENT_SOURCE.findall(
            page.read_text(encoding="utf-8", errors="replace")
        ):
            if not is_same_origin(url):
                offenders.append(f"{page.name}: {url}")
    assert not offenders, (
        f"the page loads from another origin under a policy of "
        f"{allowed_sources(policy, 'default-src')}: {offenders}"
    )


def test_every_stylesheet_reference_is_same_origin() -> None:
    """Including `@import` and `url()`, which is where the fonts were."""
    sheets = built_stylesheets()
    assert sheets, "no stylesheets found to check"
    offenders = []
    for sheet in sheets:
        text = sheet.read_text(encoding="utf-8", errors="replace")
        for url in CSS_IMPORT.findall(text) + CSS_URL.findall(text):
            if url.startswith("data:"):
                continue
            if not is_same_origin(url):
                offenders.append(f"{sheet.name}: {url}")
    assert not offenders, offenders


def test_the_runtime_stylesheet_is_inline_and_the_policy_allows_that() -> None:
    """The one place the policy is deliberately wider, and why.

    The five themes are a `<style>` element built at runtime, so
    `style-src` carries `'unsafe-inline'`. This asserts the reason still
    exists: if the themes ever stop being injected, the exception should
    go with them.
    """
    policy = served_policy()
    assert "'unsafe-inline'" in allowed_sources(policy, "style-src")

    css = (REPO / "frontend" / "src" / "css.js").read_text(encoding="utf-8")
    assert "makeCSS" in css and "--void:" in css, (
        "the runtime stylesheet is gone; style-src 'unsafe-inline' should go too"
    )


# ══════════════════════════════════════════════════════════════════════
#  ...and the checks above, shown a page that violates the policy
# ══════════════════════════════════════════════════════════════════════

VIOLATING_PAGE = """<!doctype html>
<html><head>
  <link rel="stylesheet" href="https://fonts.example.invalid/css2?family=X" />
  <script>window.__inline = true;</script>
</head><body>
  <button onclick="doThing()">go</button>
  <a href="javascript:void(0)">link</a>
  <img src="https://cdn.example.invalid/logo.png" />
</body></html>
"""


def test_each_check_fires_on_a_page_that_violates_the_policy(tmp_path) -> None:
    """Exactly the two violations an audit demonstrated, plus three more.

    Without this, every check above passes on a clean page and there is
    no evidence any of them can fail.
    """
    page = tmp_path / "index.html"
    page.write_text(VIOLATING_PAGE, encoding="utf-8")
    text = page.read_text(encoding="utf-8")

    inline = [b for b in INLINE_SCRIPT.findall(text) if b.strip()]
    assert inline, "an inline script was not detected"
    assert EVENT_HANDLER.search(text), "an inline event handler was not detected"
    assert JAVASCRIPT_URL.search(text), "a javascript: URL was not detected"

    remote = [u for u in ELEMENT_SOURCE.findall(text) if not is_same_origin(u)]
    assert len(remote) >= 2, f"off-origin references not detected: {remote}"


@pytest.mark.parametrize(
    "url,same",
    [
        ("/assets/index.js", True),
        ("./thing.css", True),
        ("assets/index.js", True),
        ("#anchor", True),
        ("https://example.invalid/x.js", False),
        ("//example.invalid/x.js", False),
        ("http://example.invalid/x.js", False),
        ("data:text/css,body{}", False),
    ],
)
def test_the_origin_reader_can_tell_them_apart(url: str, same: bool) -> None:
    assert is_same_origin(url) is same


# ══════════════════════════════════════════════════════════════════════
#  The directives that were declared and never evaluated
# ══════════════════════════════════════════════════════════════════════
#
# `base-uri 'self'`, `object-src 'none'` and `form-action 'self'` were
# sent on every response from the first round and checked against the
# page by nothing. Each of the three has a check below and a
# constructed violation beside it, because a detector that has never
# found anything is a detector that may not work.


def offending_bases(text: str) -> list[str]:
    """`<base href>` values that would point the page at another origin."""
    return [url for url in BASE_TAG.findall(text) if not is_same_origin(url)]


def offending_objects(text: str) -> list[str]:
    """Any plugin element at all, because the policy says `'none'`."""
    return [match.group(1).lower() for match in OBJECT_TAG.finditer(text)]


def offending_form_actions(text: str) -> list[str]:
    return [url for url in FORM_ACTION.findall(text) if not is_same_origin(url)]


def test_no_page_rewrites_the_base_url(built) -> None:
    """`base-uri 'self'`.

    A `<base href="https://elsewhere/">` re-points every relative URL
    on the page, so a policy of `'self'` and a page that sets one are
    in direct contradiction.
    """
    offenders = [
        f"{page.name}: {url}"
        for page in built
        for url in offending_bases(page.read_text(encoding="utf-8", errors="replace"))
    ]
    assert not offenders, offenders
    assert "'self'" in allowed_sources(served_policy(), "base-uri"), (
        "base-uri is no longer 'self', so this check is measuring against "
        "a policy that has changed"
    )


def test_the_base_check_would_catch_one() -> None:
    """The control, constructed."""
    assert offending_bases('<base href="https://elsewhere.example/">')
    assert offending_bases("<base href='//elsewhere.example/'>")
    # And does not fire on a page that stays put.
    assert not offending_bases('<base href="/app/">')
    assert not offending_bases("<html><head></head></html>")


def test_no_page_embeds_a_plugin_object(built) -> None:
    """`object-src 'none'` means none, so any such element contradicts it."""
    offenders = [
        f"{page.name}: {tag}"
        for page in built
        for tag in offending_objects(page.read_text(encoding="utf-8", errors="replace"))
    ]
    assert not offenders, offenders
    assert allowed_sources(served_policy(), "object-src") == ["'none'"], (
        "object-src is no longer 'none'"
    )


def test_the_object_check_would_catch_one() -> None:
    assert offending_objects('<object data="x.swf"></object>') == ["object"]
    assert offending_objects("<embed src='x.pdf'>") == ["embed"]
    assert not offending_objects("<div>objection</div>")
    assert not offending_objects("<p>an object lesson</p>")


def test_no_form_posts_to_another_origin(built) -> None:
    """`form-action 'self'`.

    A form is how a page sends what someone typed somewhere else, and
    it is the one violation on this list that moves data outward rather
    than pulling it in.
    """
    offenders = [
        f"{page.name}: {url}"
        for page in built
        for url in offending_form_actions(
            page.read_text(encoding="utf-8", errors="replace")
        )
    ]
    assert not offenders, offenders
    assert "'self'" in allowed_sources(served_policy(), "form-action")


def test_the_form_action_check_would_catch_one() -> None:
    assert offending_form_actions('<form action="https://elsewhere.example/c">')
    assert offending_form_actions("<form method='post' action='//elsewhere/c'>")
    assert not offending_form_actions('<form action="/api/playbooks">')
    assert not offending_form_actions("<form>")


def test_every_directive_in_the_policy_is_evaluated_against_the_page() -> None:
    """The check that stops this list going stale.

    Adding a directive to the policy without adding a check for it is
    how the three above sat unevaluated. Directives that cannot be
    evaluated by reading a file are named here with the reason, so the
    list is a statement rather than a gap.
    """
    evaluated = {
        "script-src",       # inline script, inline handlers, javascript: URLs
        "style-src",        # the 'unsafe-inline' reason is asserted
        "img-src",          # same-origin resource references
        "font-src",
        "default-src",
        "base-uri",
        "object-src",
        "form-action",
    }
    runtime_only = {
        # A fetch to another origin happens when the code runs. Reading
        # the bundle cannot tell where it will connect.
        "connect-src",
        # Whether another site frames this one is decided in that other
        # site's browser, not in this page.
        "frame-ancestors",
    }
    unaccounted = set(served_policy()) - evaluated - runtime_only
    assert not unaccounted, (
        f"these directives are sent and nothing checks the page against "
        f"them: {sorted(unaccounted)}. Add a check, or name it here with "
        f"the reason it cannot be one."
    )

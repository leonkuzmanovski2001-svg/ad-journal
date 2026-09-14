"""Static serving must not be talked out of its own directory.

The application serves its frontend from the same origin as the API,
which means this process resolves client-supplied path strings against a
directory on disk. Three layers are tested here: the resolver on its
own, the resolver reached over HTTP with percent-encoded input, and the
resolver reached through a hand-built ASGI scope that no client has had
a chance to normalise. A check that is correct in isolation is worth
nothing if the request never reaches it.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from ad_journal.main import create_app
from ad_journal.static import is_servable, resolve_static_path
from conftest import make_settings

SECRET_MARKER = "THIS-FILE-IS-OUTSIDE-THE-STATIC-ROOT"


@pytest.fixture
def tree(tmp_path: Path) -> dict[str, Path]:
    """A static root with siblings that must never be served."""
    root = tmp_path / "dist"
    root.mkdir()
    (root / "index.html").write_text("<!doctype html><title>app</title>", encoding="utf-8")
    (root / "app.js").write_text("console.log(1)", encoding="utf-8")
    assets = root / "assets"
    assets.mkdir()
    (assets / "style.css").write_text("body{}", encoding="utf-8")

    # Siblings of the root, standing in for the .env and the database
    # that sit beside a real deployment's built frontend.
    (tmp_path / "secret.txt").write_text(SECRET_MARKER, encoding="utf-8")
    (tmp_path / ".env").write_text(f"SESSION_SECRET={SECRET_MARKER}", encoding="utf-8")

    return {"root": root, "outside": tmp_path}


@pytest.fixture
def client(tree) -> TestClient:
    app = create_app(make_settings(static_root=str(tree["root"])))
    return TestClient(app, base_url="https://testserver")


# ══════════════════════════════════════════════════════════════════════
#  The resolver
# ══════════════════════════════════════════════════════════════════════

ESCAPES = [
    # Plain traversal, in the form the resolver actually receives once
    # the ASGI server has decoded the request path.
    "../secret.txt",
    "../../secret.txt",
    "../.env",
    "assets/../../secret.txt",
    "./../secret.txt",
    # Backslash separators. Traversal on Windows, an odd filename on
    # Linux. Rejected outright so the behaviour does not depend on which
    # host the application happens to be running on.
    "..\\secret.txt",
    "..\\..\\.env",
    "assets\\..\\..\\secret.txt",
    # A Windows drive letter, which would discard the root when joined.
    "C:\\Windows\\win.ini",
    # Null byte truncation.
    "index.html\x00.png",
]

# Paths that look like an escape and are not one. A URL path always
# begins with a slash, so the leading slash is stripped before joining
# and these land inside the root like any other request -- `/etc/passwd`
# asks for `<root>/etc/passwd`, which is a miss, not a disclosure.
# Listed separately because "looks absolute" and "escapes the root" are
# different things.
CONTAINED_BUT_ODD = ["/etc/passwd", "//server/share/file"]

LEGITIMATE = ["index.html", "app.js", "assets/style.css", "/index.html", ""]

ROUTE_LIKE = ["trades/AD-1041", "insights"]


@pytest.mark.parametrize("attempt", ESCAPES)
def test_the_resolver_refuses_to_escape_the_root(tree, attempt) -> None:
    assert resolve_static_path(tree["root"], attempt) is None


@pytest.mark.parametrize(
    "attempt", ESCAPES + CONTAINED_BUT_ODD + LEGITIMATE + ROUTE_LIKE
)
def test_the_resolver_never_returns_a_path_outside_the_root(tree, attempt) -> None:
    """The property, stated once, over every input in this file.

    None is one acceptable answer. A path inside the root is the other.
    There is no third.
    """
    resolved = resolve_static_path(tree["root"], attempt)
    if resolved is not None:
        assert resolved.is_relative_to(tree["root"].resolve())


@pytest.mark.parametrize("requested", LEGITIMATE)
def test_the_resolver_allows_real_files(tree, requested) -> None:
    resolved = resolve_static_path(tree["root"], requested)
    assert resolved is not None
    assert is_servable(resolved)


@pytest.mark.parametrize("requested", ROUTE_LIKE)
def test_an_unknown_in_root_path_resolves_but_is_not_a_file(tree, requested) -> None:
    """A frontend route, not an escape. Distinguishing the two matters."""
    resolved = resolve_static_path(tree["root"], requested)
    assert resolved is not None
    assert not is_servable(resolved)


def test_a_symlink_out_of_the_root_is_contained(tree) -> None:
    """Realpath containment, not string containment.

    A purely textual check on the requested path passes this and then
    serves the file.
    """
    link = tree["root"] / "escape.txt"
    try:
        link.symlink_to(tree["outside"] / "secret.txt")
    except (OSError, NotImplementedError):
        pytest.skip("creating a symlink requires privileges on this host")

    assert resolve_static_path(tree["root"], "escape.txt") is None


# ══════════════════════════════════════════════════════════════════════
#  Over HTTP, percent-encoded
# ══════════════════════════════════════════════════════════════════════

SPECIFIED_ENCODINGS = [
    "/..%2fsecret.txt",
    "/%2e%2e%2fsecret.txt",
    "/..%5csecret.txt",
]

ENCODED_ESCAPES = SPECIFIED_ENCODINGS + [
    "/../secret.txt",
    "/..%2F.env",
    "/%2E%2E%2F.env",
    "/assets/..%2f..%2fsecret.txt",
    "/..%252fsecret.txt",
    "/%2e%2e/secret.txt",
    "/....//secret.txt",
    "/..%c0%afsecret.txt",
]


@pytest.mark.parametrize("path", ENCODED_ESCAPES)
def test_encoded_traversal_never_returns_a_file_outside_the_root(client, path) -> None:
    """The load-bearing assertion is the body, not the status code.

    A 404 carrying the secret would still be a disclosure, and so would
    a redirect that a client follows to the file.
    """
    response = client.get(path, follow_redirects=True)
    assert SECRET_MARKER not in response.text, f"{path} disclosed a file outside the root"


@pytest.mark.parametrize("path", SPECIFIED_ENCODINGS)
def test_the_three_specified_encodings_return_404(client, path) -> None:
    response = client.get(path, follow_redirects=False)
    assert response.status_code == 404, (
        f"{path} returned {response.status_code}; traversal must 404"
    )


def test_a_real_asset_is_served(client) -> None:
    response = client.get("/assets/style.css")
    assert response.status_code == 200
    assert "body{}" in response.text


def test_an_unknown_route_falls_back_to_the_bundle(client) -> None:
    """Client-side routing works, for paths inside the root."""
    response = client.get("/trades")
    assert response.status_code == 200
    assert "<title>app</title>" in response.text


def test_the_fallback_never_fires_for_an_escape(client) -> None:
    """An escape must 404, never quietly become the index page.

    Serving index.html for a traversal attempt looks harmless and means
    the containment check has been reduced to a redirect.
    """
    response = client.get("/..%2fsecret.txt")
    assert response.status_code == 404
    assert "<title>app</title>" not in response.text


def test_a_missing_asset_does_not_return_html(client) -> None:
    """A missing script must not come back as the index page.

    The browser then reports a MIME type error instead of the 404 that
    says what actually happened.
    """
    response = client.get("/assets/missing.js")
    assert response.status_code == 404
    assert "<title>app</title>" not in response.text


def test_an_escape_and_a_missing_asset_are_indistinguishable(client) -> None:
    """Same status, same body.

    A 403 for the escape -- or a 404 for one and a 200 for the other --
    confirms to a prober that their traversal syntax reached the
    application and that something is there.
    """
    escape = client.get("/..%2fsecret.txt")
    missing = client.get("/assets/nope.css")
    assert escape.status_code == missing.status_code == 404
    assert escape.text == missing.text


# ══════════════════════════════════════════════════════════════════════
#  Raw ASGI, bypassing the client's own URL handling
# ══════════════════════════════════════════════════════════════════════


def _raw_get(app, raw_path: str) -> tuple[int, bytes]:
    """Drive the ASGI app with an exact path, whatever a client would do.

    An HTTP client may normalise a path before it is sent, which would
    mean the hostile string never reaches the application and the test
    passes without testing anything. This puts it straight into the
    scope, in the form a server hands over after decoding.
    """
    import anyio

    messages: list[dict] = []

    async def run() -> None:
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.1"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": raw_path,
            "raw_path": raw_path.encode("utf-8"),
            "query_string": b"",
            "root_path": "",
            "headers": [(b"host", b"testserver")],
            "client": ("127.0.0.1", 1234),
            "server": ("testserver", 443),
        }

        async def receive() -> dict:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict) -> None:
            messages.append(message)

        await app(scope, receive, send)

    anyio.run(run)

    status = next(m["status"] for m in messages if m["type"] == "http.response.start")
    body = b"".join(
        m.get("body", b"") for m in messages if m["type"] == "http.response.body"
    )
    return status, body


RAW_ESCAPES = [
    "/../secret.txt",
    "/../../secret.txt",
    "/../.env",
    "/..\\secret.txt",
    "/assets/../../secret.txt",
    "/./../.env",
    "/index.html\x00.png",
]


@pytest.mark.parametrize("raw_path", RAW_ESCAPES)
def test_raw_asgi_traversal_is_contained(tree, raw_path) -> None:
    app = create_app(make_settings(static_root=str(tree["root"])))
    status, body = _raw_get(app, raw_path)
    assert SECRET_MARKER.encode() not in body, (
        f"{raw_path} disclosed a file outside the root"
    )
    assert status == 404, f"{raw_path} returned {status}"


def test_raw_asgi_serves_a_legitimate_file(tree) -> None:
    """The raw harness is not simply failing everything."""
    app = create_app(make_settings(static_root=str(tree["root"])))
    status, body = _raw_get(app, "/assets/style.css")
    assert status == 200
    assert b"body{}" in body


def test_a_directory_junction_out_of_the_root_is_contained(tree) -> None:
    """The Windows counterpart to the symlink test.

    `Path.symlink_to` needs administrator rights or Developer Mode on
    Windows, so the symlink test above skips on most Windows machines --
    which left realpath containment unverified on the platform this is
    developed on. A directory junction needs no privileges, resolves the
    same way, and is the redirection a Windows attacker would actually
    have available.
    """
    if sys.platform != "win32":
        pytest.skip("junctions are a Windows construct")

    link = tree["root"] / "escape"
    result = subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(link), str(tree["outside"])],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        pytest.skip("could not create a junction on this host")

    assert link.exists(), "the junction was reported created but is not there"
    # The junction really does reach the file, so a pass below means
    # containment refused it rather than the path being broken.
    assert (link / "secret.txt").read_text(encoding="utf-8") == SECRET_MARKER

    assert resolve_static_path(tree["root"], "escape/secret.txt") is None


def test_a_font_is_served_as_a_font(tmp_path) -> None:
    """`.woff2` is missing from the system type table on some platforms.

    An unknown type is served as `application/octet-stream`, which
    browsers load anyway -- so nothing looks broken while the response
    also carries `X-Content-Type-Options: nosniff`, which tells the
    browser not to guess. Two things pointing in opposite directions,
    neither of them noticed.
    """
    import mimetypes

    assert mimetypes.guess_type("x.woff2")[0] == "font/woff2"

    root = tmp_path / "dist"
    (root / "fonts").mkdir(parents=True)
    (root / "index.html").write_text("<!doctype html>", encoding="utf-8")
    (root / "fonts" / "a.woff2").write_bytes(b"wOF2" + b"\x00" * 32)

    client = TestClient(
        create_app(make_settings(static_root=str(root))), base_url="https://testserver"
    )
    response = client.get("/fonts/a.woff2")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("font/woff2"), (
        response.headers["content-type"]
    )
    assert response.headers["x-content-type-options"] == "nosniff"

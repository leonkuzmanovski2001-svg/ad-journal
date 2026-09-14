"""The security response headers, in one place.

Two things add them: the HTTP middleware in `main`, and the body-size
middleware, which sits outside that one and therefore has to put them on
its own refusal. Written out twice, one copy would eventually be the
stale one.

Enforced by tests/test_hardening.py::test_security_headers_are_present
and ::test_the_refusal_carries_the_security_headers.
"""

from __future__ import annotations

# A self-contained bundle served from one origin, so the policy can be
# as narrow as the application actually needs.
#
# `style-src` allows inline styles because the interface builds its
# theme as a `<style>` element at runtime -- that is what the five
# themes are -- and a `<style>` element counts as an inline style. The
# scripts do not need the same latitude: the build emits external
# modules and nothing inlines a script, so `script-src` stays at
# `'self'`, which is the half that matters for injected markup.
#
# `frame-ancestors` repeats X-Frame-Options for the browsers that
# honour the policy and ignore the header.
CONTENT_SECURITY_POLICY = "; ".join(
    (
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        "font-src 'self'",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    )
)

SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
}

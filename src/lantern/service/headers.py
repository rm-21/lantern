"""The security headers the service sends on every response (DESIGN.md §10.3).

The policy ships with the code, so Caddy adds none. Everything comes from the site itself, plus
inline scripts and styles. Two allowances serve the theme and still reach no other site: the
search runs in a worker loaded from the site, and the theme's icons are ``data:`` images in its
stylesheets.
"""

CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self' 'unsafe-inline'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        "worker-src 'self'",
        "frame-src 'none'",
        "object-src 'none'",
        "frame-ancestors 'none'",
        "base-uri 'none'",
        "form-action 'self'",
    ]
)

SECURITY_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
"""Each header's name and value."""

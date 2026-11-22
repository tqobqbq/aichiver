"""Opaque browser origins for archive views served through the console address."""


def sandbox_headers(origin: str, *, forms: bool = False) -> dict[str, str]:
    archive = f"{origin}/replay/render/"
    form_action = archive if forms else "'none'"
    return {
        "Content-Security-Policy": (
            "sandbox allow-scripts allow-forms; default-src 'none'; "
            f"script-src 'unsafe-inline' {archive}; style-src 'unsafe-inline' {archive}; "
            f"img-src data: blob: {archive}; media-src data: blob: {archive}; font-src data: {archive}; "
            f"connect-src {archive}; frame-src {archive}; "
            f"form-action {form_action}; "
            f"base-uri 'none'; object-src 'none'; frame-ancestors {origin}"
        ),
        "Access-Control-Allow-Origin": "*",
        "Cross-Origin-Resource-Policy": "cross-origin",
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
    }

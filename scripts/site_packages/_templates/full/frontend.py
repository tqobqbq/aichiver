from site_package_sdk import FrontendActionRequest, FrontendActionResult


def handle(ctx, request: FrontendActionRequest) -> FrontendActionResult:
    del ctx
    return FrontendActionResult(
        payload={"action": request.action, "received": request.payload},
    )


__all__ = ["handle"]

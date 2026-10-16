"""Read a published archive through its real frontend with external requests blocked."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import async_playwright


async def evaluate(origin: str, name: str, output: Path) -> dict[str, object]:
    output.mkdir(parents=True, exist_ok=True)
    report: dict[str, object] = {"origin": origin, "frontend": name, "checks": []}
    console: list[dict[str, str]] = []
    external: list[str] = []
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        context = await browser.new_context(viewport={"width": 1280, "height": 960})

        async def route(request_route):
            parsed = urlsplit(request_route.request.url)
            local_hosts = {urlsplit(origin).hostname, "localhost", "127.0.0.1", "::1"}
            if parsed.scheme not in {"http", "https"} or parsed.hostname in local_hosts:
                await request_route.continue_()
            else:
                external.append(request_route.request.url)
                await request_route.abort()

        await context.route("**/*", route)
        page = await context.new_page()
        page.on("console", lambda message: console.append({"type": message.type, "text": message.text}))
        page.on("pageerror", lambda error: console.append({"type": "pageerror", "text": str(error)}))
        response = await page.goto(f"{origin}/frontend/{name}/", wait_until="networkidle")
        report["page_status"] = None if response is None else response.status
        report["page_url"] = page.url
        report["csp"] = None if response is None else response.headers.get("content-security-policy")
        endpoint = page.url.split("#", 1)[0].rstrip("/") + "/_action"

        async def action(action_name: str, payload: dict) -> dict:
            result = await page.evaluate(
                """async ({endpoint, action, payload}) => {
                    const r = await fetch(endpoint, {method:'POST',
                        headers:{'Content-Type':'application/json'},
                        body:JSON.stringify({action,payload})});
                    return {status:r.status, data:await r.json()};
                }""",
                {"endpoint": endpoint, "action": action_name, "payload": payload},
            )
            if result["status"] != 200:
                raise RuntimeError(f"{action_name}: HTTP {result['status']}: {result['data']}")
            return result["data"]

        for kind in ("novel", "artwork"):
            listing = await action("browse", {"kind": kind, "page": 1})
            items = listing.get("items", [])
            if not items:
                report["checks"].append({"kind": kind, "status": "no_archived_item"})
                continue
            item = items[0]
            identity = {"kind": kind, "id": item["id"]}
            content = await action("read", identity)
            await page.evaluate("identity => {location.hash=identity.kind+'/'+identity.id}", identity)
            await page.get_by_role("heading", name=content["title"], exact=True).wait_for()
            check: dict[str, object] = {**identity, "text_characters": len(content.get("text") or ""),
                "available_media": sum(bool(m["available"]) for m in content.get("media", []))}
            if kind == "novel":
                check["text_visible"] = await page.locator("#detail pre").all_text_contents()
                check["text_visible"] = (content.get("text") or "") in check["text_visible"]
            else:
                media = next((m for m in content.get("media", []) if m["available"]), None)
                if media is not None:
                    label = ("Load animation and original ZIP" if media["role"] == "animation"
                             else f"Load {media['role']} {media['ordinal'] + 1}")
                    await page.get_by_role("button", name=label, exact=True).click()
                    await page.locator("#detail img").first.wait_for(state="attached")
                    await page.wait_for_function("[...document.querySelectorAll('#detail img')].every(i=>i.complete)")
                    check["images"] = await page.locator("#detail img").evaluate_all(
                        "images => images.map(i=>({scheme:i.src.split(':')[0], complete:i.complete, width:i.naturalWidth,height:i.naturalHeight}))"
                    )
            await page.screenshot(path=str(output / f"{kind}.png"), full_page=True)
            report["checks"].append(check)
        report["blocked_external_requests"] = external
        report["console"] = console
        await browser.close()
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", default="http://localhost:8000")
    parser.add_argument("--frontend", default="pixiv-archive")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = asyncio.run(evaluate(args.origin.rstrip("/"), args.frontend, args.output))
    (args.output / "browser-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()

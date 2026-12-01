"""Headless Playwright browser inspector for the local Angular 22 UI."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

from .models import BrowserCheckResult, Manifest


class BrowserInspector:
    """Visits local UI routes, logs in via LDAP form if configured, and collects diagnostics."""

    def __init__(
        self,
        manifest: Manifest,
        screenshots_dir: Path,
        default_ui_url: str,
        ldap_user: str = "",
        ldap_password: str = "",
    ) -> None:
        self.manifest = manifest
        self.screenshots_dir = screenshots_dir
        self.default_ui_url = default_ui_url
        self.ldap_user = ldap_user
        self.ldap_password = ldap_password

    async def inspect(
        self,
        routes: list[str],
        base_url: str | None = None,
        login_first: bool = True,
    ) -> list[BrowserCheckResult]:
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            return [
                BrowserCheckResult(
                    url=base_url or self.default_ui_url,
                    route=routes[0] if routes else "/",
                    ok=False,
                    error=(
                        "Playwright is not installed. Run `pip install 'vscode-harness-backend[browser]' "
                        "&& playwright install chromium` to enable live browser inspection."
                    ),
                )
            ]

        ui_cfg = self.manifest.repos.get("ui")
        target_base = (base_url or (ui_cfg.devUrl if ui_cfg and ui_cfg.devUrl else self.default_ui_url)).rstrip("/")
        self.screenshots_dir.mkdir(parents=True, exist_ok=True)
        results: list[BrowserCheckResult] = []

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context(viewport={"width": 1440, "height": 900})
            page = await context.new_page()

            if login_first and ui_cfg and ui_cfg.auth and self.ldap_user and self.ldap_password:
                login_url = urljoin(f"{target_base}/", ui_cfg.auth.loginRoute.lstrip("/"))
                try:
                    await page.goto(login_url, wait_until="networkidle", timeout=15_000)
                    await page.fill(ui_cfg.auth.usernameSelector, self.ldap_user)
                    await page.fill(ui_cfg.auth.passwordSelector, self.ldap_password)
                    await page.click(ui_cfg.auth.submitSelector)
                    await page.wait_for_load_state("networkidle", timeout=15_000)
                except Exception:
                    # Continue to route checks so the actual route failure/redirect is captured.
                    pass

            for route in routes:
                clean_route = "/" + route.lstrip("/")
                full_url = f"{target_base}{clean_route}"
                console_errors: list[str] = []
                failed_requests: list[str] = []

                def on_console(msg) -> None:
                    if msg.type == "error":
                        console_errors.append(msg.text)

                def on_response(resp) -> None:
                    if resp.status >= 400:
                        failed_requests.append(f"{resp.status} {resp.url}")

                page.on("console", on_console)
                page.on("response", on_response)

                status_code: int | None = None
                title = ""
                dom_summary = ""
                screenshot_path: str | None = None
                err_msg: str | None = None

                try:
                    resp = await page.goto(full_url, wait_until="networkidle", timeout=20_000)
                    status_code = resp.status if resp else None
                    title = await page.title()
                    dom_summary = await page.evaluate(
                        "() => (document.body?.innerText || '').trim().slice(0, 800)"
                    )
                    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
                    safe_route = clean_route.strip("/").replace("/", "_") or "root"
                    shot = self.screenshots_dir / f"{stamp}_{safe_route}.png"
                    await page.screenshot(path=str(shot), full_page=True)
                    screenshot_path = str(shot)
                except Exception as exc:
                    err_msg = str(exc)
                finally:
                    page.remove_listener("console", on_console)
                    page.remove_listener("response", on_response)

                ok = (
                    err_msg is None
                    and (status_code is None or status_code < 400)
                    and len(console_errors) == 0
                    and len(failed_requests) == 0
                )
                results.append(
                    BrowserCheckResult(
                        url=full_url,
                        route=clean_route,
                        ok=ok,
                        status_code=status_code,
                        title=title,
                        console_errors=console_errors[:20],
                        failed_requests=failed_requests[:20],
                        dom_summary=dom_summary,
                        screenshot_path=screenshot_path,
                        error=err_msg,
                    )
                )

            await browser.close()
        return results

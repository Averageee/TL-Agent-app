"""Playwright discovery orchestration with bounded, read-only stages."""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import replace
from typing import Any, Callable, Dict

from .discovery_auth import login
from .discovery_capture import NetworkRecorder, script_candidates
from .discovery_common import (
    browser_app_ready_timeout_ms,
    browser_navigation_timeout_ms,
    find_row_list,
    response_fields,
    same_origin,
    semantic_tags,
)
from .discovery_inference import analyze_operations, build_operations, login_configuration
from .discovery_navigation import explore_pages
from .models import DiscoveryResult, OperationCatalog, SystemProfile


# Preserve the internal names used by existing plugin tests and callers.
_build_operations = build_operations
_login_configuration = login_configuration


def discover_with_browser(
    profile: SystemProfile,
    credentials: Dict[str, str],
    *,
    progress: Callable[..., None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> DiscoveryResult:
    """Use Playwright to log in, explore safe UI actions and capture read APIs."""
    try:
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise RuntimeError("Playwright is not installed for business discovery") from exc

    def update(**changes: Any) -> None:
        if cancelled and cancelled():
            from .jobs import DiscoveryCancelled

            raise DiscoveryCancelled("business discovery cancelled")
        if progress is not None:
            progress(**changes)

    script_urls: set[str] = set()
    current = {"label": "", "page_title": ""}
    login_info: Dict[str, Any] = {}
    discovery_profile = profile

    with sync_playwright() as playwright:
        executable = next((
            shutil.which(name) for name in ("google-chrome", "chromium", "chromium-browser")
            if shutil.which(name)
        ), None)
        launch_args = {"headless": True, "args": ["--disable-dev-shm-usage", "--no-sandbox"]}
        if executable:
            launch_args["executable_path"] = executable
        browser = playwright.chromium.launch(**launch_args)
        context_options: Dict[str, Any] = {
            "ignore_https_errors": not profile.verify_tls,
            "accept_downloads": False,
        }
        if profile.credential.auth_type == "basic":
            context_options["http_credentials"] = {
                "username": credentials.get("username", ""),
                "password": credentials.get("password", ""),
            }
        extra_headers: Dict[str, str] = {}
        if profile.credential.auth_type == "bearer":
            extra_headers["Authorization"] = f"Bearer {credentials.get('token', '')}"
        elif profile.credential.auth_type == "api_key":
            header = str(profile.connector_config.get("api_key_header") or "X-API-Key")
            extra_headers[header] = credentials.get("api_key", "")
        if extra_headers:
            context_options["extra_http_headers"] = extra_headers
        context = browser.new_context(**context_options)
        page = context.new_page()
        recorder = NetworkRecorder(profile, current)
        recorder.attach(page)
        try:
            update(phase="authenticating", progress=8, message="正在登录业务系统")
            navigation_timeout_ms = browser_navigation_timeout_ms(profile)
            try:
                page.goto(
                    profile.base_url,
                    wait_until="domcontentloaded",
                    timeout=navigation_timeout_ms,
                )
            except PlaywrightTimeoutError as exc:
                raise RuntimeError(
                    "业务系统页面未能在 "
                    f"{navigation_timeout_ms // 1000} 秒内完成初始加载；"
                    "请检查服务器到该系统的网络以及页面静态资源"
                ) from exc
            current["page_title"] = page.title()
            for src in page.locator("script[src]").evaluate_all("items => items.map(x => x.src)"):
                script_urls.add(str(src))
            current["label"] = "login"
            login_outcome = login(page, profile, credentials, recorder)
            login_info = login_outcome.info
            if profile.credential.auth_type == "form" and not login_outcome.confirmed:
                signals = login_outcome.signals
                raise RuntimeError(
                    "form login was not confirmed "
                    f"(reason={login_outcome.reason}, "
                    f"login_requests={signals.get('login_requests', 0)}, "
                    f"url_changed={signals.get('url_changed', 0)}, "
                    f"login_form_gone={signals.get('login_form_gone', 0)}, "
                    f"app_shell={signals.get('app_shell', 0)}, "
                    f"response_success={signals.get('response_success', 0)}, "
                    f"response_failure={signals.get('response_failure', 0)}, "
                    f"request_pending={signals.get('request_pending', 0)})"
                )
            trusted_origins = recorder.trust_login_api_origins()
            if trusted_origins:
                discovery_profile = replace(
                    profile,
                    connector_config={
                        **profile.connector_config,
                        "api_origins": sorted(trusted_origins),
                    },
                )
            if not same_origin(profile.base_url, page.url):
                raise RuntimeError("system redirected to a cross-origin login page")
            current["label"] = ""
            try:
                page.wait_for_function(
                    """() => {
                      const visible = node => {
                        const style = getComputedStyle(node);
                        const box = node.getBoundingClientRect();
                        return style.visibility !== 'hidden' && style.display !== 'none' && box.width > 0 && box.height > 0;
                      };
                      if (Array.from(document.querySelectorAll('input[type="password"]')).some(visible)) return false;
                      const selectors = [
                        'nav', 'aside', '[role="menu"]', '[role="menubar"]',
                        '.el-menu', '[class*="v-menu"]'
                      ];
                      return selectors.some(selector => Array.from(document.querySelectorAll(selector)).some(visible));
                    }""",
                    timeout=browser_app_ready_timeout_ms(profile),
                )
            except PlaywrightTimeoutError:
                pass

            navigation = explore_pages(
                page,
                profile,
                credentials,
                current,
                recorder.captures,
                script_urls,
                update,
            )
            visited_pages = max(
                len(navigation.visited),
                len({
                    item.get("route") for item in navigation.module_coverage
                    if item.get("status") == "visited" and item.get("route")
                }),
            )
            update(
                phase="analyzing_assets",
                progress=76,
                message="正在分析接口证据与前端资源",
                metrics={
                    "visited_pages": visited_pages,
                    "captured_requests": len(recorder.captures),
                    "safe_actions": navigation.action_count,
                    "menu_actions": navigation.menu_actions,
                },
            )
            asset_candidates = script_candidates(context, script_urls, profile.base_url)
        finally:
            context.close()
            browser.close()

    operations, candidate_ledger = analyze_operations(discovery_profile, recorder.captures)
    for path in sorted(asset_candidates)[:300]:
        digest = hashlib.sha256(path.encode("utf-8")).hexdigest()[:16]
        candidate_ledger.append({
            "candidate_id": f"script-{digest}",
            "source": "script",
            "method": "",
            "path": path[:500],
            "page": "",
            "action": "",
            "status": "rejected",
            "reason": "script_only_unverified",
            "operation_id": "",
        })
    if not operations:
        shapes = []
        for capture in recorder.captures[:10]:
            rows_path, _rows = find_row_list(capture.get("response_body"))
            shapes.append(
                f"{capture.get('method')}:{capture.get('status')}:"
                f"label={'yes' if capture.get('label') else 'no'}:"
                f"rows={'yes' if rows_path else 'no'}"
            )
        raise RuntimeError(
            "no verified read-only JSON operations were observed "
            f"(visited_pages={visited_pages}, safe_actions={navigation.action_count}, "
            f"captured_requests={len(recorder.captures)}, skipped_unsafe={navigation.skipped_unsafe}, "
            f"menu_actions={navigation.menu_actions}, page_errors={recorder.page_error_count}, "
            f"cross_origin_api_candidates={len(recorder.cross_origin_api_origins)}, "
            f"mislabeled_json={recorder.mislabeled_json_responses}, "
            f"capture_shapes={','.join(shapes) or 'none'})"
        )
    connector_config = login_configuration(discovery_profile, login_info, recorder.captures)
    report = {
        "visited_pages": visited_pages,
        "captured_requests": len(recorder.captures),
        "script_candidates": len(asset_candidates),
        "skipped_unsafe_actions": navigation.skipped_unsafe,
        "login_confirmed": int(login_outcome.confirmed),
        "login_requests": len(recorder.login_requests),
        "menu_actions": navigation.menu_actions,
        "safe_actions": navigation.action_count,
        "cross_origin_api_candidates": len(recorder.cross_origin_api_origins),
        "trusted_api_origins": len(recorder.trusted_api_origins),
        "mislabeled_json_responses": recorder.mislabeled_json_responses,
        "rejected_content_types": recorder.rejected_content_types,
        "candidate_count": len(candidate_ledger),
        "module_coverage": navigation.module_coverage,
        "candidate_ledger": candidate_ledger,
    }
    return DiscoveryResult(
        source="playwright-network",
        catalog=OperationCatalog(operations=operations, source="playwright-network"),
        connector_config=connector_config,
        report=report,
    )

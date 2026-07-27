"""Bounded, read-only page and SPA navigation exploration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict
from urllib.parse import urlsplit, urlunsplit

from .discovery_auth import fill_safe_controls
from .discovery_common import (
    SAFE_TEXT,
    UNSAFE_TEXT,
    browser_navigation_timeout_ms,
    same_origin,
)
from .models import SystemProfile


MAX_PAGES = 30
MAX_ACTIONS = 60
_ACTION_SELECTOR = ", ".join((
    "button:visible",
    "[role='button']:visible",
    "a:not([href]):visible",
    "[role='menuitem']:visible",
    "[role='treeitem']:visible",
    ".el-menu-item:visible",
    ".el-submenu__title:visible",
    ".el-sub-menu__title:visible",
    ".ant-menu-item:visible",
    ".ant-menu-submenu-title:visible",
))


@dataclass
class NavigationReport:
    visited: set[str]
    action_count: int
    menu_actions: int
    skipped_unsafe: int
    module_coverage: list[Dict[str, str]]


def _route_key(url: str) -> str:
    parsed = urlsplit(url)
    fragment = parsed.fragment if parsed.fragment else ""
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", fragment))


def _candidate_metadata(item: Any) -> Dict[str, Any]:
    loaded = item.evaluate(
        """node => {
          const role = String(node.getAttribute('role') || '').toLowerCase();
          const classes = String(node.className || '');
          const menuClass = /(?:^|\\s)(?:el-menu-item|el-submenu__title|el-sub-menu__title|ant-menu-item|ant-menu-submenu-title)(?:\\s|$)/.test(classes);
          return {
            in_navigation: !!node.closest('nav,header,aside,[role=navigation],[role=menu]'),
            is_menu: role === 'menuitem' || role === 'treeitem' || menuClass,
            is_submenu_container: role === 'menuitem' && /(?:^|\\s)el-sub-menu(?:\\s|$)/.test(classes),
          };
        }"""
    )
    return loaded if isinstance(loaded, dict) else {}


def _menu_label(item: Dict[str, Any]) -> str:
    meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
    return str(
        item.get("title")
        or item.get("menuName")
        or item.get("name")
        or meta.get("title")
        or ""
    ).strip()[:160]


def _route_url(base_url: str, route: str) -> str:
    value = str(route or "").strip()
    if not value or value.startswith(("javascript:", "data:")):
        return ""
    if value.startswith(("http://", "https://")):
        return value if same_origin(base_url, value) else ""
    parsed = urlsplit(base_url)
    shell = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    if value.startswith("#") or parsed.fragment:
        value = value if value.startswith("#") else f"#{value}"
        return f"{shell}{value}"
    if not value.startswith("/"):
        value = f"/{value}"
    path_parts = [item for item in parsed.path.split("/") if item]
    app_root = f"/{path_parts[0]}" if path_parts else ""
    target_path = value if not app_root or value == app_root or value.startswith(f"{app_root}/") else f"{app_root}{value}"
    return urlunsplit((parsed.scheme, parsed.netloc, target_path, "", ""))


def permission_routes(
    captures: list[Dict[str, Any]],
    base_url: str,
) -> list[Dict[str, str]]:
    """Extract route metadata from captured permission-menu responses."""
    routes: list[Dict[str, str]] = []
    seen: set[str] = set()

    def walk(value: Any, *, in_menu: bool = False, parent_route: str = "") -> None:
        if isinstance(value, list):
            for child in value[:200]:
                walk(child, in_menu=in_menu, parent_route=parent_route)
            return
        if not isinstance(value, dict):
            return
        raw_route = next((
            value.get(key) for key in ("path", "route", "url")
            if isinstance(value.get(key), str) and value.get(key).strip()
        ), "")
        normalized_route = str(raw_route or "").strip()
        if normalized_route and not normalized_route.startswith(("/", "#", "http://", "https://")):
            normalized_route = f"{parent_route.rstrip('/')}/{normalized_route}" if parent_route else f"/{normalized_route}"
        current_route = normalized_route or parent_route
        if in_menu and normalized_route:
            target = _route_url(base_url, normalized_route)
            if target and target not in seen and not UNSAFE_TEXT.search(normalized_route):
                seen.add(target)
                routes.append({
                    "module": _menu_label(value) or normalized_route[:160],
                    "route": target,
                    "source": "permission",
                })
        for key, child in list(value.items())[:100]:
            key_name = str(key).lower().replace("_", "")
            child_in_menu = in_menu or key_name in {"menus", "menulist", "routelist"}
            walk(child, in_menu=child_in_menu, parent_route=current_route)

    for capture in captures[:300]:
        walk(capture.get("response_body"))
    return routes[:MAX_PAGES]


def _coverage_item(
    *,
    module: str,
    route: str,
    source: str,
    status: str,
    reason: str = "",
) -> Dict[str, str]:
    return {
        "module": str(module or "")[:160],
        "route": _route_key(str(route or ""))[:500],
        "source": str(source or "")[:24],
        "status": str(status or "")[:24],
        "reason": str(reason or "")[:64],
    }


def explore_pages(
    page: Any,
    profile: SystemProfile,
    credentials: Dict[str, str],
    current: Dict[str, str],
    captures: list[Dict[str, Any]],
    script_urls: set[str],
    update: Callable[..., None],
) -> NavigationReport:
    visited: set[str] = set()
    queued: list[Dict[str, str]] = [{
        "module": page.title() or "initial page",
        "route": page.url,
        "source": "initial",
    }]
    action_keys: set[str] = set()
    module_coverage: list[Dict[str, str]] = []
    skipped_unsafe = 0
    action_count = 0
    menu_actions = 0

    while queued and len(visited) < MAX_PAGES and action_count < MAX_ACTIONS:
        update(
            phase="exploring",
            progress=min(72, 18 + len(visited) * 2),
            message=f"正在探索页面与查询操作（{len(visited)}/{MAX_PAGES}）",
            metrics={
                "visited_pages": len(visited),
                "captured_requests": len(captures),
                "safe_actions": action_count,
                "menu_actions": menu_actions,
            },
        )
        target_info = queued.pop(0)
        target = target_info["route"]
        if target_info.get("source") == "initial" and page.url != target and same_origin(profile.base_url, page.url):
            target = page.url
            target_info = {**target_info, "route": target}
        target_key = _route_key(target)
        if target_key in visited or not same_origin(profile.base_url, target):
            module_coverage.append(_coverage_item(
                **target_info,
                status="skipped",
                reason="duplicate_or_cross_origin",
            ))
            continue
        if UNSAFE_TEXT.search(urlsplit(target).path):
            skipped_unsafe += 1
            module_coverage.append(_coverage_item(
                **target_info,
                status="skipped",
                reason="unsafe_route",
            ))
            continue
        if page.url != target:
            try:
                page.goto(
                    target,
                    wait_until="domcontentloaded",
                    timeout=browser_navigation_timeout_ms(profile),
                )
            except Exception:
                module_coverage.append(_coverage_item(
                    **target_info,
                    status="failed",
                    reason="navigation_failed",
                ))
                continue
        visited.add(target_key)
        module_coverage.append(_coverage_item(**target_info, status="visited"))
        current["page_title"] = page.title()
        for src in page.locator("script[src]").evaluate_all("items => items.map(x => x.src)"):
            script_urls.add(str(src))
        fill_safe_controls(page, credentials)

        for route_info in permission_routes(captures, page.url):
            route_key = _route_key(route_info["route"])
            if route_key not in visited and all(item["route"] != route_info["route"] for item in queued):
                queued.append(route_info)

        for href in page.locator("a[href]").evaluate_all("items => items.map(x => x.href).slice(0, 150)"):
            href = str(href)
            href_key = _route_key(href)
            if (
                same_origin(profile.base_url, href)
                and href_key not in visited
                and all(item["route"] != href for item in queued)
                and not UNSAFE_TEXT.search(href)
            ):
                queued.append({
                    "module": href_key.rsplit("/", 1)[-1] or "linked page",
                    "route": href,
                    "source": "link",
                })

        for _round in range(6):
            candidates = page.locator(_ACTION_SELECTOR)
            clicked_in_round = False
            for index in range(min(candidates.count(), 160)):
                item = candidates.nth(index)
                try:
                    label = " ".join(item.inner_text().split())[:120]
                    metadata = _candidate_metadata(item)
                    is_menu = bool(metadata.get("is_menu"))
                    if (
                        not label
                        or item.is_disabled()
                        or metadata.get("is_submenu_container")
                        or (metadata.get("in_navigation") and not is_menu)
                    ):
                        continue
                except Exception:
                    continue
                key = f"{page.url}|{label}|{index}"
                if key in action_keys:
                    continue
                action_keys.add(key)
                if UNSAFE_TEXT.search(label):
                    skipped_unsafe += 1
                    continue
                if not is_menu and not SAFE_TEXT.search(label):
                    continue
                current["label"] = label
                try:
                    item.click(timeout=3000)
                    page.wait_for_timeout(700)
                except Exception:
                    current["label"] = ""
                    continue
                action_count += 1
                menu_actions += int(is_menu)
                clicked_in_round = True
                current["page_title"] = page.title()
                for src in page.locator("script[src]").evaluate_all("items => items.map(x => x.src)"):
                    script_urls.add(str(src))
                fill_safe_controls(page, credentials)
                route_key = _route_key(page.url)
                module_coverage.append(_coverage_item(
                    module=label,
                    route=page.url,
                    source="dom",
                    status="visited",
                ))
                if (
                    same_origin(profile.base_url, page.url)
                    and route_key not in visited
                    and all(item["route"] != page.url for item in queued)
                    and not UNSAFE_TEXT.search(urlsplit(page.url).path)
                ):
                    queued.append({
                        "module": label,
                        "route": page.url,
                        "source": "dom",
                    })
                current["label"] = ""
                if action_count >= MAX_ACTIONS:
                    break
            if not clicked_in_round or action_count >= MAX_ACTIONS:
                break
    return NavigationReport(
        visited=visited,
        action_count=action_count,
        menu_actions=menu_actions,
        skipped_unsafe=skipped_unsafe,
        module_coverage=module_coverage[:200],
    )

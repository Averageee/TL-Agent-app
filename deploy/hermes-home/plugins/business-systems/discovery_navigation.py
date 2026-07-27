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


def _route_key(url: str) -> str:
    parsed = urlsplit(url)
    fragment = parsed.fragment if parsed.fragment else ""
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", fragment))


def _candidate_metadata(item: Any) -> Dict[str, Any]:
    loaded = item.evaluate(
        """node => {
          const role = String(node.getAttribute('role') || '').toLowerCase();
          const classes = String(node.className || '');
          const menuClass = /(?:^|\\s)(?:el-menu-item|el-sub-menu__title|ant-menu-item|ant-menu-submenu-title)(?:\\s|$)/.test(classes);
          return {
            in_navigation: !!node.closest('nav,header,aside,[role=navigation],[role=menu]'),
            is_menu: role === 'menuitem' || role === 'treeitem' || menuClass,
          };
        }"""
    )
    return loaded if isinstance(loaded, dict) else {}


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
    queued: list[str] = [page.url]
    action_keys: set[str] = set()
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
        target = queued.pop(0)
        target_key = _route_key(target)
        if target_key in visited or not same_origin(profile.base_url, target):
            continue
        if UNSAFE_TEXT.search(urlsplit(target).path):
            skipped_unsafe += 1
            continue
        if page.url != target:
            try:
                page.goto(
                    target,
                    wait_until="domcontentloaded",
                    timeout=browser_navigation_timeout_ms(profile),
                )
            except Exception:
                continue
        visited.add(target_key)
        current["page_title"] = page.title()
        for src in page.locator("script[src]").evaluate_all("items => items.map(x => x.src)"):
            script_urls.add(str(src))
        fill_safe_controls(page, credentials)

        for href in page.locator("a[href]").evaluate_all("items => items.map(x => x.href).slice(0, 150)"):
            href = str(href)
            href_key = _route_key(href)
            if (
                same_origin(profile.base_url, href)
                and href_key not in visited
                and href not in queued
                and not UNSAFE_TEXT.search(href)
            ):
                queued.append(href)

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
                    continue
                action_count += 1
                menu_actions += int(is_menu)
                clicked_in_round = True
                current["page_title"] = page.title()
                fill_safe_controls(page, credentials)
                route_key = _route_key(page.url)
                if (
                    same_origin(profile.base_url, page.url)
                    and route_key not in visited
                    and page.url not in queued
                    and not UNSAFE_TEXT.search(urlsplit(page.url).path)
                ):
                    queued.append(page.url)
                if action_count >= MAX_ACTIONS:
                    break
            if not clicked_in_round or action_count >= MAX_ACTIONS:
                break
    return NavigationReport(
        visited=visited,
        action_count=action_count,
        menu_actions=menu_actions,
        skipped_unsafe=skipped_unsafe,
    )

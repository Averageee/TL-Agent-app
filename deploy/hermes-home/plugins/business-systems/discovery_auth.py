"""Authentication and safe query-control filling for browser discovery."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Dict

from .discovery_common import TOKEN_NAMES, browser_app_ready_timeout_ms
from .models import SystemProfile


_LOGIN_BUTTON = re.compile(r"login|sign in|continue|登录|登入|进入|继续", re.IGNORECASE)
_LOGIN_FAILURE = re.compile(
    r"(?:账号|帐号|用户名|用户|密码).{0,16}(?:错误|不正确|无效|失败)|"
    r"登录失败|认证失败|invalid credentials|authentication failed|unauthorized|user not found",
    re.IGNORECASE,
)
_SUCCESS_WORDS = {"ok", "success", "successful", "succeeded"}


@dataclass
class LoginOutcome:
    info: Dict[str, Any] = field(default_factory=dict)
    confirmed: bool = True
    reason: str = "not_required"
    signals: Dict[str, int] = field(default_factory=dict)


def fill_safe_controls(page: Any, credentials: Dict[str, str]) -> None:
    today = date.today()
    for index in range(min(page.locator("input:visible").count(), 80)):
        item = page.locator("input:visible").nth(index)
        try:
            input_type = str(item.get_attribute("type") or "text").lower()
            name = " ".join(filter(None, (
                item.get_attribute("name"),
                item.get_attribute("id"),
                item.get_attribute("placeholder"),
                item.get_attribute("autocomplete"),
            ))).lower()
            if input_type in {"hidden", "file", "submit", "button", "checkbox", "radio"}:
                continue
            if input_type == "password":
                value = credentials.get("password") or credentials.get("api_key") or credentials.get("token")
            elif "user" in name or "employee" in name or "account" in name or "用户" in name or "账号" in name:
                value = credentials.get("username")
            elif "token" in name:
                value = credentials.get("token")
            elif "key" in name:
                value = credentials.get("api_key")
            elif input_type == "date" or "date" in name or "time" in name or "日期" in name:
                value = (today if re.search(r"end|to|结束", name) else today - timedelta(days=6)).isoformat()
            elif input_type == "number" or re.search(r"page|页码", name):
                value = "1"
            elif input_type in {"search"} or re.search(r"keyword|search|关键字", name):
                value = ""
            else:
                value = ""
            if value and not item.input_value():
                item.fill(str(value))
        except Exception:
            continue
    for index in range(min(page.locator("select:visible").count(), 40)):
        item = page.locator("select:visible").nth(index)
        try:
            values = item.locator("option").evaluate_all(
                "items => items.filter(x => !x.disabled && x.value).map(x => x.value).slice(0, 1)"
            )
            if values and not item.input_value():
                item.select_option(str(values[0]))
        except Exception:
            continue


def _walk_values(value: Any, depth: int = 0):
    if depth > 6:
        return
    if isinstance(value, dict):
        for key, item in list(value.items())[:100]:
            yield str(key), item
            yield from _walk_values(item, depth + 1)
    elif isinstance(value, list):
        for item in value[:20]:
            yield from _walk_values(item, depth + 1)


def _response_success(value: Any) -> bool:
    for key, item in _walk_values(value):
        normalized = key.lower().replace("_", "")
        if key in TOKEN_NAMES or normalized in {name.lower().replace("_", "") for name in TOKEN_NAMES}:
            if item is not None and item is not False and item != "":
                return True
        if normalized in {"success", "successful"} and item is True:
            return True
        if normalized in {"code", "status", "statuscode"}:
            if str(item).lower() in {"0", "200", *_SUCCESS_WORDS}:
                return True
    return False


def _response_failure(value: Any) -> bool:
    for key, item in _walk_values(value):
        normalized = key.lower().replace("_", "")
        if normalized in {"code", "status", "statuscode"} and str(item) in {"401", "403"}:
            return True
        if normalized in {"message", "msg", "error", "detail"} and _LOGIN_FAILURE.search(str(item or "")):
            return True
    return False


def _visible_failure(page: Any) -> bool:
    try:
        text = page.locator("body").inner_text(timeout=1000)
    except Exception:
        return False
    return bool(_LOGIN_FAILURE.search(text[:20000]))


def _login_signals(page: Any, before_url: str, recorder: Any) -> tuple[bool, str, Dict[str, int]]:
    password_visible = page.locator("input[type='password']:visible").count() > 0
    app_shell = page.locator(
        "aside:visible, nav:visible, [role='navigation']:visible, [role='menu']:visible, "
        ".el-menu:visible, .ant-menu:visible, [class*='sidebar']:visible"
    ).count() > 0
    url_changed = page.url != before_url
    response_success = any(
        200 <= int(item.get("status") or 0) < 300 and _response_success(item.get("response_body"))
        for item in recorder.login_requests
    )
    completed_success = any(
        200 <= int(item.get("status") or 0) < 400
        for item in recorder.login_requests
    )
    request_pending = any(
        int(item.get("status") or 0) == 0
        for item in recorder.login_requests
    )
    response_failure = any(
        int(item.get("status") or 0) in {401, 403}
        or _response_failure(item.get("response_body"))
        for item in recorder.login_requests
    )
    signals = {
        "login_requests": len(recorder.login_requests),
        "url_changed": int(url_changed),
        "login_form_gone": int(not password_visible),
        "app_shell": int(app_shell),
        "response_success": int(response_success),
        "response_failure": int(response_failure),
        "request_pending": int(request_pending),
    }
    if response_failure or _visible_failure(page):
        return False, "credentials_rejected", signals
    if response_success:
        return True, "login_response_confirmed", signals
    if completed_success and not password_visible and (url_changed or app_shell):
        return True, "application_shell_confirmed", signals
    if request_pending:
        return False, "login_request_pending", signals
    return False, "login_not_confirmed", signals


def login(
    page: Any,
    profile: SystemProfile,
    credentials: Dict[str, str],
    recorder: Any,
) -> LoginOutcome:
    if profile.credential.auth_type != "form":
        fill_safe_controls(page, credentials)
        return LoginOutcome()
    password = page.locator("input[type='password']:visible").first
    app_ready_timeout_ms = browser_app_ready_timeout_ms(profile)
    if password.count() == 0:
        try:
            password.wait_for(state="visible", timeout=app_ready_timeout_ms)
        except Exception:
            pass
    username = page.locator(
        "input[autocomplete='username']:visible, input[type='email']:visible, "
        "input[type='tel']:visible, input[type='text']:visible"
    ).first
    if password.count() == 0 or username.count() == 0:
        raise RuntimeError(
            "登录页加载完成，但 "
            f"{app_ready_timeout_ms // 1000} 秒内未显示用户名/密码表单"
        )
    info = password.evaluate(
        "el => ({password_field:el.name || 'password', username_field:(Array.from(document.querySelectorAll('input')).find(x => x !== el && ['text','email','tel'].includes(x.type || 'text')) || {}).name || 'username', form_action:el.form ? new URL(el.form.action || location.href, location.href).href : '', form_method:el.form ? String(el.form.method || 'GET').toUpperCase() : ''})"
    )
    if isinstance(info, dict) and hasattr(recorder, "set_login_fields"):
        recorder.set_login_fields(
            str(info.get("username_field") or ""),
            str(info.get("password_field") or ""),
        )
    before_url = page.url
    username.fill(credentials.get("username", ""))
    password.fill(credentials.get("password", ""))
    button = page.get_by_role("button", name=_LOGIN_BUTTON).first
    if button.count():
        button.click()
    else:
        password.press("Enter")

    deadline = time.monotonic() + min(10.0, max(5.0, float(profile.timeout_seconds)))
    reason = "login_not_confirmed"
    signals: Dict[str, int] = {}
    while time.monotonic() < deadline:
        page.wait_for_timeout(250)
        confirmed, reason, signals = _login_signals(page, before_url, recorder)
        if confirmed or reason == "credentials_rejected":
            return LoginOutcome(
                info=info if isinstance(info, dict) else {},
                confirmed=confirmed,
                reason=reason,
                signals=signals,
            )
    return LoginOutcome(
        info=info if isinstance(info, dict) else {},
        confirmed=False,
        reason=reason,
        signals=signals,
    )

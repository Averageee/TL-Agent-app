"""Public, provider-agnostic error contract for user-facing agent runs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional

from agent.error_classifier import FailoverReason, classify_api_error


@dataclass(frozen=True)
class _ErrorSpec:
    message: str
    retryable: bool
    action: str


_DEFAULT_SPEC = _ErrorSpec(
    message="运行失败，请稍后重试。如持续发生，请联系管理员",
    retryable=True,
    action="retry",
)

_ERROR_SPECS = {
    FailoverReason.billing: _ErrorSpec(
        "模型额度不足，请联系管理员充值或切换可用模型",
        False,
        "switch_model_or_contact_admin",
    ),
    FailoverReason.rate_limit: _ErrorSpec(
        "模型服务繁忙，请稍后重试",
        True,
        "retry_later",
    ),
    FailoverReason.overloaded: _ErrorSpec(
        "模型服务当前负载较高，请稍后重试",
        True,
        "retry_later",
    ),
    FailoverReason.server_error: _ErrorSpec(
        "模型服务暂时异常，请稍后重试",
        True,
        "retry_later",
    ),
    FailoverReason.timeout: _ErrorSpec(
        "模型服务响应超时，请稍后重试",
        True,
        "retry_later",
    ),
    FailoverReason.auth: _ErrorSpec(
        "模型服务配置异常，请联系管理员",
        False,
        "contact_admin",
    ),
    FailoverReason.auth_permanent: _ErrorSpec(
        "模型服务配置异常，请联系管理员",
        False,
        "contact_admin",
    ),
    FailoverReason.context_overflow: _ErrorSpec(
        "当前对话内容过长，请缩短上下文或新建任务后重试",
        False,
        "shorten_context",
    ),
    FailoverReason.payload_too_large: _ErrorSpec(
        "本次请求内容过大，请减少附件或缩短上下文后重试",
        False,
        "shorten_context",
    ),
    FailoverReason.long_context_tier: _ErrorSpec(
        "当前模型不支持这么长的上下文，请缩短内容或切换模型",
        False,
        "shorten_context",
    ),
    FailoverReason.model_not_found: _ErrorSpec(
        "所选模型不可用，请切换模型或联系管理员",
        False,
        "switch_model_or_contact_admin",
    ),
    FailoverReason.provider_policy_blocked: _ErrorSpec(
        "模型服务策略拒绝了本次请求，请切换模型或联系管理员",
        False,
        "switch_model_or_contact_admin",
    ),
    FailoverReason.content_policy_blocked: _ErrorSpec(
        "请求被模型安全策略拦截，请调整表述后重试",
        False,
        "rephrase",
    ),
    FailoverReason.format_error: _ErrorSpec(
        "请求格式不受当前模型支持，请调整内容后重试",
        False,
        "adjust_request",
    ),
    FailoverReason.image_too_large: _ErrorSpec(
        "图片过大，请压缩图片或减少附件后重试",
        False,
        "adjust_request",
    ),
    FailoverReason.multimodal_tool_content_unsupported: _ErrorSpec(
        "当前模型不支持本次多媒体内容，请调整内容或切换模型",
        False,
        "adjust_request",
    ),
}


def _normalize_reason(value: Any) -> FailoverReason:
    if isinstance(value, FailoverReason):
        return value
    try:
        return FailoverReason(str(value or "").strip())
    except ValueError:
        return FailoverReason.unknown


def build_run_error(
    reason: Any = None,
    *,
    error: Optional[BaseException] = None,
    run_id: str = "",
) -> dict[str, Any]:
    """Build the only error shape exposed by web and automation runs.

    Raw provider messages are deliberately excluded. They remain available in
    server logs, while clients receive a stable code, safe message and recovery
    hint that do not depend on provider wording.
    """
    normalized = _normalize_reason(reason)
    if normalized is FailoverReason.unknown and error is not None:
        normalized = classify_api_error(error).reason
    spec = _ERROR_SPECS.get(normalized, _DEFAULT_SPEC)
    contract = {
        "error_code": normalized.value,
        "error_message": spec.message,
        "retryable": spec.retryable,
        "action": spec.action,
    }
    if run_id:
        contract["support_id"] = str(run_id)
    return contract


def build_run_error_from_result(
    result: Mapping[str, Any],
    *,
    run_id: str = "",
) -> dict[str, Any]:
    """Project an Agent result into the public contract without leaking text."""
    reason = result.get("failure_reason")
    raw_error = str(result.get("error") or result.get("final_response") or "")
    error = RuntimeError(raw_error) if raw_error else None
    return build_run_error(reason, error=error, run_id=run_id)

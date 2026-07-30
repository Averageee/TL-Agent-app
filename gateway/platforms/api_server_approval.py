"""Run approval protocol and HTTP routes for the API server adapter."""

import logging
import time
from typing import Any, Dict, Optional

try:
    from aiohttp import web
except ImportError:  # pragma: no cover - guarded by the API adapter startup
    web = None  # type: ignore[assignment]


logger = logging.getLogger(__name__)


def _approval_error(message: str, *, code: str = None) -> Dict[str, Any]:
    return {
        "error": {
            "message": message,
            "type": "invalid_request_error",
            "param": None,
            "code": code,
        }
    }


class RunApprovalMixin:
    """Own the approval queue projection and run approval endpoints."""

    @staticmethod
    def _run_pending_approvals(status: Dict[str, Any]) -> list[Dict[str, Any]]:
        pending = status.get("pending_approvals")
        if isinstance(pending, list):
            return [dict(item) for item in pending if isinstance(item, dict)]
        legacy = status.get("pending_approval")
        return [dict(legacy)] if isinstance(legacy, dict) else []

    def _publish_run_approval(
        self,
        run_id: str,
        loop,
        queue,
        approval_data: Dict[str, Any],
    ) -> Dict[str, bool]:
        event = dict(approval_data or {})
        event.update({
            "event": "approval.request",
            "run_id": run_id,
            "timestamp": time.time(),
            "choices": (
                ["once", "session", "always", "deny"]
                if event.get("allow_permanent", True)
                else ["once", "session", "deny"]
            ),
        })
        with self._run_status_lock:
            current = self._run_statuses.get(run_id, {})
            pending = self._run_pending_approvals(current)
            approval_id = str(event.get("approval_id") or "")
            if not any(str(item.get("approval_id") or "") == approval_id for item in pending):
                pending.append(event)
            self._set_run_status(
                run_id,
                "waiting_for_approval",
                last_event="approval.request",
                pending_approval=pending[0],
                pending_approvals=pending,
            )
        try:
            loop.call_soon_threadsafe(queue.put_nowait, event)
        except Exception:
            pass
        # A browser can legitimately leave while the server-side run keeps
        # executing. Keep the request pending for the configured gateway
        # approval window instead of failing after the short delivery ACK.
        return {"delivered": True, "require_ack": False}

    def _complete_run_approval(self, run_id: str, approval_id: str) -> None:
        with self._run_status_lock:
            current = self._run_statuses.get(run_id, {})
            pending = [
                item
                for item in self._run_pending_approvals(current)
                if str(item.get("approval_id") or "") != approval_id
            ]
            self._set_run_status(
                run_id,
                "waiting_for_approval" if pending else "running",
                last_event="approval.responded",
                pending_approval=pending[0] if pending else None,
                pending_approvals=pending,
            )

    def _reconcile_run_approval_after_tool(
        self,
        run_id: str,
        tool_name: str,
    ) -> Optional[str]:
        """Clear only expired/resolved approvals belonging to this tool."""
        session_key = self._run_approval_sessions.get(run_id)
        if not session_key:
            return None
        try:
            from tools.approval import is_gateway_approval_pending
        except Exception:
            return None

        with self._run_status_lock:
            current = self._run_statuses.get(run_id, {})
            pending = self._run_pending_approvals(current)
            removed = []
            remaining = []
            for item in pending:
                approval_id = str(item.get("approval_id") or "")
                approval_tool = str(item.get("tool") or "")
                matches_tool = not approval_tool or approval_tool == str(tool_name or "")
                if matches_tool and approval_id and not is_gateway_approval_pending(session_key, approval_id):
                    removed.append(approval_id)
                else:
                    remaining.append(item)
            if not removed:
                return None
            self._set_run_status(
                run_id,
                "waiting_for_approval" if remaining else "running",
                pending_approval=remaining[0] if remaining else None,
                pending_approvals=remaining,
            )
        return removed[0]

    async def _handle_run_approval(self, request: "web.Request") -> "web.Response":
        """Resolve one exact pending approval for a run."""
        auth_err = self._check_auth(request)
        if auth_err:
            return auth_err

        run_id = request.match_info["run_id"]
        status = self._run_statuses.get(run_id)
        if status is None:
            return web.json_response(
                _approval_error(f"Run not found: {run_id}", code="run_not_found"),
                status=404,
            )
        _owner, owner_err = self._require_run_owner(request, status)
        if owner_err is not None:
            return owner_err

        try:
            body = await request.json()
        except Exception:
            return web.json_response(_approval_error("Invalid JSON"), status=400)

        approval_id = str(body.get("approval_id") or "").strip()
        if not approval_id:
            return web.json_response(
                _approval_error("approval_id is required", code="invalid_approval_id"),
                status=400,
            )
        raw_choice = str(body.get("choice", "")).strip().lower()
        aliases = {"approve": "once", "approved": "once", "allow": "once"}
        choice = aliases.get(raw_choice, raw_choice)
        allowed = {"once", "session", "always", "deny"}
        matching = next(
            (
                item
                for item in self._run_pending_approvals(status)
                if str(item.get("approval_id") or "") == approval_id
            ),
            None,
        )
        request_choices = set(matching.get("choices") or allowed) if matching else allowed
        if choice not in allowed or choice not in request_choices:
            return web.json_response(
                _approval_error(
                    "Invalid approval choice for this request",
                    code="invalid_approval_choice",
                ),
                status=400,
            )

        approval_session_key = self._run_approval_sessions.get(run_id)
        if not approval_session_key:
            return web.json_response(
                _approval_error(
                    f"Run has no active approval session: {run_id}",
                    code="approval_not_active",
                ),
                status=409,
            )
        try:
            from tools.approval import resolve_gateway_approval

            resolved = resolve_gateway_approval(
                approval_session_key,
                choice,
                approval_id=approval_id,
            )
        except Exception as exc:
            logger.exception("[api_server] approval resolution failed for run %s", run_id)
            return web.json_response(_approval_error(str(exc)), status=500)
        if resolved <= 0:
            return web.json_response(
                _approval_error(
                    f"Run has no matching pending approval: {run_id}",
                    code="approval_not_pending",
                ),
                status=409,
            )

        self._complete_run_approval(run_id, approval_id)
        event = {
            "event": "approval.responded",
            "run_id": run_id,
            "approval_id": approval_id,
            "timestamp": time.time(),
            "choice": choice,
            "resolved": resolved,
        }
        queue = self._run_streams.get(run_id)
        if queue is not None:
            try:
                queue.put_nowait(event)
            except Exception:
                pass
        return web.json_response({
            "object": "hermes.run.approval_response",
            "run_id": run_id,
            "approval_id": approval_id,
            "choice": choice,
            "resolved": resolved,
        })

    async def _handle_run_approval_ack(self, request: "web.Request") -> "web.Response":
        """Confirm client delivery of one exact approval request."""
        auth_err = self._check_auth(request)
        if auth_err:
            return auth_err

        run_id = request.match_info["run_id"]
        status = self._run_statuses.get(run_id)
        if status is None:
            return web.json_response(
                _approval_error(f"Run not found: {run_id}", code="run_not_found"),
                status=404,
            )
        _owner, owner_err = self._require_run_owner(request, status)
        if owner_err is not None:
            return owner_err
        try:
            body = await request.json()
        except Exception:
            return web.json_response(_approval_error("Invalid JSON"), status=400)
        approval_id = str(body.get("approval_id") or "").strip()
        if not approval_id:
            return web.json_response(
                _approval_error("approval_id is required", code="invalid_approval_id"),
                status=400,
            )

        approval_session_key = self._run_approval_sessions.get(run_id)
        if not approval_session_key:
            return web.json_response(
                _approval_error(
                    f"Run has no active approval session: {run_id}",
                    code="approval_not_active",
                ),
                status=409,
            )
        try:
            from tools.approval import acknowledge_gateway_approval

            acknowledged = acknowledge_gateway_approval(approval_session_key, approval_id)
        except Exception as exc:
            logger.exception("[api_server] approval ACK failed for run %s", run_id)
            return web.json_response(_approval_error(str(exc)), status=500)
        if not acknowledged:
            return web.json_response(
                _approval_error(
                    f"Run has no matching pending approval: {run_id}",
                    code="approval_not_pending",
                ),
                status=409,
            )
        return web.json_response({
            "object": "hermes.run.approval_ack",
            "run_id": run_id,
            "approval_id": approval_id,
            "acknowledged": True,
        })

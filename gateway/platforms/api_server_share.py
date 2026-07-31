"""Owner-scoped conversation share snapshots for the API server."""

import asyncio
import hashlib
import json
import logging
import mimetypes
import re
import secrets
import shutil
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import quote

try:
    from aiohttp import web
except ImportError:  # pragma: no cover - guarded by the API adapter startup
    web = None  # type: ignore[assignment]


logger = logging.getLogger(__name__)

_SHARE_TTL_SECONDS = 7 * 24 * 60 * 60
_SHARE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{40,64}$")
_SHARE_FILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_SHARE_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_SHARE_MAX_TURNS = 100
_SHARE_MAX_FILES = 50
_SHARE_MAX_FILE_BYTES = 250_000_000
_ARTIFACT_LINK_RE = re.compile(
    r"\[[^\]]+\]\(/api/(?:business-)?artifacts/[a-f0-9]{32}/download\)"
)


class ShareValidationError(ValueError):
    def __init__(self, message: str, *, code: str = "invalid_share", status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


def _share_error(message: str, *, code: str) -> Dict[str, Any]:
    return {
        "error": {
            "message": message,
            "type": "invalid_request_error",
            "param": None,
            "code": code,
        }
    }


def _iso_timestamp(value: float) -> str:
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


class ConversationShareMixin:
    """Create, renew, read, and revoke immutable public share snapshots."""

    @staticmethod
    def _conversation_share_root() -> Path:
        from hermes_cli.config import get_hermes_home

        return Path(get_hermes_home()) / "web_conversation_shares"

    @staticmethod
    def _share_session_key(session_id: str) -> str:
        return hashlib.sha256(session_id.encode("utf-8")).hexdigest()

    def _share_owner_index_path(self, owner: str, session_id: str) -> Path:
        return (
            self._conversation_share_root()
            / "owners"
            / hashlib.sha256(owner.encode("utf-8")).hexdigest()
            / f"{self._share_session_key(session_id)}.json"
        )

    def _share_token_dir(self, token: str) -> Path:
        return self._conversation_share_root() / "shares" / token

    @staticmethod
    def _share_mkdir(path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        try:
            path.chmod(0o700)
        except OSError:
            pass

    @staticmethod
    def _share_write_json(path: Path, payload: Dict[str, Any]) -> None:
        ConversationShareMixin._share_mkdir(path.parent)
        temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        temp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        try:
            temp.chmod(0o600)
        except OSError:
            pass
        temp.replace(path)

    @staticmethod
    def _share_read_json(path: Path) -> Optional[Dict[str, Any]]:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return payload if isinstance(payload, dict) else None

    @staticmethod
    def _safe_share_filename(value: Any, fallback: str) -> str:
        name = re.sub(r"[\x00-\x1f\x7f]", "", re.split(r"[/\\]", str(value or ""))[-1]).strip()
        return name[:255] or fallback

    def _owned_conversation_task(self, owner: str, session_id: str) -> Dict[str, Any]:
        if not _SHARE_SESSION_RE.fullmatch(session_id):
            raise ShareValidationError("会话标识非法", code="invalid_session")
        path = self._web_conv_path(owner)
        try:
            tasks = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ShareValidationError("会话不存在", code="conversation_not_found", status=404) from exc
        if not isinstance(tasks, list):
            raise ShareValidationError("会话不存在", code="conversation_not_found", status=404)
        for task in tasks:
            conversation = task.get("conversation") if isinstance(task, dict) else None
            if isinstance(conversation, dict) and str(conversation.get("sessionId") or "") == session_id:
                return task
        raise ShareValidationError("会话不存在", code="conversation_not_found", status=404)

    def _active_share_token(self, owner: str, session_id: str, now: float) -> Optional[str]:
        index_path = self._share_owner_index_path(owner, session_id)
        index = self._share_read_json(index_path)
        token = str((index or {}).get("token") or "")
        if not _SHARE_TOKEN_RE.fullmatch(token):
            return None
        token_dir = self._share_token_dir(token)
        manifest = self._share_read_json(token_dir / "manifest.json")
        if (
            not manifest
            or (token_dir / ".revoked").exists()
            or manifest.get("owner_id") != owner
            or manifest.get("session_id") != session_id
            or float(manifest.get("expires_at") or 0) <= now
        ):
            self._revoke_share(owner, session_id, token)
            return None
        return token

    def _revoke_share(self, owner: str, session_id: str, token: str) -> bool:
        token_dir = self._share_token_dir(token)
        existed = token_dir.exists()
        if existed:
            revoked_marker = token_dir / ".revoked"
            try:
                revoked_marker.touch(exist_ok=True)
                revoked_marker.chmod(0o600)
            except OSError:
                logger.warning("[api_server] failed to mark revoked conversation share", exc_info=True)
                return False
        tombstone = token_dir.with_name(f".revoked-{uuid.uuid4().hex}")
        try:
            if token_dir.exists():
                token_dir.replace(tombstone)
        except OSError:
            logger.warning("[api_server] failed to hide revoked conversation share", exc_info=True)

        index_path = self._share_owner_index_path(owner, session_id)
        index = self._share_read_json(index_path)
        if not index or str(index.get("token") or "") == token:
            try:
                index_path.unlink(missing_ok=True)
            except OSError:
                logger.warning("[api_server] failed to remove conversation share index", exc_info=True)

        target = tombstone if tombstone.exists() else token_dir
        try:
            if target.exists():
                shutil.rmtree(target)
        except OSError:
            logger.warning("[api_server] revoked conversation share cleanup deferred", exc_info=True)
        return existed

    def _copy_share_file(
        self,
        snapshot_dir: Path,
        copied: Dict[str, Dict[str, Any]],
        *,
        file_id: str,
        source: Path,
        filename: str,
        mime: str,
        kind: str,
        total_bytes: list[int],
    ) -> Optional[Dict[str, Any]]:
        if file_id in copied:
            return copied[file_id]
        if len(copied) >= _SHARE_MAX_FILES:
            raise ShareValidationError("分享文件不能超过 50 个", code="too_many_files", status=413)
        try:
            source = source.resolve(strict=True)
            size = source.stat().st_size
        except OSError:
            return None
        if not source.is_file() or size <= 0:
            return None
        if total_bytes[0] + size > _SHARE_MAX_FILE_BYTES:
            raise ShareValidationError("分享文件总大小不能超过 250 MB", code="share_too_large", status=413)

        safe_name = self._safe_share_filename(filename, "file")
        suffix = Path(safe_name).suffix.lower() or source.suffix.lower()
        if not re.fullmatch(r"\.[a-z0-9]{1,12}", suffix):
            suffix = ""
        stored_name = f"{file_id}{suffix}"
        target = snapshot_dir / stored_name
        shutil.copyfile(source, target)
        try:
            target.chmod(0o600)
        except OSError:
            pass
        total_bytes[0] += size
        public = {
            "id": file_id,
            "filename": safe_name,
            "mime": str(mime or mimetypes.guess_type(safe_name)[0] or "application/octet-stream")[:128],
            "bytes": size,
            "kind": kind,
            "stored_path": f"files/{snapshot_dir.name}/{stored_name}",
        }
        copied[file_id] = public
        return public

    @staticmethod
    def _normalize_share_selections(
        selected_indexes: Any,
        selected_selections: Any,
    ) -> list[Dict[str, Any]]:
        if selected_selections is None:
            if not isinstance(selected_indexes, list) or not selected_indexes:
                raise ShareValidationError("至少选择一个问题或回答", code="empty_selection")
            raw_selections = [
                {"index": value, "include_question": True, "include_answer": True}
                for value in selected_indexes
            ]
        else:
            if not isinstance(selected_selections, list) or not selected_selections:
                raise ShareValidationError("至少选择一个问题或回答", code="empty_selection")
            raw_selections = selected_selections

        normalized: Dict[int, Dict[str, Any]] = {}
        for raw in raw_selections:
            if not isinstance(raw, dict):
                raise ShareValidationError("分享选择项非法", code="invalid_selection")
            try:
                index = int(raw.get("index"))
            except (TypeError, ValueError) as exc:
                raise ShareValidationError("轮次索引非法", code="invalid_turn") from exc
            include_question = raw.get("include_question") is True
            include_answer = raw.get("include_answer") is True
            if not include_question and not include_answer:
                raise ShareValidationError("每轮至少选择问题或回答", code="empty_turn_selection")
            selection = normalized.setdefault(
                index,
                {"index": index, "include_question": False, "include_answer": False},
            )
            selection["include_question"] = selection["include_question"] or include_question
            selection["include_answer"] = selection["include_answer"] or include_answer

        if len(normalized) > _SHARE_MAX_TURNS:
            raise ShareValidationError("单次最多分享 100 轮对话", code="too_many_turns", status=413)
        return [normalized[index] for index in sorted(normalized)]

    def _build_share_snapshot(
        self,
        owner: str,
        session_id: str,
        selected_indexes: Any,
        selected_selections: Any,
        token: str,
        now: float,
    ) -> Dict[str, Any]:
        selections = self._normalize_share_selections(selected_indexes, selected_selections)
        indexes = [selection["index"] for selection in selections]

        task = self._owned_conversation_task(owner, session_id)
        conversation = task.get("conversation") or {}
        turns = conversation.get("turns")
        if not isinstance(turns, list):
            raise ShareValidationError("会话没有可分享内容", code="empty_conversation")
        if any(index < 0 or index >= len(turns) for index in indexes):
            raise ShareValidationError("轮次索引超出范围", code="invalid_turn")

        token_dir = self._share_token_dir(token)
        self._share_mkdir(token_dir)
        files_root = token_dir / "files"
        self._share_mkdir(files_root)
        snapshot_id = uuid.uuid4().hex
        snapshot_dir = files_root / snapshot_id
        self._share_mkdir(snapshot_dir)
        copied: Dict[str, Dict[str, Any]] = {}
        total_bytes = [0]
        public_turns = []

        try:
            from gateway.business_artifacts import get_artifact

            for selection in selections:
                index = selection["index"]
                include_question = selection["include_question"]
                include_answer = selection["include_answer"]
                turn = turns[index]
                if not isinstance(turn, dict):
                    raise ShareValidationError("所选轮次不可分享", code="invalid_turn")
                user_text = str(turn.get("user") or "").strip()
                answer = str(turn.get("answer") or "").strip()
                if turn.get("status") not in (None, "", "done", "completed"):
                    raise ShareValidationError("只能分享已完成的轮次", code="turn_not_ready")
                if include_question and not user_text:
                    raise ShareValidationError("所选问题没有内容", code="question_not_ready")
                if include_answer and not answer:
                    raise ShareValidationError("所选回答没有内容", code="answer_not_ready")

                turn_files = []
                for raw in ((turn.get("artifacts") or []) if include_answer else []):
                    artifact_id = str(raw.get("id") or "") if isinstance(raw, dict) else ""
                    if not re.fullmatch(r"[a-f0-9]{32}", artifact_id):
                        continue
                    artifact = get_artifact(owner, artifact_id)
                    if not artifact or str(artifact.get("session_id") or "") != session_id:
                        continue
                    public_file = self._copy_share_file(
                        snapshot_dir,
                        copied,
                        file_id=f"g-{artifact_id}",
                        source=Path(artifact["path"]),
                        filename=str(artifact.get("filename") or "file"),
                        mime=str(artifact.get("mime") or "application/octet-stream"),
                        kind="generated",
                        total_bytes=total_bytes,
                    )
                    if public_file:
                        turn_files.append(public_file)

                for raw_id in ((turn.get("attachmentIds") or []) if include_answer else []):
                    attachment_id = str(raw_id or "")
                    if not re.fullmatch(r"[a-f0-9]{16}", attachment_id):
                        continue
                    try:
                        attachment = self._resolve_run_attachments(owner, session_id, [attachment_id])[0]
                    except (IndexError, ValueError):
                        continue
                    public_file = self._copy_share_file(
                        snapshot_dir,
                        copied,
                        file_id=f"a-{attachment_id}",
                        source=Path(str(attachment["path"])),
                        filename=str(attachment.get("name") or "file"),
                        mime=str(attachment.get("mime_type") or "application/octet-stream"),
                        kind="attachment",
                        total_bytes=total_bytes,
                    )
                    if public_file:
                        turn_files.append(public_file)

                public_turns.append({
                    "index": index,
                    "include_question": include_question,
                    "include_answer": include_answer,
                    "user": user_text if include_question else "",
                    "answer": _ARTIFACT_LINK_RE.sub("", answer).strip() if include_answer else "",
                    "files": [self._public_share_file(item, token) for item in turn_files],
                })
        except Exception:
            shutil.rmtree(snapshot_dir, ignore_errors=True)
            raise

        user = self._find_web_user(owner) or {}
        display_name = str(user.get("name") or user.get("display_name") or "TL-Agent 用户").strip()[:120]
        expires_at = now + _SHARE_TTL_SECONDS
        manifest = {
            "schema_version": 2,
            "token": token,
            "owner_id": owner,
            "owner_name": display_name or "TL-Agent 用户",
            "session_id": session_id,
            "title": str(task.get("title") or "TL-Agent 对话").strip()[:200] or "TL-Agent 对话",
            "shared_at": now,
            "expires_at": expires_at,
            "snapshot_id": snapshot_id,
            "turns": public_turns,
            "files": list(copied.values()),
        }
        try:
            self._share_write_json(token_dir / "manifest.json", manifest)
            self._share_write_json(
                self._share_owner_index_path(owner, session_id),
                {"token": token, "owner_id": owner, "session_id": session_id, "expires_at": expires_at},
            )
        except Exception:
            shutil.rmtree(snapshot_dir, ignore_errors=True)
            raise

        for child in files_root.iterdir():
            if child.name != snapshot_id and child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
        return manifest

    @staticmethod
    def _public_share_file(item: Dict[str, Any], token: str) -> Dict[str, Any]:
        file_id = str(item.get("id") or "")
        return {
            "id": file_id,
            "filename": str(item.get("filename") or "file"),
            "mime": str(item.get("mime") or "application/octet-stream"),
            "bytes": max(0, int(item.get("bytes") or 0)),
            "kind": str(item.get("kind") or "generated"),
            "download_url": f"/api/conversation-shares/public/{token}/files/{file_id}",
        }

    def _public_share_turn(self, turn: Dict[str, Any], token: str) -> Dict[str, Any]:
        # Version 1 manifests always contain a complete question-and-answer turn.
        include_question = turn.get("include_question") is not False
        include_answer = turn.get("include_answer") is not False
        return {
            "index": int(turn.get("index") or 0),
            "include_question": include_question,
            "include_answer": include_answer,
            "user": str(turn.get("user") or "") if include_question else "",
            "answer": str(turn.get("answer") or "") if include_answer else "",
            "files": [
                self._public_share_file(file, token)
                for file in turn.get("files") or []
                if include_answer and isinstance(file, dict)
            ],
        }

    def _public_share(self, manifest: Dict[str, Any]) -> Dict[str, Any]:
        token = str(manifest.get("token") or "")
        return {
            "title": str(manifest.get("title") or "TL-Agent 对话"),
            "owner_name": str(manifest.get("owner_name") or "TL-Agent 用户"),
            "shared_at": _iso_timestamp(float(manifest.get("shared_at") or 0)),
            "expires_at": _iso_timestamp(float(manifest.get("expires_at") or 0)),
            "turns": [
                self._public_share_turn(turn, token)
                for turn in manifest.get("turns") or []
                if isinstance(turn, dict)
            ],
        }

    def _load_public_share(self, token: str, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
        if not _SHARE_TOKEN_RE.fullmatch(token):
            return None
        token_dir = self._share_token_dir(token)
        if (token_dir / ".revoked").exists():
            return None
        manifest = self._share_read_json(token_dir / "manifest.json")
        current = time.time() if now is None else now
        if not manifest or float(manifest.get("expires_at") or 0) <= current:
            if manifest:
                self._revoke_share(
                    str(manifest.get("owner_id") or ""),
                    str(manifest.get("session_id") or ""),
                    token,
                )
            return None
        return manifest

    def _cleanup_expired_conversation_shares(self) -> int:
        root = self._conversation_share_root()
        shares_root = root / "shares"
        if not shares_root.exists():
            return 0
        cleaned = 0
        now = time.time()
        with self._conversation_share_lock:
            for token_dir in list(shares_root.iterdir()):
                if not token_dir.is_dir():
                    continue
                if token_dir.name.startswith(".revoked-"):
                    shutil.rmtree(token_dir, ignore_errors=True)
                    cleaned += 1
                    continue
                if not _SHARE_TOKEN_RE.fullmatch(token_dir.name):
                    continue
                manifest = self._share_read_json(token_dir / "manifest.json")
                if not manifest or float(manifest.get("expires_at") or 0) <= now:
                    self._revoke_share(
                        str((manifest or {}).get("owner_id") or ""),
                        str((manifest or {}).get("session_id") or ""),
                        token_dir.name,
                    )
                    cleaned += 1
        return cleaned

    async def _sweep_expired_conversation_shares(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self._cleanup_expired_conversation_shares)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("[api_server] conversation share cleanup failed", exc_info=True)
            await asyncio.sleep(60 * 60)

    async def _handle_upsert_conversation_share(self, request: "web.Request") -> "web.Response":
        auth_err = self._check_auth(request)
        if auth_err:
            return auth_err
        owner, user_err = self._current_web_user_id_or_error(request)
        if user_err is not None:
            return user_err
        body, body_err = await self._read_json_body(request)
        if body_err is not None:
            return body_err
        session_id = str(body.get("session_id") or "").strip()
        selected_indexes = body.get("turn_indexes")
        selected_selections = body.get("turn_selections")

        def create() -> Dict[str, Any]:
            now = time.time()
            with self._conversation_share_lock:
                token = self._active_share_token(owner, session_id, now) or secrets.token_urlsafe(32)
                return self._build_share_snapshot(
                    owner,
                    session_id,
                    selected_indexes,
                    selected_selections,
                    token,
                    now,
                )

        try:
            manifest = await asyncio.to_thread(create)
        except ShareValidationError as exc:
            return web.json_response(_share_error(str(exc), code=exc.code), status=exc.status)
        except OSError:
            logger.exception("[api_server] conversation share snapshot failed")
            return web.json_response(_share_error("分享快照创建失败", code="share_failed"), status=500)
        token = str(manifest["token"])
        return web.json_response(
            {
                "object": "conversation_share",
                "active": True,
                "share_path": f"/share/{token}",
                "expires_at": _iso_timestamp(float(manifest["expires_at"])),
            },
            headers={"Cache-Control": "private, no-store"},
        )

    async def _handle_get_conversation_share(self, request: "web.Request") -> "web.Response":
        auth_err = self._check_auth(request)
        if auth_err:
            return auth_err
        owner, user_err = self._current_web_user_id_or_error(request)
        if user_err is not None:
            return user_err
        session_id = str(request.match_info.get("session_id") or "").strip()
        if not _SHARE_SESSION_RE.fullmatch(session_id):
            return web.json_response(_share_error("会话标识非法", code="invalid_session"), status=400)

        def status() -> Optional[Dict[str, Any]]:
            with self._conversation_share_lock:
                token = self._active_share_token(owner, session_id, time.time())
                if not token:
                    return None
                return self._share_read_json(self._share_token_dir(token) / "manifest.json")

        manifest = await asyncio.to_thread(status)
        if not manifest:
            return web.json_response({"object": "conversation_share", "active": False})
        token = str(manifest["token"])
        return web.json_response({
            "object": "conversation_share",
            "active": True,
            "share_path": f"/share/{token}",
            "expires_at": _iso_timestamp(float(manifest["expires_at"])),
            "turn_indexes": [int(turn.get("index") or 0) for turn in manifest.get("turns") or []],
            "turn_selections": [
                {
                    "index": int(turn.get("index") or 0),
                    "include_question": turn.get("include_question") is not False,
                    "include_answer": turn.get("include_answer") is not False,
                }
                for turn in manifest.get("turns") or []
                if isinstance(turn, dict)
            ],
        })

    async def _handle_revoke_conversation_share(self, request: "web.Request") -> "web.Response":
        auth_err = self._check_auth(request)
        if auth_err:
            return auth_err
        owner, user_err = self._current_web_user_id_or_error(request)
        if user_err is not None:
            return user_err
        session_id = str(request.match_info.get("session_id") or "").strip()
        if not _SHARE_SESSION_RE.fullmatch(session_id):
            return web.json_response(_share_error("会话标识非法", code="invalid_session"), status=400)

        def revoke() -> bool:
            with self._conversation_share_lock:
                index = self._share_read_json(self._share_owner_index_path(owner, session_id))
                token = str((index or {}).get("token") or "")
                if not _SHARE_TOKEN_RE.fullmatch(token):
                    return False
                return self._revoke_share(owner, session_id, token)

        revoked = await asyncio.to_thread(revoke)
        return web.json_response({"object": "conversation_share", "active": False, "revoked": revoked})

    @staticmethod
    def _expired_share_response() -> "web.Response":
        return web.json_response(
            _share_error("分享已撤销或已过期", code="share_gone"),
            status=410,
            headers={
                "Cache-Control": "public, no-store",
                "X-Robots-Tag": "noindex, nofollow, noarchive",
            },
        )

    async def _handle_public_conversation_share(self, request: "web.Request") -> "web.Response":
        token = str(request.match_info.get("token") or "")

        def load() -> Optional[Dict[str, Any]]:
            with self._conversation_share_lock:
                return self._load_public_share(token)

        manifest = await asyncio.to_thread(load)
        if not manifest:
            return self._expired_share_response()
        return web.json_response(
            {"object": "conversation_share.public", "data": self._public_share(manifest)},
            headers={
                "Cache-Control": "public, no-store",
                "X-Robots-Tag": "noindex, nofollow, noarchive",
            },
        )

    async def _handle_public_conversation_share_file(self, request: "web.Request") -> "web.Response":
        token = str(request.match_info.get("token") or "")
        file_id = str(request.match_info.get("file_id") or "")
        if not _SHARE_FILE_ID_RE.fullmatch(file_id):
            return self._expired_share_response()

        def resolve() -> Optional[tuple[Path, Dict[str, Any]]]:
            with self._conversation_share_lock:
                manifest = self._load_public_share(token)
                if not manifest:
                    return None
                file = next(
                    (item for item in manifest.get("files") or [] if str(item.get("id") or "") == file_id),
                    None,
                )
                if not isinstance(file, dict):
                    return None
                token_root = self._share_token_dir(token).resolve()
                path = (token_root / str(file.get("stored_path") or "")).resolve()
                try:
                    path.relative_to(token_root)
                except ValueError:
                    return None
                return (path, file) if path.is_file() else None

        resolved = await asyncio.to_thread(resolve)
        if not resolved:
            return self._expired_share_response()
        path, file = resolved
        filename = self._safe_share_filename(file.get("filename"), "file")
        return web.FileResponse(
            path=path,
            headers={
                "Content-Type": str(file.get("mime") or "application/octet-stream"),
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename, safe='')}",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "public, no-store",
                "X-Robots-Tag": "noindex, nofollow, noarchive",
            },
        )

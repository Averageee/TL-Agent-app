"""知识库检索插件 —— 注册 kb_search 工具。

隔离模型:
  * 公共库(public):后台管理系统上传,全员只读;
  * 个人库(personal):各用户私有,命名空间 = user_{user_id}。

关键安全约束:个人库查询用的 user_id **只从服务端会话上下文读取**
(HERMES_SESSION_USER_ID),绝不接受前端或模型在工具参数里传入的任何用户标识。
这与多用户文件隔离(tools/user_isolation.py)使用同一个身份来源。

检索后端:``_query_vector_store()`` 接 ``gateway/kb_store.py``(SQLite FTS5 +
trigram,阶段 3a)。公共库的授权范围(允许检索哪些 kb_name)由 ``/v1/runs`` 在 run
启动时注入会话上下文 ``HERMES_SESSION_KB_NAMES``,与 user_id 同样**不信任工具参数**。
本次 run 未启用任何知识库时返回空 + 清晰提示,不会让插件加载或调用崩溃。
语义向量(embedding)检索留作阶段 3b。
"""

from __future__ import annotations

import json
import logging

logger = logging.getLogger("plugins.kb-search")

KB_SEARCH_SCHEMA = {
    "type": "function",
    "function": {
        "name": "kb_search",
        "description": (
            "检索知识库。回答与业务、产品、行业规范、操作手册相关的问题前,"
            "先用本工具检索资料。返回最相关的若干片段。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "检索关键词或自然语言问题",
                },
                "scope": {
                    "type": "string",
                    "enum": ["public", "personal", "both"],
                    "description": "检索范围:公共库 / 个人库 / 两者。默认 both。",
                },
                "top_k": {
                    "type": "integer",
                    "description": "返回片段数量,默认 5",
                },
            },
            "required": ["query"],
        },
    },
}


def _current_user_id() -> str:
    """从服务端会话上下文取当前用户 id。绝不信任工具参数里的任何用户标识。"""
    try:
        from gateway.session_context import get_session_env

        return (get_session_env("HERMES_SESSION_USER_ID", "") or "").strip()
    except Exception:
        return ""


def _allowed_kb_names() -> list:
    """服务端授权的公共库白名单(由 /v1/runs 在 run 启动时注入会话上下文)。

    与 user_id 一样,**只从服务端会话上下文读取**,绝不接受工具参数传入——
    模型只能在被授权的库内检索,不能越权指定任意库。
    """
    try:
        from gateway.session_context import get_session_env

        raw = get_session_env("HERMES_SESSION_KB_NAMES", "") or ""
        return [str(s).strip() for s in json.loads(raw) if str(s).strip()] if raw else []
    except (ValueError, TypeError):
        return []
    except Exception:
        return []


def _current_user_query() -> str:
    """Return the server-bound question for this run as a safe query fallback."""
    try:
        from gateway.session_context import get_session_env

        return (get_session_env("HERMES_SESSION_USER_QUERY", "") or "").strip()
    except Exception:
        return ""


def _query_vector_store(query: str, scope: str, user_id: str, top_k: int) -> list:
    """检索知识库,返回片段列表(FTS5-first,见 gateway/kb_store.py)。

    命名空间:公共库固定 "public"(仅限授权白名单内的 kb_name);个人库 f"user_{user_id}"。
      * scope == "public"   → 只查 public(授权库)
        scope == "personal" → 只查 user_{user_id}
        scope == "both"     → 两者都查,合并按相关度取 top_k。
    **未授权即惰性**:public 无授权库且无个人库身份 → 返回 []。
    返回形如:[{"text": "...", "source": "...", "score": 0.87}, ...]
    """
    from gateway.kb_store import search

    allowed_kb = _allowed_kb_names()
    results: list = []
    if scope in ("public", "both") and allowed_kb:
        results.extend(search(query, ["public"], allowed_kb, top_k))
    if scope in ("personal", "both") and user_id:
        results.extend(search(query, [f"user_{user_id}"], None, top_k))
    if not results:
        return []
    # both 时合并两命名空间结果,按相关度降序取 top_k。
    results.sort(key=lambda r: r.get("score", 0.0), reverse=True)
    return results[:top_k]


def _authorized_document_inventory(scope: str, user_id: str) -> list:
    """Return safe metadata for public documents already authorized to this run."""
    from gateway.kb_store import list_documents

    items: list = []
    if scope in ("public", "both"):
        for kb_name in _allowed_kb_names():
            for document in list_documents("public", kb_name):
                items.append({
                    "knowledge_base": kb_name,
                    "filename": str(document.get("filename") or ""),
                    "chunk_count": int(document.get("chunk_count") or 0),
                })
    return items


def _kb_search(args, **kwargs):
    """kb_search 工具处理函数。返回 JSON 字符串(工具结果约定)。"""
    query = str(args.get("query") or "").strip()
    if not query:
        query = _current_user_query()
    scope = args.get("scope") or "both"
    try:
        top_k = int(args.get("top_k") or 5)
    except (TypeError, ValueError):
        top_k = 5

    if not query:
        return json.dumps({"error": "query 不能为空，且当前运行没有可用的用户问题"}, ensure_ascii=False)

    # 个人库需要用户身份:从服务端会话上下文取,不接受参数传入。
    user_id = _current_user_id()
    if scope in ("personal", "both") and not user_id:
        # 无法确定当前用户 → 个人库不可查;降级为只查公共库。
        scope = "public"

    try:
        results = _query_vector_store(query, scope, user_id, top_k)
        documents = _authorized_document_inventory(scope, user_id)
    except Exception as exc:  # 检索失败不应炸掉 Agent 循环
        logger.warning("kb_search query failed: %s", exc, exc_info=True)
        return json.dumps({"error": f"知识库检索失败: {exc}"}, ensure_ascii=False)

    if not results:
        # 区分"未授权任何库"(本次 run 没启用知识库)与"已授权但查无结果"。
        granted = bool(_allowed_kb_names()) or (scope in ("personal", "both") and bool(user_id))
        note = "未检索到相关片段,可换关键词重试。" if granted else "当前未启用任何知识库,无法检索。"
        return json.dumps({
            "scope": scope,
            "count": 0,
            "results": [],
            "document_count": len(documents),
            "documents": documents,
            "note": note,
        }, ensure_ascii=False)

    return json.dumps(
        {
            "scope": scope,
            "count": len(results),
            "results": results,
            "document_count": len(documents),
            "documents": documents,
            "note": "数量/清单类问题请以 documents 为完整授权文档清单，不要按 results 片段数推算。",
        },
        ensure_ascii=False,
    )


def register(ctx) -> None:
    """插件入口:注册 kb_search 工具。"""
    ctx.register_tool(
        name="kb_search",
        toolset="kb_search",
        schema=KB_SEARCH_SCHEMA,
        handler=_kb_search,
        description="检索公共/个人知识库",
        emoji="📚",
    )

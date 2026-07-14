"""知识库语义检索的 embedding / rerank 客户端 —— 阶段 3b。

接口可插拔(形状仿 Hermes 的 `model:` 配置):config 里 `kb.embedding` / `kb.rerank`
指定 `base_url / model / key_env`,换线上别家或日后本地自托管同款权重只改 `base_url`
(都走 OpenAI 兼容 / Cohere 风格的标准形状)。默认指向 SiliconFlow
(bge-m3 / bge-reranker-v2-m3)。

设计原则:
  * **仅 key 进 env**(`key_env` 指向的环境变量),其余行为配置进 config.yaml;
  * **代码自带默认值**——不依赖 config.yaml 里一定写了 kb 段,缺省即用 SiliconFlow;
  * **不崩**:无 key / 网络失败 → embedding/rerank 视为不可用,检索降级(见 kb_store.search);
  * embedding 是否启用以"key 是否就绪"为闸,没配 key 就自动退回纯 FTS5(3a 行为)。
"""

from __future__ import annotations

import logging
import os
import json
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("gateway.kb_embedding")

# 代码级默认值(config.yaml 的 kb 段可覆盖)。
_EMBED_DEFAULTS = {
    "enabled": True,
    "base_url": "https://api.siliconflow.cn/v1",
    "model": "BAAI/bge-m3",
    "dim": 1024,
    "key_env": "SILICONFLOW_API_KEY",
    "batch_size": 32,
}
_RERANK_DEFAULTS = {
    "enabled": True,
    "base_url": "https://api.siliconflow.cn/v1",
    "model": "BAAI/bge-reranker-v2-m3",
    "key_env": "SILICONFLOW_API_KEY",
}
_RETRIEVAL_DEFAULTS = {
    "fts_k": 50,       # FTS5 候选数
    "vector_k": 50,    # 向量候选数
    "rrf_k": 60,       # RRF 常数
    "rerank_in": 30,   # 送进 rerank 的候选数(融合后截断)
}


def kb_config_section(section: str, defaults: Dict) -> Dict:
    """读 config.yaml 的 `kb.<section>`,在代码默认值上覆盖。

    复用网关现有的裸 YAML 加载(mtime 即时生效);加载失败则纯用默认值。
    """
    cfg: Dict = {}
    try:
        from gateway.run import _load_gateway_config

        loaded = _load_gateway_config() or {}
        cfg = ((loaded.get("kb") or {}).get(section) or {})
    except Exception:  # 配置不可读不应影响功能,用默认值
        cfg = {}
    merged = dict(defaults)
    if isinstance(cfg, dict):
        merged.update({k: v for k, v in cfg.items() if v is not None})
    return merged


def _embed_cfg() -> Dict:
    return kb_config_section("embedding", _EMBED_DEFAULTS)


def _rerank_cfg() -> Dict:
    return kb_config_section("rerank", _RERANK_DEFAULTS)


def resolve_catalog_model(model: Dict[str, Any]) -> Dict[str, Any]:
    """把模型目录项解析成 KB 客户端配置；密钥仍只来自服务器运行时。"""
    kind = str(model.get("type") or "").strip().lower()
    if kind not in {"embedding", "rerank"}:
        raise ValueError("知识库模型类型必须是 embedding 或 rerank")
    if model.get("enabled", True) is False:
        raise ValueError("模型已停用")
    provider = str(model.get("provider") or "").strip()
    model_name = str(model.get("model") or "").strip()
    if not provider or not model_name:
        raise ValueError("模型必须配置 provider 和真实模型名")
    if provider == "kb-default":
        cfg = _embed_cfg() if kind == "embedding" else _rerank_cfg()
        key = os.getenv(str(cfg.get("key_env") or ""), "")
        if not key:
            raise RuntimeError("知识库默认模型未配置 API key")
        return {**cfg, "api_key": key, "model": model_name, "type": kind,
                "dim": int(model.get("dim") or cfg.get("dim") or 0)}

    from hermes_cli.runtime_provider import resolve_runtime_provider
    runtime = resolve_runtime_provider(requested=provider, target_model=model_name)
    key = str(runtime.get("api_key") or "")
    base_url = str(runtime.get("base_url") or "").strip()
    if not key or not base_url:
        raise RuntimeError("Provider 未提供 API key 或 Base URL")
    return {
        "enabled": True,
        "api_key": key,
        "base_url": base_url,
        "model": model_name,
        "type": kind,
        "dim": int(model.get("dim") or 0),
        "batch_size": 32,
    }


def _catalog_model(model_id: Optional[str], kind: str) -> Optional[Dict[str, Any]]:
    if not model_id:
        return None
    try:
        from hermes_cli.config import get_hermes_home
        path = get_hermes_home() / "web_models.json"
        loaded = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        items = loaded.get("data") if isinstance(loaded, dict) else loaded
        for item in items if isinstance(items, list) else []:
            if str(item.get("id") or "") == model_id and str(item.get("type") or "chat") == kind:
                return resolve_catalog_model(item)
    except (OSError, json.JSONDecodeError, TypeError, ValueError, RuntimeError):
        logger.warning("kb: 无法解析目录模型 %s", model_id, exc_info=True)
    if kind == "embedding" and model_id == "bge-m3":
        return _embed_cfg()
    if kind == "rerank" and model_id == "bge-reranker-v2-m3":
        return _rerank_cfg()
    return None


def _resolved_embed_cfg(model_id: Optional[str] = None) -> Dict[str, Any]:
    resolved = _catalog_model(model_id, "embedding")
    return resolved or (_embed_cfg() if not model_id else {"enabled": False, "model": model_id})


def _resolved_rerank_cfg(model_id: Optional[str] = None) -> Dict[str, Any]:
    resolved = _catalog_model(model_id, "rerank")
    return resolved or (_rerank_cfg() if not model_id else {"enabled": False, "model": model_id})


def retrieval_cfg() -> Dict:
    return kb_config_section("retrieval", _RETRIEVAL_DEFAULTS)


def _config_key(cfg: Dict[str, Any]) -> str:
    return str(cfg.get("api_key") or os.getenv(str(cfg.get("key_env") or ""), ""))


def embedding_enabled(model_id: Optional[str] = None) -> bool:
    cfg = _resolved_embed_cfg(model_id)
    return bool(cfg.get("enabled", True)) and bool(_config_key(cfg))


def rerank_enabled(model_id: Optional[str] = None) -> bool:
    cfg = _resolved_rerank_cfg(model_id)
    return bool(cfg.get("enabled", True)) and bool(_config_key(cfg))


def embedding_dim(model_id: Optional[str] = None) -> int:
    return int(_resolved_embed_cfg(model_id).get("dim") or 1024)


def embedding_signature(model_id: Optional[str] = None) -> str:
    """`model@dim`,用于判定换模型后是否需要 reindex。"""
    cfg = _resolved_embed_cfg(model_id)
    return f"{cfg.get('model')}@{cfg.get('dim')}"


def embed_texts(texts: List[str], model_id: Optional[str] = None) -> List[List[float]]:
    """批量把文本转成向量(OpenAI 兼容 /v1/embeddings)。失败抛异常,由调用方降级。"""
    texts = [t if isinstance(t, str) else str(t) for t in (texts or [])]
    if not texts:
        return []
    cfg = _resolved_embed_cfg(model_id)
    key = _config_key(cfg)
    if not key:
        raise RuntimeError("embedding 未配置 API key(env %s)" % cfg.get("key_env"))

    from openai import OpenAI

    client = OpenAI(base_url=str(cfg.get("base_url")), api_key=key)
    model = str(cfg.get("model"))
    batch = int(cfg.get("batch_size") or 32)
    out: List[List[float]] = []
    for i in range(0, len(texts), batch):
        resp = client.embeddings.create(model=model, input=texts[i:i + batch])
        # data 不保证按入参顺序返回,按 index 排序后取 embedding。
        for item in sorted(resp.data, key=lambda d: d.index):
            out.append(list(item.embedding))
    return out


def rerank(query: str, documents: List[str], top_n: int,
           model_id: Optional[str] = None) -> List[Tuple[int, float]]:
    """rerank 候选文档。返回 [(原始下标, 相关度分)],按相关度降序。失败抛异常,由调用方降级。

    SiliconFlow / Cohere 风格的 `/rerank`(非 OpenAI SDK 形状),用 httpx 直发。
    """
    if not documents:
        return []
    cfg = _resolved_rerank_cfg(model_id)
    key = _config_key(cfg)
    if not key:
        raise RuntimeError("rerank 未配置 API key(env %s)" % cfg.get("key_env"))

    import httpx

    url = str(cfg.get("base_url")).rstrip("/") + "/rerank"
    payload = {
        "model": str(cfg.get("model")),
        "query": query,
        "documents": documents,
        "top_n": int(top_n),
        "return_documents": False,
    }
    resp = httpx.post(
        url,
        json=payload,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        timeout=30.0,
    )
    resp.raise_for_status()
    results = (resp.json() or {}).get("results") or []
    out: List[Tuple[int, float]] = []
    for item in results:
        try:
            out.append((int(item["index"]), float(item.get("relevance_score", 0.0))))
        except (KeyError, TypeError, ValueError):
            continue
    return out

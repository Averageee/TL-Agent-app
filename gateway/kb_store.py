"""知识库存储与检索 —— 阶段 3a（FTS5）+ 3b（语义/混合）。

单一 SQLite（`{HERMES_HOME}/kb/index.sqlite`）+ 原文留底
（`{HERMES_HOME}/kb/files/<namespace>/<doc_id>__<file>`）。

检索分两路并行后融合：
  * **FTS5 + trigram**（关键词，3a，中文子串友好、零外部依赖）；
  * **向量**（语义，3b）—— 块/查询经 `kb_embedding` 转向量，存 `chunk_vectors`，
    numpy 暴力 cosine 召回。两路 → RRF 融合 → rerank 精排 → top_k。
  embedding 关/无 key 时自动退回纯 FTS5（= 3a 行为）；rerank 关时用融合序。

被两处共用：
  * `gateway/platforms/api_server.py` 的 `/api/kb/*` 端点（入库/列出/删除/统计/重建）；
  * `plugins/kb-search/__init__.py` 的 `_query_vector_store`（检索）。

隔离模型靠数据列实现，**不靠 OS 权限**：每行带 `namespace`
（`public` = 管理员公共库，全员可读；`user_<工号>` = 个人库，预留）+ `kb_name`。
查询一律带 `WHERE namespace IN (...)`，调用方从服务端会话上下文取身份、绝不信任工具参数。

向量后端：sqlite-vec（vec0，cosine 距离）优先；扩展不可用时退回 numpy 暴力（读 chunk_vectors BLOB，
因检索恒按 kb_name 收窄、工作集小，够快）。经 `_vector_*` 薄接口隔离，日后可换 Qdrant。
"""

from __future__ import annotations

import io
import json
import logging
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger("gateway.kb_store")

# 入库支持的文件类型（MVP）：纯文本直读 + pdf/docx/xlsx 经解析库抽文本。
SUPPORTED_EXTS = {".txt", ".md", ".markdown", ".csv", ".pdf", ".docx", ".xlsx"}

_CHUNK_TARGET = 500   # 目标块长（字符，对中文≈句段聚合到此长度）
_CHUNK_OVERLAP = 80   # 相邻块重叠，避免边界处语义被切断
_MAX_FTS_TERMS = 64   # MATCH 串里 OR 片段上限，限制查询规模


def _kb_settings(kb_name: str) -> Dict[str, object]:
    """读取 catalog 中当前知识库的切块、模型与检索设置。"""
    defaults: Dict[str, object] = {
        "chunkSize": _CHUNK_TARGET,
        "chunkOverlap": _CHUNK_OVERLAP,
        "embeddingModel": "bge-m3",
        "rerankModel": "bge-reranker-v2-m3",
        "topK": 5,
        "scoreThreshold": 0.0,
    }
    try:
        from hermes_cli.config import get_hermes_home
        path = get_hermes_home() / "web_catalog.json"
        loaded = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        items = loaded.get("knowledgeBases", []) if isinstance(loaded, dict) else []
        for item in items if isinstance(items, list) else []:
            if str(item.get("name") or "").strip().lower() == kb_name.strip().lower():
                return {**defaults, **{key: item[key] for key in defaults if key in item}}
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        logger.warning("kb: 读取知识库设置失败 kb=%s", kb_name, exc_info=True)
    return defaults


class UnsupportedDocument(Exception):
    """文件类型不支持，或对应解析库未安装。"""


# ---------------------------------------------------------------------------
# 路径与连接
# ---------------------------------------------------------------------------

def _kb_dir() -> Path:
    from hermes_cli.config import get_hermes_home

    return get_hermes_home() / "kb"


def _db_path() -> Path:
    return _kb_dir() / "index.sqlite"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _connect() -> sqlite3.Connection:
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # 每次操作开一条短连接：网关工具处理函数跑在 run_in_executor 线程里,
    # SQLite 连接默认不跨线程共享,逐次开关最稳。
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")   # 入库时仍可并发读
    conn.execute("PRAGMA foreign_keys=ON")
    _load_vec(conn)        # 尽力加载 sqlite-vec 扩展(决定向量后端是 vec0 还是 numpy);须在建表前
    _init_schema(conn)
    return conn


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS documents(
            id           INTEGER PRIMARY KEY,
            namespace    TEXT NOT NULL,
            kb_name      TEXT NOT NULL,
            filename     TEXT NOT NULL,
            mime         TEXT,
            bytes        INTEGER,
            uploaded_by  TEXT,
            uploaded_at  TEXT,
            chunk_count  INTEGER DEFAULT 0
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_ns_kb ON documents(namespace, kb_name)")
    # 块文本进 FTS5（trigram）。元数据列标 UNINDEXED:不进倒排、但可在 WHERE 过滤,
    # 省掉单独 chunks 表与 external-content 的同步触发器。
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
            text,
            doc_id    UNINDEXED,
            namespace UNINDEXED,
            kb_name   UNINDEXED,
            ord       UNINDEXED,
            source    UNINDEXED,
            tokenize  = 'trigram'
        )
        """
    )
    # 3b：块向量,主键 = chunks_fts.rowid（同一 chunk 身份,供 RRF 按 rowid 合并）。
    # dim 入列,换 embedding 模型后旧维度的向量被检索过滤掉、待 reindex。
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS chunk_vectors(
            rowid     INTEGER PRIMARY KEY,
            namespace TEXT NOT NULL,
            kb_name   TEXT NOT NULL,
            dim       INTEGER NOT NULL,
            vec       BLOB NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_chunk_vectors_ns_kb ON chunk_vectors(namespace, kb_name)")
    # sqlite-vec 可用时建 vec0 向量表(cosine + namespace/kb_name 元数据列,KNN 内过滤);
    # chunk_vectors(BLOB) 仍是规范副本 + numpy 兜底 + 迁移源。
    if _VEC_AVAILABLE:
        try:
            from gateway import kb_embedding
            dim = int(kb_embedding.embedding_dim())
        except Exception:
            dim = 1024
        conn.execute(
            f"CREATE VIRTUAL TABLE IF NOT EXISTS vec_chunks USING vec0("
            f"chunk_id INTEGER PRIMARY KEY, embedding float[{dim}] distance_metric=cosine, "
            f"namespace TEXT, kb_name TEXT)"
        )
    conn.commit()


# ---------------------------------------------------------------------------
# 向量后端：sqlite-vec(vec0,cosine) 优先;扩展不可用时退回 numpy 暴力(读 chunk_vectors BLOB)。
# 经 _vector_* 薄接口隔离,日后可换 Qdrant。
# ---------------------------------------------------------------------------

_VEC_AVAILABLE = None  # None=未探测; True=sqlite-vec 可用走 vec0; False=退回 numpy


def _numpy():
    try:
        import numpy as np

        return np
    except ImportError:
        return None


def _serialize_f32(vec) -> bytes:
    """向量 → float32 小端字节(vec0 与 chunk_vectors BLOB 同一格式)。"""
    np = _numpy()
    if np is not None:
        return np.asarray(vec, dtype=np.float32).tobytes()
    import struct
    return struct.pack("%df" % len(vec), *[float(x) for x in vec])


def _load_vec(conn: sqlite3.Connection) -> bool:
    """尽力为该连接加载 sqlite-vec 扩展(每条连接都需加载)。结果缓存到 _VEC_AVAILABLE。"""
    global _VEC_AVAILABLE
    if _VEC_AVAILABLE is False:
        return False
    try:
        import sqlite_vec

        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
        if _VEC_AVAILABLE is None:
            logger.info("kb: sqlite-vec 已加载,向量检索走 vec0")
        _VEC_AVAILABLE = True
        return True
    except Exception as exc:  # 扩展缺失/不支持 → 退回 numpy
        if _VEC_AVAILABLE is None:
            logger.warning("kb: sqlite-vec 不可用,向量检索退回 numpy: %s", exc)
        _VEC_AVAILABLE = False
        return False


def vector_available() -> bool:
    """向量检索是否可用(sqlite-vec 或 numpy 任一即可)。"""
    return bool(_VEC_AVAILABLE) or _numpy() is not None


def _vector_upsert(conn: sqlite3.Connection, rows: List[Tuple[int, str, str, int, bytes]]) -> None:
    """rows = [(chunk_rowid, namespace, kb_name, dim, vec_blob)]。

    始终写 chunk_vectors(规范副本/numpy 兜底/迁移源);sqlite-vec 可用时同步写 vec_chunks(vec0)。
    """
    conn.executemany(
        "INSERT OR REPLACE INTO chunk_vectors(rowid, namespace, kb_name, dim, vec) VALUES(?,?,?,?,?)",
        rows,
    )
    if _VEC_AVAILABLE:
        for rid, ns, kb, dim, blob in rows:
            if dim != _default_vec_dim():
                continue
            conn.execute("DELETE FROM vec_chunks WHERE chunk_id=?", (rid,))
            conn.execute(
                "INSERT INTO vec_chunks(chunk_id, embedding, namespace, kb_name) VALUES(?,?,?,?)",
                (rid, blob, ns, kb),
            )


def _vector_delete(conn: sqlite3.Connection, rowids: List[int]) -> None:
    conn.executemany("DELETE FROM chunk_vectors WHERE rowid=?", [(r,) for r in rowids])
    if _VEC_AVAILABLE:
        conn.executemany("DELETE FROM vec_chunks WHERE chunk_id=?", [(r,) for r in rowids])


def _vector_search(conn: sqlite3.Connection, query_vec: List[float], namespaces: List[str],
                   kb_names: List[str], k: int, dim: int) -> List[Tuple[int, float]]:
    """向量召回。sqlite-vec 可用走 vec0(cosine + namespace/kb_name 元数据 KNN 内过滤),否则 numpy 暴力。

    恒按 namespace+kb_name 收窄。返回 [(chunk_rowid, 相似度)],相似度越大越相关。
    """
    if not namespaces or k <= 0:
        return []
    if _VEC_AVAILABLE and dim == _default_vec_dim():
        qblob = _serialize_f32(query_vec)
        # vec0 元数据过滤用 = (按版本最稳);按 (namespace, kb_name) 逐对 KNN 后合并取 top-k。
        pairs = [(ns, kb) for ns in namespaces for kb in (kb_names or [None])]
        best: Dict[int, float] = {}
        for ns, kb in pairs:
            if kb is None:
                sql = "SELECT chunk_id, distance FROM vec_chunks WHERE embedding MATCH ? AND k=? AND namespace=?"
                params: List[object] = [qblob, k, ns]
            else:
                sql = ("SELECT chunk_id, distance FROM vec_chunks "
                       "WHERE embedding MATCH ? AND k=? AND namespace=? AND kb_name=?")
                params = [qblob, k, ns, kb]
            for cid, dist in conn.execute(sql, params).fetchall():
                sim = 1.0 - float(dist)  # cosine 距离 → 相似度
                if cid not in best or sim > best[cid]:
                    best[cid] = sim
        return sorted(best.items(), key=lambda kv: -kv[1])[:k]

    # ── numpy 兜底(读 chunk_vectors BLOB)──
    np = _numpy()
    if np is None:
        return []
    filters = [f"namespace IN ({','.join('?' * len(namespaces))})", "dim = ?"]
    params2: List[object] = [*namespaces, dim]
    if kb_names:
        filters.append(f"kb_name IN ({','.join('?' * len(kb_names))})")
        params2.extend(kb_names)
    rows = conn.execute(
        f"SELECT rowid, vec FROM chunk_vectors WHERE {' AND '.join(filters)}", params2
    ).fetchall()
    if not rows:
        return []
    ids = [r[0] for r in rows]
    mat = np.frombuffer(b"".join(r[1] for r in rows), dtype=np.float32).reshape(len(rows), dim)
    q = np.asarray(query_vec, dtype=np.float32)
    qn = q / (float(np.linalg.norm(q)) + 1e-8)
    matn = mat / (np.linalg.norm(mat, axis=1, keepdims=True) + 1e-8)
    sims = matn @ qn
    kk = min(k, len(ids))
    top = np.argpartition(-sims, kk - 1)[:kk]
    top = top[np.argsort(-sims[top])]
    return [(ids[int(i)], float(sims[int(i)])) for i in top]


def _default_vec_dim() -> int:
    try:
        from gateway import kb_embedding
        return int(kb_embedding.embedding_dim())
    except Exception:
        return 1024


def migrate_vectors_to_vec0() -> Dict[str, object]:
    """把已存在 chunk_vectors(BLOB)的向量回填进 vec0(一次性,切到 sqlite-vec 后补历史数据)。"""
    conn = _connect()
    try:
        if not _VEC_AVAILABLE:
            return {"migrated": 0, "skipped": "sqlite-vec 不可用"}
        rows = conn.execute("SELECT rowid, namespace, kb_name, vec FROM chunk_vectors").fetchall()
        for rid, ns, kb, blob in rows:
            conn.execute("DELETE FROM vec_chunks WHERE chunk_id=?", (rid,))
            conn.execute(
                "INSERT INTO vec_chunks(chunk_id, embedding, namespace, kb_name) VALUES(?,?,?,?)",
                (rid, blob, ns, kb),
            )
        conn.commit()
        return {"migrated": len(rows)}
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 文本抽取
# ---------------------------------------------------------------------------

def _decode_text(raw: bytes) -> str:
    """解码纯文本字节。中文 Windows 文件常见 gb18030,故按序兜底。"""
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def _extract_pdf(raw: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise UnsupportedDocument("PDF 解析需要 pypdf,服务端未安装") from exc
    reader = PdfReader(io.BytesIO(raw))
    return "\n\n".join((page.extract_text() or "") for page in reader.pages)


def _extract_docx(raw: bytes) -> str:
    try:
        import docx
    except ImportError as exc:
        raise UnsupportedDocument("Word 解析需要 python-docx,服务端未安装") from exc
    doc = docx.Document(io.BytesIO(raw))
    parts = [p.text for p in doc.paragraphs if p.text]
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text for c in row.cells if c.text]
            if cells:
                parts.append("\t".join(cells))
    return "\n".join(parts)


def _extract_xlsx(raw: bytes) -> str:
    try:
        import openpyxl
    except ImportError as exc:
        raise UnsupportedDocument("Excel 解析需要 openpyxl,服务端未安装") from exc
    wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    parts: List[str] = []
    for ws in wb.worksheets:
        parts.append(f"# {ws.title}")
        for row in ws.iter_rows(values_only=True):
            cells = [str(c) for c in row if c is not None]
            if cells:
                parts.append("\t".join(cells))
    wb.close()
    return "\n".join(parts)


def extract_text(filename: str, mime: Optional[str], raw: bytes) -> str:
    """按扩展名抽取文本（multipart 的 mime 不可靠,以扩展名为准）。"""
    ext = Path(filename or "").suffix.lower()
    if ext in (".txt", ".md", ".markdown", ".csv"):
        return _decode_text(raw)
    if ext == ".pdf":
        return _extract_pdf(raw)
    if ext == ".docx":
        return _extract_docx(raw)
    if ext == ".xlsx":
        return _extract_xlsx(raw)
    raise UnsupportedDocument(f"不支持的文件类型: {ext or mime or '未知'}")


# ---------------------------------------------------------------------------
# 切块
# ---------------------------------------------------------------------------

def chunk_text(text: str, target: int = _CHUNK_TARGET, overlap: int = _CHUNK_OVERLAP) -> List[str]:
    """把长文本切成带重叠的块：先按句末/换行聚合到 ~target,无标点的大段再硬切。"""
    text = re.sub(r"\r\n?", "\n", text or "")
    text = re.sub(r"[ \t\f\v]+", " ", text).strip()
    if not text:
        return []
    # 句子/行边界切分(保留分隔符);过滤空片段。
    pieces = [p.strip() for p in re.findall(r".*?(?:[。！？；\n]|$)", text, flags=re.S) if p.strip()]
    chunks: List[str] = []
    cur = ""
    for piece in pieces:
        if cur and len(cur) + len(piece) > target:
            chunks.append(cur)
            cur = (cur[-overlap:] if overlap else "") + piece
        else:
            cur = (cur + " " + piece).strip() if cur else piece
    if cur:
        chunks.append(cur)
    # 兜底:个别块仍超长(整段无标点),按定长滑窗硬切。
    out: List[str] = []
    for chunk in chunks:
        if len(chunk) <= target * 2:
            out.append(chunk)
        else:
            step = max(1, target - overlap)
            out.extend(chunk[i:i + target] for i in range(0, len(chunk), step))
    return out


# ---------------------------------------------------------------------------
# 入库 / 删除
# ---------------------------------------------------------------------------

def _safe_filename(filename: str) -> str:
    """文件名消毒:仅留基名、剥危险字符,挡路径遍历。"""
    base = Path(filename or "").name
    base = re.sub(r"[^0-9A-Za-z._一-鿿-]", "_", base).strip("._") or "file"
    return base[:120]


def _embed_and_store(conn: sqlite3.Connection, namespace: str, kb_name: str,
                     rowids: List[int], texts: List[str], model_id: Optional[str] = None) -> int:
    """对块批量 embedding 并写入 chunk_vectors。失败/未启用则跳过(降级为仅 FTS5)。返回向量数。"""
    from gateway import kb_embedding

    if not kb_embedding.embedding_enabled(model_id) or not vector_available():
        return 0
    try:
        vecs = kb_embedding.embed_texts(texts, model_id)
    except Exception as exc:  # 网络/鉴权失败不应阻断入库
        logger.warning("kb ingest: embedding 失败,仅建 FTS5: %s", exc, exc_info=True)
        return 0
    if not vecs:
        return 0
    rows = [
        (rid, namespace, kb_name, len(vec), _serialize_f32(vec))
        for rid, vec in zip(rowids, vecs)
    ]
    _vector_upsert(conn, rows)
    conn.commit()
    return len(rows)


def _insert_chunks(conn: sqlite3.Connection, doc_id: int, namespace: str, kb_name: str,
                   filename: str, chunks: List[str]) -> List[int]:
    """逐条插入块到 FTS5,返回各块 rowid(供向量表用同一身份)。"""
    rowids: List[int] = []
    for i, ch in enumerate(chunks):
        cur = conn.execute(
            "INSERT INTO chunks_fts(text, doc_id, namespace, kb_name, ord, source) VALUES(?,?,?,?,?,?)",
            (ch, doc_id, namespace, kb_name, i, f"{filename}#{i + 1}"),
        )
        rowids.append(int(cur.lastrowid))
    return rowids


def ingest(namespace: str, kb_name: str, filename: str, mime: Optional[str],
           raw: bytes, uploaded_by: str,
           settings_override: Optional[Dict[str, object]] = None) -> Dict[str, int]:
    """抽取→切块→写 documents + chunks_fts(+ 向量),并留底原文。返回 {doc_id, chunks, vectors}。"""
    text = extract_text(filename, mime, raw)
    settings = {**_kb_settings(kb_name), **(settings_override or {})}
    target = max(100, min(4000, int(settings.get("chunkSize") or _CHUNK_TARGET)))
    overlap = max(0, min(target // 2, int(settings.get("chunkOverlap") or 0)))
    chunks = chunk_text(text, target=target, overlap=overlap)
    if not chunks:
        raise UnsupportedDocument("文档解析后无可索引文本(可能是扫描件/空文件)")

    conn = _connect()
    try:
        cur = conn.execute(
            "INSERT INTO documents(namespace, kb_name, filename, mime, bytes, uploaded_by, uploaded_at, chunk_count) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (namespace, kb_name, filename, mime or "", len(raw), uploaded_by, _now_iso(), len(chunks)),
        )
        doc_id = int(cur.lastrowid)
        rowids = _insert_chunks(conn, doc_id, namespace, kb_name, filename, chunks)
        conn.commit()
        vectors = _embed_and_store(
            conn, namespace, kb_name, rowids, chunks, str(settings.get("embeddingModel") or "")
        )
    finally:
        conn.close()

    # 留底原文(二进制写,不涉编码)。失败不影响索引,仅告警。
    try:
        dest_dir = _kb_dir() / "files" / namespace
        dest_dir.mkdir(parents=True, exist_ok=True)
        (dest_dir / f"{doc_id}__{_safe_filename(filename)}").write_bytes(raw)
    except OSError as exc:
        logger.warning("kb ingest: 原文留底失败 doc_id=%s: %s", doc_id, exc)

    return {"doc_id": doc_id, "chunks": len(chunks), "vectors": vectors}


def _delete_doc_rows(conn: sqlite3.Connection, namespace: str, doc_ids: List[int]) -> int:
    """按 doc_id 删 FTS 块 + 对应向量(经 rowid,避开 FTS5 按列 DELETE 的兼容顾虑)。"""
    removed = 0
    for doc_id in doc_ids:
        rows = conn.execute(
            "SELECT rowid FROM chunks_fts WHERE doc_id=? AND namespace=?", (doc_id, namespace)
        ).fetchall()
        rowids = [r[0] for r in rows]
        conn.executemany("DELETE FROM chunks_fts WHERE rowid=?", [(r,) for r in rowids])
        _vector_delete(conn, rowids)
        removed += len(rowids)
    return removed


def _purge_files(namespace: str, doc_ids: List[int]) -> None:
    files_dir = _kb_dir() / "files" / namespace
    if not files_dir.is_dir():
        return
    for doc_id in doc_ids:
        for path in files_dir.glob(f"{doc_id}__*"):
            try:
                path.unlink()
            except OSError as exc:
                logger.warning("kb delete: 删除原文失败 %s: %s", path, exc)


def delete_document(namespace: str, doc_id: int) -> Dict[str, int]:
    conn = _connect()
    try:
        removed = _delete_doc_rows(conn, namespace, [doc_id])
        conn.execute("DELETE FROM documents WHERE id=? AND namespace=?", (doc_id, namespace))
        conn.commit()
    finally:
        conn.close()
    _purge_files(namespace, [doc_id])
    return {"deleted_chunks": removed}


def purge_kb(namespace: str, kb_name: str) -> Dict[str, int]:
    """清空某库的全部文档(供删库前用)。"""
    conn = _connect()
    try:
        doc_ids = [int(r[0]) for r in conn.execute(
            "SELECT id FROM documents WHERE namespace=? AND kb_name=?", (namespace, kb_name)
        ).fetchall()]
        removed = _delete_doc_rows(conn, namespace, doc_ids)
        conn.execute("DELETE FROM documents WHERE namespace=? AND kb_name=?", (namespace, kb_name))
        conn.commit()
    finally:
        conn.close()
    _purge_files(namespace, doc_ids)
    return {"deleted_docs": len(doc_ids), "deleted_chunks": removed}


def reindex(namespace: str, kb_name: str) -> Dict[str, int]:
    """对某库重新向量化:回填 3a 期间无向量的块、或换 embedding 模型后重嵌。

    重读每块原文(从 chunks_fts.text),批量 embedding,覆盖写入 chunk_vectors。
    """
    from gateway import kb_embedding

    settings = _kb_settings(kb_name)
    model_id = str(settings.get("embeddingModel") or "")
    if not kb_embedding.embedding_enabled(model_id) or not vector_available():
        return {"reindexed": 0, "skipped": "embedding 未启用或向量后端不可用"}
    conn = _connect()
    total = 0
    try:
        rows = conn.execute(
            "SELECT rowid, text FROM chunks_fts WHERE namespace=? AND kb_name=? ORDER BY rowid",
            (namespace, kb_name),
        ).fetchall()
        batch = 256
        for i in range(0, len(rows), batch):
            part = rows[i:i + batch]
            total += _store_vectors_for(
                conn, namespace, kb_name, [r[0] for r in part], [r[1] for r in part],
                kb_embedding, model_id,
            )
    finally:
        conn.close()
    return {"reindexed": total}


def _store_vectors_for(conn, namespace, kb_name, rowids, texts, kb_embedding,
                       model_id: Optional[str] = None) -> int:
    try:
        vecs = kb_embedding.embed_texts(texts, model_id)
    except Exception as exc:
        logger.warning("kb reindex: embedding 失败: %s", exc, exc_info=True)
        return 0
    if not vecs:
        return 0
    _vector_upsert(conn, [
        (rid, namespace, kb_name, len(vec), _serialize_f32(vec))
        for rid, vec in zip(rowids, vecs)
    ])
    conn.commit()
    return len(vecs)


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------

def list_documents(namespace: str, kb_name: str) -> List[Dict[str, object]]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, filename, mime, bytes, uploaded_by, uploaded_at, chunk_count "
            "FROM documents WHERE namespace=? AND kb_name=? ORDER BY id DESC",
            (namespace, kb_name),
        ).fetchall()
    finally:
        conn.close()
    return [
        {"id": r[0], "filename": r[1], "mime": r[2], "bytes": r[3],
         "uploaded_by": r[4], "uploaded_at": r[5], "chunk_count": r[6]}
        for r in rows
    ]


def get_document_file(namespace: str, kb_name: str, doc_id: int) -> Optional[Dict[str, object]]:
    """Return a document's original file metadata after enforcing KB isolation."""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT filename, mime, bytes FROM documents "
            "WHERE id=? AND namespace=? AND kb_name=?",
            (doc_id, namespace, kb_name),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None

    files_dir = (_kb_dir() / "files" / namespace).resolve()
    path = (files_dir / f"{doc_id}__{_safe_filename(str(row[0]))}").resolve()
    try:
        path.relative_to(files_dir)
    except ValueError:
        return None
    if not path.is_file():
        return None
    return {
        "path": path,
        "filename": str(row[0]),
        "mime": str(row[1] or "application/octet-stream"),
        "bytes": int(row[2] or path.stat().st_size),
    }


def stats(namespace: str = "public") -> Dict[str, int]:
    """各库文档数(前端展示真实 documentCount 用)。"""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT kb_name, COUNT(*) FROM documents WHERE namespace=? GROUP BY kb_name",
            (namespace,),
        ).fetchall()
    finally:
        conn.close()
    return {r[0]: r[1] for r in rows}


def _build_fts_match(query: str) -> str:
    """构造 trigram 友好的 FTS5 MATCH 串。

    trigram tokenizer 要求检索词 ≥3 字符,故:中文片段切成 3 字滑窗、英文数字取 ≥3 字词,
    OR 连接、bm25 排序(共享片段越多越靠前)。<3 字的片段无法 MATCH,交给 LIKE 兜底。
    """
    segments = re.findall(r"[0-9A-Za-z]+|[一-鿿]+", query or "")
    grams: List[str] = []
    for seg in segments:
        if seg[0].isascii():
            if len(seg) >= 3:
                grams.append(seg.lower())
        elif len(seg) >= 3:
            grams.extend(seg[i:i + 3] for i in range(len(seg) - 2))
    seen: List[str] = []
    for gram in grams:
        if gram not in seen:
            seen.append(gram)
        if len(seen) >= _MAX_FTS_TERMS:
            break
    return " OR ".join('"' + g.replace('"', '""') + '"' for g in seen)


def _fts_candidates(conn: sqlite3.Connection, query: str, namespaces: List[str],
                    kb_names: List[str], k: int) -> List[Tuple[int, str, str, float]]:
    """FTS5 召回 top-k。返回 [(rowid, text, source, score)],score 越大越相关。"""
    filters = [f"namespace IN ({','.join('?' * len(namespaces))})"]
    params: List[object] = list(namespaces)
    if kb_names:
        filters.append(f"kb_name IN ({','.join('?' * len(kb_names))})")
        params.extend(kb_names)
    where = " AND ".join(filters)
    match = _build_fts_match(query)
    if match:
        sql = (
            f"SELECT rowid, text, source, bm25(chunks_fts) AS score FROM chunks_fts "
            f"WHERE chunks_fts MATCH ? AND {where} ORDER BY score LIMIT ?"
        )
        rows = conn.execute(sql, [match, *params, k]).fetchall()
        return [(r[0], r[1], r[2], round(-float(r[3]), 4)) for r in rows]
    # 兜底:短词/2 字中文,LIKE 子串扫描(无相关度)。
    like = "%" + (query or "").strip() + "%"
    sql = f"SELECT rowid, text, source FROM chunks_fts WHERE text LIKE ? AND {where} LIMIT ?"
    rows = conn.execute(sql, [like, *params, k]).fetchall()
    return [(r[0], r[1], r[2], 0.0) for r in rows]


def _rrf_merge(fts_ids: List[int], vec_ids: List[int], rrf_k: int) -> List[Tuple[int, float]]:
    """Reciprocal Rank Fusion:按排名(非分数,免归一化)融合两路召回。降序返回 [(rowid, score)]。"""
    scores: Dict[int, float] = {}
    for rank, rid in enumerate(fts_ids):
        scores[rid] = scores.get(rid, 0.0) + 1.0 / (rrf_k + rank + 1)
    for rank, rid in enumerate(vec_ids):
        scores[rid] = scores.get(rid, 0.0) + 1.0 / (rrf_k + rank + 1)
    return sorted(scores.items(), key=lambda kv: -kv[1])


def _fetch_chunks(conn: sqlite3.Connection, rowids: List[int]) -> Dict[int, Tuple[str, str]]:
    if not rowids:
        return {}
    ph = ",".join("?" * len(rowids))
    rows = conn.execute(f"SELECT rowid, text, source FROM chunks_fts WHERE rowid IN ({ph})", rowids).fetchall()
    return {r[0]: (r[1], r[2]) for r in rows}


def search(query: str, namespaces: List[str], kb_names: Optional[List[str]], top_k: int = 5) -> List[Dict[str, object]]:
    """混合检索:FTS5 + 向量 → RRF 融合 → rerank,取 top_k。

    逐级降级:embedding 关/失败 → 纯 FTS5(= 3a);rerank 关/失败 → 融合序。
    返回 [{text, source, score}]，score 越大越相关。隔离恒由 namespace/kb_name 过滤保证。
    """
    namespaces = [n for n in (namespaces or []) if n]
    if not namespaces or top_k <= 0:
        return []
    kb_names = [k for k in (kb_names or []) if k]

    from gateway import kb_embedding

    rcfg = kb_embedding.retrieval_cfg()
    fts_k = int(rcfg.get("fts_k") or 50)
    vector_k = int(rcfg.get("vector_k") or 50)
    rrf_k = int(rcfg.get("rrf_k") or 60)
    rerank_in = int(rcfg.get("rerank_in") or 30)

    conn = _connect()
    try:
        fts_hits = _fts_candidates(conn, query, namespaces, kb_names, fts_k)
        fts_ids = [h[0] for h in fts_hits]
        text_by_id: Dict[int, Tuple[str, str]] = {h[0]: (h[1], h[2]) for h in fts_hits}
        fts_score = {h[0]: h[3] for h in fts_hits}

        # 向量召回(可降级)。不同库可使用不同 embedding，逐库生成查询向量，
        # 避免把不同模型的向量空间混在一起比较。
        vec_ids: List[int] = []
        for kb_name in (kb_names or [""]):
            settings = _kb_settings(kb_name) if kb_name else {}
            embedding_model = str(settings.get("embeddingModel") or "bge-m3")
            if not kb_embedding.embedding_enabled(embedding_model) or not vector_available():
                continue
            try:
                qvecs = kb_embedding.embed_texts([query], embedding_model)
                if qvecs:
                    vhits = _vector_search(
                        conn, qvecs[0], namespaces, [kb_name] if kb_name else [],
                        vector_k, len(qvecs[0]),
                    )
                    vec_ids.extend(h[0] for h in vhits if h[0] not in vec_ids)
            except Exception as exc:
                logger.warning("kb search: 向量召回失败,降级 FTS5: %s", exc, exc_info=True)

        # 融合
        if vec_ids:
            fused = _rrf_merge(fts_ids, vec_ids, rrf_k)
            ranked = [rid for rid, _ in fused]
            base_score = dict(fused)
        else:
            ranked = fts_ids
            base_score = fts_score
        if not ranked:
            return []

        cand = ranked[:max(rerank_in, top_k)]
        missing = [r for r in cand if r not in text_by_id]
        if missing:
            text_by_id.update(_fetch_chunks(conn, missing))
        cand = [r for r in cand if r in text_by_id]

        # rerank 精排(可降级)
        score_by_id: Dict[int, float] = {}
        primary_settings = _kb_settings(kb_names[0]) if kb_names else {}
        rerank_model = str(primary_settings.get("rerankModel") or "bge-reranker-v2-m3")
        if kb_embedding.rerank_enabled(rerank_model) and len(cand) > 1:
            try:
                configured_top_k = max(1, min(50, int(primary_settings.get("topK") or top_k)))
                order = kb_embedding.rerank(
                    query, [text_by_id[r][0] for r in cand],
                    top_n=min(top_k, configured_top_k, len(cand)), model_id=rerank_model,
                )
                if order:
                    reranked = []
                    for idx, rel in order:
                        if 0 <= idx < len(cand):
                            reranked.append(cand[idx])
                            score_by_id[cand[idx]] = round(float(rel), 4)
                    cand = reranked
            except Exception as exc:
                logger.warning("kb search: rerank 失败,用融合序: %s", exc, exc_info=True)

        results: List[Dict[str, object]] = []
        threshold = max(0.0, min(1.0, float(primary_settings.get("scoreThreshold") or 0.0)))
        for rid in cand[:top_k]:
            text, source = text_by_id[rid]
            score = score_by_id.get(rid, round(float(base_score.get(rid, 0.0)), 4))
            if threshold and rid in score_by_id and score < threshold:
                continue
            results.append({"text": text, "source": source, "score": score})
        return results
    finally:
        conn.close()

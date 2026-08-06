#!/usr/bin/env python3
"""Generate and evaluate a fixed RAGAS benchmark for the production KB index.

The script is intentionally outside the gateway runtime dependency graph. Run it
from an isolated environment that contains RAGAS and LangChain; it reads the KB
index without mutating documents, chunks, vectors, or runtime configuration.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence


APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))


@dataclass(frozen=True)
class SeedChunk:
    rowid: int
    kb_name: str
    source: str
    text: str


@dataclass(frozen=True)
class EvalCase:
    case_id: str
    kb_name: str
    question: str
    reference_answer: str
    reference_source: str


def _load_runtime_env() -> None:
    from dotenv import load_dotenv
    from hermes_cli.config import get_hermes_home

    load_dotenv(get_hermes_home() / ".env", override=False)


def _db_path() -> Path:
    from hermes_cli.config import get_hermes_home

    return get_hermes_home() / "kb" / "index.sqlite"


def _connect_read_only() -> sqlite3.Connection:
    return sqlite3.connect(f"file:{_db_path()}?mode=ro", uri=True)


def _evenly_spaced(rows: Sequence[sqlite3.Row], count: int) -> list[sqlite3.Row]:
    if len(rows) <= count:
        return list(rows)
    positions = [round(index * (len(rows) - 1) / (count - 1)) for index in range(count)]
    return [rows[position] for position in positions]


def select_seed_chunks() -> list[SeedChunk]:
    """Select 22 stable, stratified chunks across every indexed knowledge base."""
    conn = _connect_read_only()
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT rowid, doc_id, kb_name, source, text, ord "
            "FROM chunks_fts WHERE namespace='public' "
            "ORDER BY kb_name, doc_id, ord"
        ).fetchall()
    finally:
        conn.close()

    by_kb: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        by_kb[str(row["kb_name"])].append(row)

    selected: list[sqlite3.Row] = []
    for kb_name in sorted(by_kb):
        kb_rows = by_kb[kb_name]
        by_doc: dict[int, list[sqlite3.Row]] = defaultdict(list)
        for row in kb_rows:
            by_doc[int(row["doc_id"])].append(row)
        if len(by_doc) > 1:
            # Spread one sample per file across different document sections so
            # template-based libraries do not produce near-duplicate questions.
            doc_groups = list(by_doc.values())
            for index, doc_rows in enumerate(doc_groups, start=1):
                position = round(index * (len(doc_rows) - 1) / (len(doc_groups) + 1))
                selected.append(doc_rows[position])
        else:
            # Tiny reference libraries get two cases; large documents get three.
            selected.extend(_evenly_spaced(kb_rows, 2 if len(kb_rows) <= 10 else 3))

    return [
        SeedChunk(
            rowid=int(row["rowid"]),
            kb_name=str(row["kb_name"]),
            source=str(row["source"]),
            text=str(row["text"]),
        )
        for row in selected
    ]


def _runtime_client(provider: str, model: str):
    from openai import OpenAI
    from hermes_cli.runtime_provider import resolve_runtime_provider

    runtime = resolve_runtime_provider(requested=provider, target_model=model)
    return OpenAI(
        base_url=str(runtime["base_url"]),
        api_key=str(runtime["api_key"]),
        timeout=120.0,
        max_retries=2,
    ), str(runtime.get("model") or model)


def _completion_text(response: Any) -> str:
    text = str(response.choices[0].message.content or "").strip()
    if not text:
        raise RuntimeError("模型返回空正文")
    return text


def _parse_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("模型输出不含 JSON 对象")
    loaded = json.loads(cleaned[start : end + 1])
    if not isinstance(loaded, dict):
        raise ValueError("模型输出不是 JSON 对象")
    return loaded


def generate_cases(output_path: Path) -> list[EvalCase]:
    client, model = _runtime_client("custom:web-glm-5-1-0d371c4e", "GLM-5.2")
    cases: list[EvalCase] = []
    seeds = select_seed_chunks()
    for index, seed in enumerate(seeds, start=1):
        prompt = (
            "你正在创建中文知识库检索评测集。请只依据给定片段生成一个事实型问题和简洁标准答案。\n"
            "要求：问题必须能由片段明确回答；不得提及‘片段’或‘文档’；避免是非题、主观题、"
            "目录标题题和依赖片段外信息的问题；答案保留关键数字、条件与专有名词。\n"
            "只输出 JSON：{\"question\":\"...\",\"reference_answer\":\"...\"}\n\n"
            f"知识库：{seed.kb_name}\n来源：{seed.source}\n内容：\n{seed.text}"
        )
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0,
            max_tokens=1024,
            response_format={"type": "json_object"},
            extra_body={"thinking": {"type": "disabled"}},
        )
        loaded = _parse_json_object(_completion_text(response))
        question = str(loaded.get("question") or "").strip()
        reference = str(loaded.get("reference_answer") or "").strip()
        if not question or not reference:
            raise ValueError(f"第 {index} 个样本缺少问题或标准答案")
        cases.append(
            EvalCase(
                case_id=f"kb-{index:02d}",
                kb_name=seed.kb_name,
                question=question,
                reference_answer=reference,
                reference_source=seed.source,
            )
        )
        print(f"generated {index}/{len(seeds)}: {seed.kb_name}", flush=True)

    payload = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "generator": "GLM-5.2",
        "sampling": "2 cases for KBs with <=10 chunks; 3 for large single-doc KBs; 1 per doc for multi-doc KBs",
        "cases": [asdict(case) for case in cases],
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return cases


def load_cases(path: Path) -> list[EvalCase]:
    loaded = json.loads(path.read_text(encoding="utf-8"))
    raw_cases = loaded.get("cases", []) if isinstance(loaded, dict) else []
    cases = [EvalCase(**item) for item in raw_cases]
    if not cases:
        raise ValueError("评测集为空")
    return cases


def _reference_context(case: EvalCase) -> str:
    conn = _connect_read_only()
    try:
        row = conn.execute(
            "SELECT text FROM chunks_fts "
            "WHERE namespace='public' AND kb_name=? AND source=? LIMIT 1",
            (case.kb_name, case.reference_source),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise ValueError(f"基准来源已不存在：{case.kb_name}/{case.reference_source}")
    return str(row[0])


def _answer_question(client: Any, model: str, question: str, contexts: list[dict[str, Any]]) -> str:
    rendered = "\n\n".join(
        f"[{index}] 来源：{item['source']}\n{item['text']}"
        for index, item in enumerate(contexts, start=1)
    )
    prompt = (
        "请仅依据检索上下文回答用户问题。答案应直接、准确、简洁，并保留关键条件和数字。"
        "若上下文不足以回答，请明确说明。不要补充上下文之外的知识。\n\n"
        f"用户问题：{question}\n\n检索上下文：\n{rendered}"
    )
    response = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        temperature=0,
        max_tokens=1024,
    )
    return _completion_text(response)


def _mean(values: Iterable[Any]) -> float | None:
    numeric = [float(value) for value in values if value is not None and not math.isnan(float(value))]
    return round(sum(numeric) / len(numeric), 4) if numeric else None


def _aggregate(rows: list[dict[str, Any]], metric_names: list[str]) -> dict[str, Any]:
    output = {name: _mean(row.get(name) for row in rows) for name in metric_names}
    output["hit_at_5"] = _mean(row.get("hit_at_5") for row in rows)
    output["mrr_at_5"] = _mean(row.get("mrr_at_5") for row in rows)
    output["document_hit_at_5"] = _mean(row.get("document_hit_at_5") for row in rows)
    output["document_mrr_at_5"] = _mean(row.get("document_mrr_at_5") for row in rows)
    output["cases"] = len(rows)
    return output


def evaluate_cases(cases_path: Path, output_path: Path, limit: int | None = None) -> dict[str, Any]:
    from langchain_openai import ChatOpenAI, OpenAIEmbeddings
    from ragas import EvaluationDataset, SingleTurnSample, evaluate
    from ragas.embeddings import LangchainEmbeddingsWrapper
    from ragas.llms import LangchainLLMWrapper
    from ragas.metrics import (
        Faithfulness,
        LLMContextPrecisionWithReference,
        LLMContextRecall,
        ResponseRelevancy,
        SemanticSimilarity,
    )
    from ragas.run_config import RunConfig
    from gateway import kb_embedding, kb_store
    from hermes_cli.runtime_provider import resolve_runtime_provider

    cases = load_cases(cases_path)
    if limit is not None:
        cases = cases[: max(1, limit)]
    answer_client, answer_model = _runtime_client("Deepseek", "deepseek-v4-pro")
    records: list[dict[str, Any]] = []
    samples: list[SingleTurnSample] = []
    for index, case in enumerate(cases, start=1):
        contexts = kb_store.search(case.question, ["public"], [case.kb_name], top_k=5)
        answer = _answer_question(answer_client, answer_model, case.question, contexts)
        sources = [str(item["source"]) for item in contexts]
        rank = sources.index(case.reference_source) + 1 if case.reference_source in sources else None
        reference_document = case.reference_source.split("#", 1)[0]
        retrieved_documents = [source.split("#", 1)[0] for source in sources]
        document_rank = (
            retrieved_documents.index(reference_document) + 1
            if reference_document in retrieved_documents
            else None
        )
        records.append(
            {
                **asdict(case),
                "answer": answer,
                "retrieved_sources": sources,
                "hit_at_5": 1.0 if rank is not None else 0.0,
                "mrr_at_5": round(1.0 / rank, 4) if rank is not None else 0.0,
                "document_hit_at_5": 1.0 if document_rank is not None else 0.0,
                "document_mrr_at_5": (
                    round(1.0 / document_rank, 4) if document_rank is not None else 0.0
                ),
            }
        )
        samples.append(
            SingleTurnSample(
                user_input=case.question,
                retrieved_contexts=[str(item["text"]) for item in contexts],
                reference_contexts=[_reference_context(case)],
                response=answer,
                reference=case.reference_answer,
            )
        )
        print(f"answered {index}/{len(cases)}: {case.kb_name}", flush=True)

    judge_runtime = resolve_runtime_provider(
        requested="custom:web-glm-5-1-0d371c4e", target_model="GLM-5.2"
    )
    judge_chat = ChatOpenAI(
        model=str(judge_runtime.get("model") or "GLM-5.2"),
        base_url=str(judge_runtime["base_url"]),
        api_key=str(judge_runtime["api_key"]),
        temperature=0,
        max_tokens=4096,
        timeout=180,
        max_retries=2,
        extra_body={"thinking": {"type": "disabled"}},
    )
    embed_cfg = kb_embedding._resolved_embed_cfg("bge-m3")
    judge_embeddings = OpenAIEmbeddings(
        model=str(embed_cfg["model"]),
        base_url=str(embed_cfg["base_url"]),
        api_key=kb_embedding._config_key(embed_cfg),
        check_embedding_ctx_length=False,
    )
    ragas_llm = LangchainLLMWrapper(judge_chat)
    ragas_embeddings = LangchainEmbeddingsWrapper(judge_embeddings)
    metrics = [
        LLMContextPrecisionWithReference(),
        LLMContextRecall(),
        Faithfulness(),
        ResponseRelevancy(strictness=1),
        SemanticSimilarity(),
    ]
    result = evaluate(
        EvaluationDataset(samples=samples),
        metrics=metrics,
        llm=ragas_llm,
        embeddings=ragas_embeddings,
        run_config=RunConfig(timeout=240, max_retries=2, max_workers=4),
        batch_size=4,
        raise_exceptions=False,
        show_progress=True,
    )
    frame = result.to_pandas()
    metric_names = [metric.name for metric in metrics]
    for index, record in enumerate(records):
        for name in metric_names:
            value = frame.iloc[index].get(name)
            record[name] = None if value is None or math.isnan(float(value)) else round(float(value), 4)

    by_kb_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        by_kb_rows[str(record["kb_name"])].append(record)
    by_kb = {
        kb_name: _aggregate(kb_rows, metric_names)
        for kb_name, kb_rows in sorted(by_kb_rows.items())
    }
    macro_average = {
        name: _mean(summary.get(name) for summary in by_kb.values())
        for name in [
            *metric_names,
            "hit_at_5",
            "mrr_at_5",
            "document_hit_at_5",
            "document_mrr_at_5",
        ]
    }
    macro_average["knowledge_bases"] = len(by_kb)
    cases_sha256 = hashlib.sha256(cases_path.read_bytes()).hexdigest()
    output = {
        "schema_version": 1,
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
        "ragas_version": __import__("ragas").__version__,
        "retrieval": "production kb_store.search top_k=5",
        "answer_model": answer_model,
        "judge_model": str(judge_runtime.get("model") or "GLM-5.2"),
        "embedding_model": str(embed_cfg["model"]),
        "vector_backend": "sqlite-vec" if kb_store.vector_available() else "numpy fallback",
        "cases_sha256": cases_sha256,
        "overall": _aggregate(records, metric_names),
        "macro_average": macro_average,
        "by_knowledge_base": by_kb,
        "cases": records,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return output


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generate-cases", type=Path, help="Generate a fixed benchmark JSON file")
    parser.add_argument("--cases", type=Path, help="Evaluate an existing benchmark JSON file")
    parser.add_argument("--output", type=Path, help="Write evaluation result JSON")
    parser.add_argument("--limit", type=int, help="Evaluate only the first N cases (smoke testing)")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if bool(args.generate_cases) == bool(args.cases):
        raise SystemExit("请且仅请选择 --generate-cases 或 --cases")
    _load_runtime_env()
    if args.generate_cases:
        generate_cases(args.generate_cases)
        return 0
    if not args.output:
        raise SystemExit("使用 --cases 时必须同时提供 --output")
    output = evaluate_cases(args.cases, args.output, limit=args.limit)
    print(json.dumps(output["overall"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

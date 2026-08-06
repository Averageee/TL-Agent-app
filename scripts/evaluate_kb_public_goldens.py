#!/usr/bin/env python3
"""Evaluate the production KB pipeline on five public golden QA datasets.

The benchmark runs in three resumable stages:

1. ``prepare`` normalizes official Hugging Face parquet files into a fixed
   benchmark with gold documents and answers.
2. ``answer`` builds an isolated KB index, runs the production retrieval path,
   and caches retrieved contexts and generated answers.
3. ``score`` applies RAGAS metrics to the cached samples.

No stage writes to the production KB index.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import re
import sqlite3
import string
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence


APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))


DATASET_SPECS = {
    "squad": {
        "file": "squad-validation.parquet",
        "repo": "rajpurkar/squad",
        "config": "plain_text",
        "split": "validation",
        "license": "CC-BY-SA-4.0",
        "language": "English",
        "kb_name": "public-gold-squad",
        "corpus_docs": 200,
    },
    "hotpotqa": {
        "file": "hotpotqa-validation.parquet",
        "repo": "hotpotqa/hotpot_qa",
        "config": "distractor",
        "split": "validation",
        "license": "CC-BY-SA-4.0",
        "language": "English",
        "kb_name": "public-gold-hotpotqa",
        "corpus_docs": None,
    },
    "qasper": {
        "file": "qasper-validation.parquet",
        "repo": "allenai/qasper",
        "config": "qasper",
        "split": "validation",
        "license": "CC-BY-4.0",
        "language": "English",
        "kb_name": "public-gold-qasper",
        "corpus_docs": 100,
    },
    "cmrc2018": {
        "file": "cmrc2018-validation.parquet",
        "repo": "hfl/cmrc2018",
        "config": "default",
        "split": "validation",
        "license": "CC-BY-SA-4.0",
        "language": "Simplified Chinese",
        "kb_name": "public-gold-cmrc2018",
        "corpus_docs": 200,
    },
    "drcd": {
        "file": "drcd-dev.parquet",
        "repo": "voidful/DRCD",
        "config": "default",
        "split": "dev",
        "license": "CC-BY-3.0",
        "language": "Traditional Chinese",
        "kb_name": "public-gold-drcd",
        "corpus_docs": 200,
    },
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _stable_id(value: str, length: int = 16) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:length]


def _filename(dataset: str, document_key: str) -> str:
    return f"{dataset}-{_stable_id(document_key)}.md"


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _read_parquet(path: Path) -> list[dict[str, Any]]:
    import pyarrow.parquet as pq

    return pq.read_table(path).to_pylist()


def _first_answer(answers: Any) -> str:
    if isinstance(answers, dict):
        values = answers.get("text") or []
    elif isinstance(answers, list):
        values = [item.get("text") for item in answers if isinstance(item, dict)]
    else:
        values = []
    return str(next((value for value in values if value), "")).strip()


def _document(dataset: str, key: str, title: str, text: str) -> dict[str, str]:
    return {
        "dataset": dataset,
        "document_id": _stable_id(f"{dataset}:{key}"),
        "filename": _filename(dataset, key),
        "title": str(title or "").strip(),
        "text": str(text or "").strip(),
    }


def _sample_unique_document_qas(
    dataset: str,
    candidates: list[dict[str, Any]],
    documents: dict[str, dict[str, str]],
    sample_size: int,
    corpus_docs: int,
    rng: random.Random,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    rng.shuffle(candidates)
    selected: list[dict[str, Any]] = []
    selected_documents: set[str] = set()
    for candidate in candidates:
        filename = str(candidate["reference_documents"][0])
        if filename in selected_documents:
            continue
        selected.append(candidate)
        selected_documents.add(filename)
        if len(selected) >= sample_size:
            break
    if len(selected) < sample_size:
        raise ValueError(f"{dataset}: only {len(selected)} unique answerable documents")

    document_items = list(documents.values())
    rng.shuffle(document_items)
    selected_doc_rows = [documents[name] for name in sorted(selected_documents)]
    selected_ids = {item["document_id"] for item in selected_doc_rows}
    for item in document_items:
        if len(selected_doc_rows) >= corpus_docs:
            break
        if item["document_id"] not in selected_ids:
            selected_doc_rows.append(item)
            selected_ids.add(item["document_id"])
    return selected, selected_doc_rows


def _prepare_flat_qa(
    dataset: str,
    rows: list[dict[str, Any]],
    sample_size: int,
    corpus_docs: int,
    rng: random.Random,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    documents: dict[str, dict[str, str]] = {}
    candidates: list[dict[str, Any]] = []
    for row in rows:
        context = str(row.get("context") or "").strip()
        question = str(row.get("question") or "").strip()
        answer = _first_answer(row.get("answers"))
        if not context or not question or not answer:
            continue
        key = _stable_id(context, 32)
        doc = _document(dataset, key, str(row.get("title") or ""), context)
        documents[doc["filename"]] = doc
        candidates.append(
            {
                "source_id": str(row.get("id") or _stable_id(question)),
                "question": question,
                "reference_answer": answer,
                "reference_documents": [doc["filename"]],
                "reference_contexts": [context],
            }
        )
    return _sample_unique_document_qas(
        dataset, candidates, documents, sample_size, corpus_docs, rng
    )


def _prepare_drcd(
    rows: list[dict[str, Any]],
    sample_size: int,
    corpus_docs: int,
    rng: random.Random,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    dataset = "drcd"
    documents: dict[str, dict[str, str]] = {}
    candidates: list[dict[str, Any]] = []
    for article in rows:
        title = str(article.get("title") or "")
        for paragraph in article.get("paragraphs") or []:
            context = str(paragraph.get("context") or "").strip()
            if not context:
                continue
            key = str(paragraph.get("id") or _stable_id(context, 32))
            doc = _document(dataset, key, title, context)
            documents[doc["filename"]] = doc
            for qa in paragraph.get("qas") or []:
                question = str(qa.get("question") or "").strip()
                answer = _first_answer(qa.get("answers"))
                if question and answer:
                    candidates.append(
                        {
                            "source_id": str(qa.get("id") or _stable_id(question)),
                            "question": question,
                            "reference_answer": answer,
                            "reference_documents": [doc["filename"]],
                            "reference_contexts": [context],
                        }
                    )
    return _sample_unique_document_qas(
        dataset, candidates, documents, sample_size, corpus_docs, rng
    )


def _prepare_hotpotqa(
    rows: list[dict[str, Any]], sample_size: int, rng: random.Random
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    dataset = "hotpotqa"
    eligible = [
        row
        for row in rows
        if str(row.get("question") or "").strip()
        and str(row.get("answer") or "").strip()
        and (row.get("supporting_facts") or {}).get("title")
    ]
    rng.shuffle(eligible)
    selected = eligible[:sample_size]
    if len(selected) < sample_size:
        raise ValueError("hotpotqa: insufficient answerable rows")

    documents: dict[str, dict[str, str]] = {}
    cases: list[dict[str, Any]] = []
    for row in selected:
        context = row.get("context") or {}
        titles = context.get("title") or []
        sentences = context.get("sentences") or []
        title_to_doc: dict[str, dict[str, str]] = {}
        for title, parts in zip(titles, sentences):
            normalized_title = str(title).strip()
            text = " ".join(str(part) for part in (parts or [])).strip()
            if not normalized_title or not text:
                continue
            doc = _document(dataset, normalized_title, normalized_title, text)
            documents.setdefault(doc["filename"], doc)
            title_to_doc[normalized_title] = doc
        gold_titles = list(dict.fromkeys(
            str(title).strip()
            for title in ((row.get("supporting_facts") or {}).get("title") or [])
            if str(title).strip()
        ))
        gold_docs = [title_to_doc[title] for title in gold_titles if title in title_to_doc]
        if not gold_docs:
            continue
        cases.append(
            {
                "source_id": str(row.get("id") or _stable_id(str(row["question"]))),
                "question": str(row["question"]).strip(),
                "reference_answer": str(row["answer"]).strip(),
                "reference_documents": [doc["filename"] for doc in gold_docs],
                "reference_contexts": [doc["text"] for doc in gold_docs],
                "difficulty": str(row.get("level") or ""),
                "question_type": str(row.get("type") or ""),
            }
        )
    if len(cases) < sample_size:
        raise ValueError(f"hotpotqa: only {len(cases)} usable selected rows")
    return cases[:sample_size], list(documents.values())


def _qasper_answer(answer_group: dict[str, Any]) -> tuple[str, list[str]]:
    for annotation in answer_group.get("answer") or []:
        if annotation.get("unanswerable"):
            continue
        free_form = str(annotation.get("free_form_answer") or "").strip()
        spans = [str(item).strip() for item in annotation.get("extractive_spans") or [] if item]
        yes_no = annotation.get("yes_no")
        if free_form:
            answer = free_form
        elif spans:
            answer = "; ".join(spans)
        elif yes_no is not None:
            answer = "yes" if yes_no else "no"
        else:
            continue
        evidence = [
            str(item).strip()
            for item in (
                annotation.get("highlighted_evidence")
                or annotation.get("evidence")
                or []
            )
            if str(item).strip()
        ]
        if evidence:
            return answer, evidence
    return "", []


def _qasper_paper_text(row: dict[str, Any], pinned_evidence: Sequence[str]) -> str:
    full_text = row.get("full_text") or {}
    sections = full_text.get("section_name") or []
    paragraph_groups = full_text.get("paragraphs") or []
    blocks = [str(row.get("title") or "").strip(), str(row.get("abstract") or "").strip()]
    for section, paragraphs in zip(sections, paragraph_groups):
        blocks.append(str(section).strip())
        blocks.extend(str(paragraph).strip() for paragraph in (paragraphs or []) if paragraph)
    text = "\n\n".join(block for block in blocks if block)
    missing_evidence = list(dict.fromkeys(
        item for item in pinned_evidence if item and item not in text
    ))
    appendix = "\n\n".join(missing_evidence)
    if len(text) <= 20_000:
        return text + ("\n\n[Selected evidence]\n" + appendix if appendix else "")
    pinned = "\n\n".join(dict.fromkeys(item for item in pinned_evidence if item))
    return text[:12_000] + "\n\n[Selected evidence]\n" + pinned + "\n\n" + text[-4_000:]


def _prepare_qasper(
    rows: list[dict[str, Any]],
    sample_size: int,
    corpus_docs: int,
    rng: random.Random,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    dataset = "qasper"
    paper_candidates: list[tuple[dict[str, Any], dict[str, Any], list[str]]] = []
    for row in rows:
        qas = row.get("qas") or {}
        usable: list[dict[str, Any]] = []
        paper_evidence: list[str] = []
        for index, question in enumerate(qas.get("question") or []):
            answer_group = (qas.get("answers") or [])[index]
            answer, evidence = _qasper_answer(answer_group)
            if answer and evidence:
                usable.append(
                    {
                        "source_id": str((qas.get("question_id") or [])[index]),
                        "question": str(question).strip(),
                        "reference_answer": answer,
                        "reference_contexts": evidence,
                    }
                )
                paper_evidence.extend(evidence)
        if usable:
            rng.shuffle(usable)
            paper_candidates.append((row, usable[0], paper_evidence))
    rng.shuffle(paper_candidates)
    selected = paper_candidates[:sample_size]
    if len(selected) < sample_size:
        raise ValueError("qasper: insufficient answerable papers")

    selected_ids = {str(row.get("id")) for row, _, _ in selected}
    extra_rows = [row for row in rows if str(row.get("id")) not in selected_ids]
    rng.shuffle(extra_rows)
    chosen_rows = [item[0] for item in selected] + extra_rows[: max(0, corpus_docs - sample_size)]
    evidence_by_id = {str(row.get("id")): evidence for row, _, evidence in selected}
    documents: dict[str, dict[str, str]] = {}
    for row in chosen_rows:
        paper_id = str(row.get("id") or _stable_id(str(row.get("title"))))
        doc = _document(
            dataset,
            paper_id,
            str(row.get("title") or paper_id),
            _qasper_paper_text(row, evidence_by_id.get(paper_id, [])),
        )
        documents[paper_id] = doc
    cases: list[dict[str, Any]] = []
    for row, candidate, _ in selected:
        paper_id = str(row.get("id"))
        cases.append({**candidate, "reference_documents": [documents[paper_id]["filename"]]})
    return cases, list(documents.values())


def prepare_benchmark(source_dir: Path, output_path: Path, sample_size: int, seed: int) -> None:
    rng = random.Random(seed)
    all_cases: list[dict[str, Any]] = []
    all_documents: list[dict[str, str]] = []
    source_files: dict[str, dict[str, Any]] = {}
    for dataset, spec in DATASET_SPECS.items():
        path = source_dir / str(spec["file"])
        if not path.is_file():
            raise FileNotFoundError(path)
        rows = _read_parquet(path)
        corpus_docs = int(spec["corpus_docs"] or 0)
        if dataset in {"squad", "cmrc2018"}:
            cases, documents = _prepare_flat_qa(
                dataset, rows, sample_size, corpus_docs, rng
            )
        elif dataset == "drcd":
            cases, documents = _prepare_drcd(rows, sample_size, corpus_docs, rng)
        elif dataset == "hotpotqa":
            cases, documents = _prepare_hotpotqa(rows, sample_size, rng)
        elif dataset == "qasper":
            cases, documents = _prepare_qasper(
                rows, sample_size, corpus_docs, rng
            )
        else:
            raise ValueError(dataset)
        for index, case in enumerate(cases, start=1):
            case.update(
                {
                    "case_id": f"{dataset}-{index:03d}",
                    "dataset": dataset,
                    "kb_name": str(spec["kb_name"]),
                    "language": str(spec["language"]),
                }
            )
        all_cases.extend(cases)
        all_documents.extend(documents)
        source_files[dataset] = {
            "repo": spec["repo"],
            "config": spec["config"],
            "split": spec["split"],
            "license": spec["license"],
            "file": spec["file"],
            "sha256": _sha256(path),
            "source_rows": len(rows),
            "benchmark_cases": len(cases),
            "corpus_documents": len(documents),
        }
        print(f"prepared {dataset}: {len(cases)} cases, {len(documents)} documents")
    payload = {
        "schema_version": 1,
        "prepared_at": _now(),
        "seed": seed,
        "sample_size_per_dataset": sample_size,
        "sources": source_files,
        "cases": all_cases,
        "documents": all_documents,
    }
    _write_json(output_path, payload)
    print(f"total: {len(all_cases)} cases, {len(all_documents)} documents")


def _patch_isolated_kb(workspace: Path):
    from gateway import kb_store
    from hermes_cli.config import get_hermes_home

    resolved = workspace.resolve()
    if resolved == get_hermes_home().resolve():
        raise ValueError("workspace must not be the production HERMES_HOME")
    resolved.mkdir(parents=True, exist_ok=True)
    os.chmod(resolved, 0o700)
    index_path = resolved / "index.sqlite"
    if index_path.exists():
        raise FileExistsError(f"isolated index already exists: {index_path}")
    kb_store._kb_dir = lambda: resolved
    kb_store._db_path = lambda: index_path
    return kb_store, index_path


def _normalize_answer(text: str) -> str:
    punctuation = string.punctuation + "，。！？；：、（）【】《》“”‘’·…—"
    table = str.maketrans("", "", punctuation)
    return "".join(str(text or "").lower().translate(table).split())


def _answer_tokens(text: str) -> list[str]:
    normalized = _normalize_answer(text)
    return re.findall(r"[a-z0-9]+|[一-鿿]", normalized)


def _token_f1(response: str, reference: str) -> float:
    response_tokens = _answer_tokens(response)
    reference_tokens = _answer_tokens(reference)
    if not response_tokens or not reference_tokens:
        return 0.0
    response_counts: dict[str, int] = defaultdict(int)
    reference_counts: dict[str, int] = defaultdict(int)
    for token in response_tokens:
        response_counts[token] += 1
    for token in reference_tokens:
        reference_counts[token] += 1
    overlap = sum(
        min(count, reference_counts.get(token, 0))
        for token, count in response_counts.items()
    )
    if not overlap:
        return 0.0
    precision = overlap / len(response_tokens)
    recall = overlap / len(reference_tokens)
    return round(2 * precision * recall / (precision + recall), 4)


def _answer_question(client: Any, model: str, question: str, contexts: list[dict[str, Any]]) -> str:
    rendered = "\n\n".join(
        f"[{index}] Source: {item['source']}\n{item['text']}"
        for index, item in enumerate(contexts, start=1)
    )
    prompt = (
        "Answer only from the retrieved contexts. Use the same language as the question. "
        "Be direct and preserve key names, numbers, and conditions. If the contexts are "
        "insufficient, say so explicitly. Do not add outside knowledge.\n\n"
        f"Question: {question}\n\nRetrieved contexts:\n{rendered}"
    )
    response = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        temperature=0,
        max_tokens=1024,
    )
    text = str(response.choices[0].message.content or "").strip()
    if not text:
        raise RuntimeError("answer model returned empty content")
    return text


def build_and_answer(
    benchmark_path: Path,
    workspace: Path,
    output_path: Path,
    workers: int,
) -> None:
    from dotenv import load_dotenv
    from gateway import kb_embedding
    from hermes_cli.config import get_hermes_home
    from evaluate_kb_ragas import _runtime_client

    load_dotenv(get_hermes_home() / ".env", override=False)
    benchmark = json.loads(benchmark_path.read_text(encoding="utf-8"))
    kb_store, index_path = _patch_isolated_kb(workspace)

    original_embedding_enabled = kb_embedding.embedding_enabled
    kb_embedding.embedding_enabled = lambda model_id=None: False
    try:
        for index, document in enumerate(benchmark["documents"], start=1):
            content = (
                str(document.get("title") or "")
                + "\n\n"
                + str(document.get("text") or "")
            ).encode("utf-8")
            kb_store.ingest(
                "public",
                str(DATASET_SPECS[document["dataset"]]["kb_name"]),
                str(document["filename"]),
                "text/markdown",
                content,
                "public-benchmark",
            )
            if index % 100 == 0:
                print(f"ingested {index}/{len(benchmark['documents'])}", flush=True)
    finally:
        kb_embedding.embedding_enabled = original_embedding_enabled

    reindex_results: dict[str, Any] = {}
    for dataset, spec in DATASET_SPECS.items():
        result = kb_store.reindex("public", str(spec["kb_name"]))
        reindex_results[dataset] = result
        print(f"reindexed {dataset}: {result}", flush=True)

    conn = sqlite3.connect(f"file:{index_path}?mode=ro", uri=True)
    try:
        document_count = int(conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
        chunk_count = int(conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0])
        vector_count = int(conn.execute("SELECT COUNT(*) FROM chunk_vectors").fetchone()[0])
    finally:
        conn.close()
    if chunk_count != vector_count:
        raise RuntimeError(f"vector coverage mismatch: chunks={chunk_count}, vectors={vector_count}")

    answer_client, answer_model = _runtime_client("Deepseek", "deepseek-v4-pro")

    def evaluate_case(case: dict[str, Any]) -> dict[str, Any]:
        contexts = kb_store.search(
            str(case["question"]), ["public"], [str(case["kb_name"])], top_k=5
        )
        answer = _answer_question(answer_client, answer_model, str(case["question"]), contexts)
        retrieved_sources = [str(item["source"]) for item in contexts]
        retrieved_documents = [source.split("#", 1)[0] for source in retrieved_sources]
        gold_documents = [str(item) for item in case["reference_documents"]]
        matched = set(retrieved_documents).intersection(gold_documents)
        first_rank = next(
            (
                index
                for index, document in enumerate(retrieved_documents, start=1)
                if document in gold_documents
            ),
            None,
        )
        return {
            **case,
            "response": answer,
            "retrieved_contexts": [str(item["text"]) for item in contexts],
            "retrieved_sources": retrieved_sources,
            "any_gold_document_hit_at_5": 1.0 if matched else 0.0,
            "all_gold_documents_hit_at_5": 1.0 if len(matched) == len(set(gold_documents)) else 0.0,
            "gold_document_recall_at_5": round(len(matched) / len(set(gold_documents)), 4),
            "mrr_at_5": round(1.0 / first_rank, 4) if first_rank else 0.0,
            "exact_match": 1.0
            if _normalize_answer(answer) == _normalize_answer(str(case["reference_answer"]))
            else 0.0,
            "token_f1": _token_f1(answer, str(case["reference_answer"])),
        }

    records: list[dict[str, Any] | None] = [None] * len(benchmark["cases"])
    with ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
        future_to_index = {
            executor.submit(evaluate_case, case): index
            for index, case in enumerate(benchmark["cases"])
        }
        completed = 0
        for future in as_completed(future_to_index):
            index = future_to_index[future]
            records[index] = future.result()
            completed += 1
            if completed % 10 == 0 or completed == len(records):
                print(f"answered {completed}/{len(records)}", flush=True)
                _write_json(
                    output_path.with_suffix(".partial.json"),
                    {
                        "schema_version": 1,
                        "completed": completed,
                        "samples": [item for item in records if item is not None],
                    },
                )

    output = {
        "schema_version": 1,
        "answered_at": _now(),
        "benchmark_sha256": _sha256(benchmark_path),
        "answer_model": answer_model,
        "retrieval": "production kb_store.search top_k=5",
        "vector_backend": "sqlite-vec" if kb_store.vector_available() else "numpy fallback",
        "isolated_index": {
            "documents": document_count,
            "chunks": chunk_count,
            "vectors": vector_count,
            "reindex": reindex_results,
        },
        "samples": records,
    }
    _write_json(output_path, output)


def _mean(values: Iterable[Any]) -> float | None:
    numeric = [
        float(value)
        for value in values
        if value is not None and not math.isnan(float(value))
    ]
    return round(sum(numeric) / len(numeric), 4) if numeric else None


def _aggregate(rows: list[dict[str, Any]], metric_names: Sequence[str]) -> dict[str, Any]:
    names = [
        *metric_names,
        "any_gold_document_hit_at_5",
        "all_gold_documents_hit_at_5",
        "gold_document_recall_at_5",
        "mrr_at_5",
        "exact_match",
        "token_f1",
    ]
    summary = {name: _mean(row.get(name) for row in rows) for name in names}
    summary["cases"] = len(rows)
    return summary


def score_samples(
    samples_path: Path,
    output_path: Path,
    workers: int,
    judge_provider: str,
    judge_model: str,
) -> None:
    from dotenv import load_dotenv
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
    from gateway import kb_embedding
    from hermes_cli.config import get_hermes_home
    from hermes_cli.runtime_provider import resolve_runtime_provider

    load_dotenv(get_hermes_home() / ".env", override=False)
    payload = json.loads(samples_path.read_text(encoding="utf-8"))
    records = payload["samples"]
    samples = [
        SingleTurnSample(
            user_input=str(item["question"]),
            retrieved_contexts=[str(value) for value in item["retrieved_contexts"]],
            reference_contexts=[str(value) for value in item["reference_contexts"]],
            response=str(item["response"]),
            reference=str(item["reference_answer"]),
        )
        for item in records
    ]
    judge_runtime = resolve_runtime_provider(
        requested=judge_provider, target_model=judge_model
    )
    judge_chat = ChatOpenAI(
        model=str(judge_runtime.get("model") or judge_model),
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
        run_config=RunConfig(timeout=240, max_retries=2, max_workers=max(1, workers)),
        batch_size=max(1, workers),
        raise_exceptions=False,
        show_progress=True,
    )
    frame = result.to_pandas()
    metric_names = [metric.name for metric in metrics]
    missing: dict[str, int] = defaultdict(int)
    for index, record in enumerate(records):
        for name in metric_names:
            value = frame.iloc[index].get(name)
            if value is None or math.isnan(float(value)):
                record[name] = None
                missing[name] += 1
            else:
                record[name] = round(float(value), 4)

    by_dataset_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        by_dataset_rows[str(record["dataset"])].append(record)
    by_dataset = {
        name: _aggregate(rows, metric_names)
        for name, rows in sorted(by_dataset_rows.items())
    }
    aggregate_names = [
        *metric_names,
        "any_gold_document_hit_at_5",
        "all_gold_documents_hit_at_5",
        "gold_document_recall_at_5",
        "mrr_at_5",
        "exact_match",
        "token_f1",
    ]
    macro_average = {
        name: _mean(summary.get(name) for summary in by_dataset.values())
        for name in aggregate_names
    }
    macro_average["datasets"] = len(by_dataset)
    output = {
        "schema_version": 1,
        "scored_at": _now(),
        "ragas_version": __import__("ragas").__version__,
        "samples_sha256": _sha256(samples_path),
        "judge_provider": judge_provider,
        "judge_model": str(judge_runtime.get("model") or judge_model),
        "embedding_model": str(embed_cfg["model"]),
        "missing_metrics": dict(missing),
        "overall": _aggregate(records, metric_names),
        "macro_average": macro_average,
        "by_dataset": by_dataset,
        "samples": records,
    }
    _write_json(output_path, output)
    print(json.dumps({"overall": output["overall"], "macro": macro_average}, indent=2))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    prepare = subparsers.add_parser("prepare", help="Normalize official parquet files")
    prepare.add_argument("--source-dir", type=Path, required=True)
    prepare.add_argument("--output", type=Path, required=True)
    prepare.add_argument("--sample-size", type=int, default=50)
    prepare.add_argument("--seed", type=int, default=20260806)

    answer = subparsers.add_parser("answer", help="Build an isolated KB and generate answers")
    answer.add_argument("--benchmark", type=Path, required=True)
    answer.add_argument("--workspace", type=Path, required=True)
    answer.add_argument("--output", type=Path, required=True)
    answer.add_argument("--workers", type=int, default=4)

    score = subparsers.add_parser("score", help="Run RAGAS against cached samples")
    score.add_argument("--samples", type=Path, required=True)
    score.add_argument("--output", type=Path, required=True)
    score.add_argument("--workers", type=int, default=4)
    score.add_argument(
        "--judge-provider", default="custom:web-glm-5-1-0d371c4e"
    )
    score.add_argument("--judge-model", default="GLM-5.2")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.command == "prepare":
        prepare_benchmark(args.source_dir, args.output, args.sample_size, args.seed)
    elif args.command == "answer":
        build_and_answer(args.benchmark, args.workspace, args.output, args.workers)
    elif args.command == "score":
        score_samples(
            args.samples,
            args.output,
            args.workers,
            args.judge_provider,
            args.judge_model,
        )
    else:
        raise AssertionError(args.command)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Прогон extraction-eval (S2.7a): python -m eval.run_extract_eval [флаги].

Режимы: --extractor {cassette,heuristic,all} (по умолчанию all). Кассетный режим
измеряет постобработку (binding/gating/дедуп) — mock-baseline/harness-only;
heuristic — rule-based планку, которую обязана побить реальная модель (S2.7b).
Без сети и ключей; детерминировано. --update-baseline записывает baselines.json;
--check-baseline завершается с exit 1 при расхождении (гейт CI).
"""

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR.parent))

from app.core.config import Settings  # noqa: E402
from app.llm.client import LLMClient  # noqa: E402
from app.llm.errors import LLMError  # noqa: E402
from app.llm.prompt_loader import EXTRACTION_PROMPT_NAME, load_prompt  # noqa: E402
from app.llm.providers.base import Provider  # noqa: E402
from app.llm.providers.mock import MockProvider  # noqa: E402
from app.llm.schemas import FactsExtraction  # noqa: E402
from app.modules.resume_intelligence.analyzer.chunks import plan_chunks  # noqa: E402
from app.modules.resume_intelligence.analyzer.dedup import canonical_key  # noqa: E402
from app.modules.resume_intelligence.analyzer.evidence import find_quote  # noqa: E402
from app.modules.resume_intelligence.analyzer.heuristic import HeuristicProvider  # noqa: E402
from app.modules.resume_intelligence.analyzer.normalize import build_payload  # noqa: E402
from app.modules.resume_intelligence.analyzer.pipeline import extract_facts  # noqa: E402
from app.modules.resume_intelligence.analyzer.skills import SkillCatalog  # noqa: E402
from app.modules.resume_intelligence.parser.runner import parse_resume_bytes  # noqa: E402
from eval.metrics import date_accuracy, skill_normalization_accuracy, unsupported_rate  # noqa: E402

DATASET_DIR = EVAL_DIR / "datasets" / "resume_extraction"
MOCK_MODEL = "mock-extractor-v1"
HEURISTIC_MODEL = "heuristic-v1"
# Детерминированный id (попадает в evidence строкой); на метрики не влияет.
EVAL_RESUME_ID = uuid.UUID("00000000-0000-0000-0000-00000000e7a1")
_SUPPORTED_TYPES = ("skill", "experience")


def _settings(role: str) -> Settings:
    return Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://eval@localhost/eval",
        redis_url="redis://localhost:6379/0",
        jwt_secret="eval-only-jwt-secret-0123456789abcdef0123456789",
        ratelimit_hmac_key="eval-only-hmac-key-0123456789abcdef0123456789",
        llm_roles__extraction=role,
    )


def _client(mode: str, catalog: SkillCatalog) -> LLMClient:
    providers: dict[str, Provider] = {"mock": MockProvider()}
    if mode == "heuristic":
        providers["heuristic"] = HeuristicProvider(catalog=catalog)
    role = f"mock:{MOCK_MODEL}" if mode == "cassette" else f"heuristic:{HEURISTIC_MODEL}"
    return LLMClient(_settings(role), providers)


def _cassette_setup(
    client: LLMClient, case: dict[str, Any], sections: list[tuple[str, str]]
) -> None:
    """Кассеты на каждый чанк: ответы из спецификации, прочие секции — {"facts": []} (K-8)."""
    mock = client._providers["mock"]
    assert isinstance(mock, MockProvider)
    prompt = load_prompt(EXTRACTION_PROMPT_NAME)
    for chunk in plan_chunks(sections):
        key = MockProvider.cassette_key(
            system=prompt.system,
            user=build_user_prompt_for(chunk.section, chunk.text),
            response_schema=FactsExtraction,
            model=MOCK_MODEL,
        )
        answers = case["model_answer_by_section"].get(chunk.section, [])
        mock._cassettes[key] = json.dumps({"facts": answers})


def build_user_prompt_for(section: str, text: str) -> str:
    """Тот же формат user-промпта, что в пайплайне (K-8); санитизация — идемпотентна."""
    from app.modules.resume_intelligence.analyzer.sanitize import sanitize_for_prompt

    sanitized, _ = sanitize_for_prompt(text)
    return f'<resume section="{section}">\n{sanitized}\n</resume>'


def _gold_index(
    case: dict[str, Any], catalog: SkillCatalog
) -> dict[tuple[str, str], dict[str, Any]]:
    index: dict[tuple[str, str], dict[str, Any]] = {}
    for gold in case["gold"]:
        payload = build_payload(gold["type"], gold["payload"], catalog)
        index[(gold["type"], canonical_key(gold["type"], payload))] = gold
    return index


def _eval_case(
    case: dict[str, Any], client: LLMClient, mode: str, catalog: SkillCatalog
) -> dict[str, Any]:
    """Прогон одного кейса; возвращает сырые счётчики для микро-усреднения."""
    data = (DATASET_DIR / case["fixture"]).read_bytes()
    parsed = asyncio.run(parse_resume_bytes(data))
    sections = [(section.name, section.text) for section in parsed.sections]
    if mode == "cassette":
        _cassette_setup(client, case, sections)
    try:
        result = asyncio.run(
            extract_facts(client, sections=sections, resume_id=EVAL_RESUME_ID, catalog=catalog)
        )
    except LLMError as exc:
        raise SystemExit(f"case {case['id']} (mode {mode}): extraction failed: {exc}") from exc

    gold_index = _gold_index(case, catalog)
    true_positive = 0
    matched_experience_pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    matched_skill_pairs: list[tuple[dict[str, Any], Any]] = []
    quote_flags: list[bool] = []
    for fact in result.facts:
        pair_key = (fact.fact_type, fact.canonical_key)
        quote = fact.evidence[0]["quote"] if fact.evidence else ""
        quote_flags.append(find_quote(quote, parsed.text))
        gold = gold_index.get(pair_key)
        if gold is None:
            continue
        true_positive += 1
        if fact.fact_type == "experience":
            matched_experience_pairs.append((dict(fact.payload), gold["payload"]))
        if fact.fact_type == "skill":
            matched_skill_pairs.append((dict(fact.payload), gold.get("skill_id")))

    predicted_keys = {(fact.fact_type, fact.canonical_key) for fact in result.facts}
    supported_gold = sum(1 for key in gold_index if key[0] in _SUPPORTED_TYPES)
    supported_matched = sum(
        1 for key in gold_index if key[0] in _SUPPORTED_TYPES and key in predicted_keys
    )
    predicted = len(result.facts)
    gold_total = len(case["gold"])
    return {
        "id": case["id"],
        "predicted": predicted,
        "gold": gold_total,
        "true_positive": true_positive,
        "supported_gold": supported_gold,
        "supported_matched": supported_matched,
        "experience_pairs": len(matched_experience_pairs),
        "exact_dates": round(
            date_accuracy(matched_experience_pairs) * len(matched_experience_pairs)
        ),
        "skill_pairs": len(matched_skill_pairs),
        "correct_skill_ids": round(
            skill_normalization_accuracy(matched_skill_pairs) * len(matched_skill_pairs)
        ),
        "unsupported": round(unsupported_rate(quote_flags) * predicted),
        "rejected": dict(sorted(result.rejected.items())),
    }


def _aggregate(cases: list[dict[str, Any]], results: list[dict[str, Any]]) -> dict[str, Any]:
    """Микро-усреднение по всем кейсам; date/skill accuracy — по парам фактов."""
    totals_predicted = sum(item["predicted"] for item in results)
    totals_gold = sum(item["gold"] for item in results)
    totals_tp = sum(item["true_positive"] for item in results)
    supported_gold = sum(item["supported_gold"] for item in results)
    supported_matched = sum(item["supported_matched"] for item in results)
    experience_pairs = sum(item["experience_pairs"] for item in results)
    exact_dates = sum(item["exact_dates"] for item in results)
    skill_pairs = sum(item["skill_pairs"] for item in results)
    correct_skill_ids = sum(item["correct_skill_ids"] for item in results)
    unsupported = sum(item["unsupported"] for item in results)

    precision = totals_tp / totals_predicted if totals_predicted else 1.0
    recall = totals_tp / totals_gold if totals_gold else 1.0
    f1 = 2.0 * precision * recall / (precision + recall) if precision + recall > 0 else 0.0
    rejections: dict[str, int] = {}
    for item in results:
        for reason, count in item["rejected"].items():
            rejections[reason] = rejections.get(reason, 0) + count
    return {
        "metrics": {
            "precision": round(precision, 6),
            "recall": round(recall, 6),
            "f1": round(f1, 6),
            "date_accuracy": round(exact_dates / experience_pairs, 6) if experience_pairs else 1.0,
            "skill_normalization_accuracy": (
                round(correct_skill_ids / skill_pairs, 6) if skill_pairs else 1.0
            ),
            "unsupported_rate": (
                round(unsupported / totals_predicted, 6) if totals_predicted else 0.0
            ),
            "recall_supported_types": (
                round(supported_matched / supported_gold, 6) if supported_gold else 1.0
            ),
        },
        "rejections": dict(sorted(rejections.items())),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Extraction evaluation harness (S2.7a)")
    parser.add_argument("--extractor", choices=("cassette", "heuristic", "all"), default="all")
    parser.add_argument("--update-baseline", action="store_true")
    parser.add_argument("--check-baseline", action="store_true")
    args = parser.parse_args()

    catalog = SkillCatalog.default()
    cases = [
        json.loads(line)
        for line in (DATASET_DIR / "cases.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    cases.sort(key=lambda case: case["id"])
    if not cases:
        print("FAIL: cases.jsonl пуст (сначала python -m eval.generate_fixtures)")
        return 1
    modes: tuple[str, ...] = (
        ("cassette", "heuristic") if args.extractor == "all" else (args.extractor,)
    )
    if "heuristic" in modes and not hasattr(HeuristicProvider, "complete"):
        print("FAIL: heuristic provider is not available (S2.4c)")
        return 1

    baselines: dict[str, Any] = {}
    for mode in modes:
        client = _client(mode, catalog)
        results = [_eval_case(case, client, mode, catalog) for case in cases]
        aggregated = _aggregate(cases, results)
        baselines[mode] = {
            "baseline": "mock-baseline/harness-only" if mode == "cassette" else "heuristic-v1",
            "metrics": aggregated["metrics"],
            "rejections": aggregated["rejections"],
        }

    report = {"suite": "resume_extraction", "cases": len(cases), "baselines": baselines}
    report_body = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    (EVAL_DIR / "report.json").write_text(report_body, encoding="utf-8")
    print(report_body)

    baselines_path = EVAL_DIR / "baselines.json"
    if args.update_baseline:
        baselines_path.write_text(report_body, encoding="utf-8")
        print(f"baseline updated: {baselines_path}")
    if args.check_baseline:
        if not baselines_path.is_file():
            print(f"FAIL: {baselines_path} не найден (сначала --update-baseline)")
            return 1
        expected = json.loads(baselines_path.read_text(encoding="utf-8"))
        for mode in modes:
            if expected.get("baselines", {}).get(mode) != baselines[mode]:
                print(f"FAIL: baseline {mode} расходится с {baselines_path}")
                return 1
        print("baseline gate OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

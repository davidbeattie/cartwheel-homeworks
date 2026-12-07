"""Run one monitoring period: fetch traces, sample, judge, correct, score.

Usage:
    uv run python -m monitoring.run --period before
    uv run python -m monitoring.run --period after
    uv run python -m monitoring.run --last-hours 24
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

CONFIG_PATH = Path(__file__).parent / "config.json"
HISTORY_PATH = Path(__file__).parent / "history.jsonl"
MONITORING_SCENARIOS = Path(__file__).parent.parent / "scenarios" / "monitoring_scenarios.jsonl"


def _load_config() -> dict[str, Any]:
    return json.loads(CONFIG_PATH.read_text())


def _load_monitoring_ids() -> set[str]:
    ids: set[str] = set()
    with open(MONITORING_SCENARIOS) as f:
        for line in f:
            line = line.strip()
            if line:
                ids.add(json.loads(line)["id"])
    return ids


def _fetch_normalized_traces(
    lf: Any,
    from_ts: datetime,
    to_ts: datetime,
) -> list[dict[str, Any]]:
    """Fetch and normalize all Langfuse traces in the time window.

    Langfuse Cloud removed GET /api/public/traces (v3) on 2026-11-16.
    If that endpoint returns 410, return an empty list so the caller
    records a zero count and exits cleanly.
    """
    from analysis.helpers.normalization import normalize_trace

    raw_traces: list[Any] = []
    page = 1
    try:
        while True:
            resp = lf.api.trace.list(
                from_timestamp=from_ts,
                to_timestamp=to_ts,
                page=page,
                limit=100,
            )
            batch = list(resp.data or [])
            if not batch:
                break
            raw_traces.extend(batch)
            if len(batch) < 100:
                break
            page += 1
    except Exception as exc:
        # Langfuse Cloud removed the v3 traces list endpoint (410 Gone).
        # Treat this as an empty result so --last-hours exits with zero count.
        if "410" in str(exc) or "LANGFUSE_V3_API_REMOVED" in str(exc):
            print(
                "  Warning: Langfuse Cloud v3 traces API removed (410). "
                "Returning empty trace list."
            )
            return []
        raise

    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for t in raw_traces:
        if t.id in seen:
            continue
        seen.add(t.id)
        full = lf.api.trace.get(t.id)
        norm = normalize_trace(full)
        normalized.append(norm)
    return normalized


def _build_conversations(
    normalized: list[dict[str, Any]],
    monitoring_ids: set[str] | None = None,
    model: str | None = None,
) -> list[dict[str, Any]]:
    """Merge multi-turn traces and validate conversations.

    If monitoring_ids is given, restricts to those scenarios and validates
    that all 50 are present. If model is given, validates each conversation
    used the right model.
    """
    from analysis.helpers.normalization import _merge_multi_turn

    # Filter to monitoring scenarios when IDs are provided
    if monitoring_ids is not None:
        normalized = [
            t for t in normalized
            if t.get("meta", {}).get("scenario_id") in monitoring_ids
        ]

    merged = _merge_multi_turn(normalized)

    if monitoring_ids is not None:
        present = {c.get("meta", {}).get("scenario_id") for c in merged}
        missing = monitoring_ids - present
        if missing:
            raise ValueError(
                f"Period is missing {len(missing)} scenario IDs: {sorted(missing)[:5]}"
            )

    if model is not None:
        for conv in merged:
            conv_models = conv.get("models", [])
            if conv_models and not any(model in str(m) for m in conv_models):
                sid = conv.get("meta", {}).get("scenario_id", "?")
                raise ValueError(
                    f"Scenario {sid} used unexpected model {conv_models}; expected {model}"
                )

    return merged


def _conversations_to_trace_dicts(conversations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Extract the fields needed for sampling and judging."""
    result = []
    for conv in conversations:
        tools = [
            m["name"]
            for m in conv.get("trace", [])
            if m.get("role") == "tool_call" and m.get("name")
        ]
        result.append({
            "id": conv["id"],
            "text": conv.get("text", ""),
            "tools": tools,
            "turn_count": conv.get("features", {}).get("turn_count", 1),
            "scenario_id": conv.get("meta", {}).get("scenario_id"),
        })
    return result


def run_period(period_label: str, config: dict[str, Any], lf: Any) -> None:
    """Run the monitor for one named period from config.json."""
    monitoring_ids = _load_monitoring_ids()
    period = next(
        (p for p in config["periods"] if p["label"] == period_label), None
    )
    if period is None:
        raise ValueError(f"Period {period_label!r} not found in config.json")

    from_ts = datetime.fromisoformat(period["from"])
    to_ts = datetime.fromisoformat(period["to"])

    print(f"\nFetching traces for period '{period_label}'  ({period['from']} → {period['to']})")
    normalized = _fetch_normalized_traces(lf, from_ts, to_ts)
    print(f"  {len(normalized)} raw Langfuse traces fetched")

    conversations = _build_conversations(
        normalized, monitoring_ids, config["model"]
    )
    print(f"  {len(conversations)} conversation records (50 scenarios)")

    _run_common(config, period_label, normalized, conversations, lf)


def run_last_hours(hours: int, config: dict[str, Any], lf: Any) -> None:
    """Run the monitor over the last N hours of traces."""
    now = datetime.now(timezone.utc)
    from_ts = now - timedelta(hours=hours)
    label = f"last-{hours}h-{now.strftime('%Y%m%dT%H%M')}"

    print(f"\nFetching traces for the last {hours} hours  ({from_ts.isoformat()} → {now.isoformat()})")
    normalized = _fetch_normalized_traces(lf, from_ts, now)
    print(f"  {len(normalized)} raw Langfuse traces fetched")

    if not normalized:
        print("  No eligible traces in this window; recording zero count.")
        record = {
            "period": label,
            "judge_id": config["judge_id"],
            "model": config["model"],
            "n_langfuse_traces": 0,
            "n_conversations": 0,
            "n_random": 0,
            "n_risk": 0,
            "raw": None,
            "corrected": None,
            "ci_low": None,
            "ci_high": None,
            "failure_sensitivity": None,
            "pass_specificity": None,
        }
        with open(HISTORY_PATH, "a") as fh:
            fh.write(json.dumps(record) + "\n")
        return

    conversations = _build_conversations(normalized)
    print(f"  {len(conversations)} conversation records")

    _run_common(config, label, normalized, conversations, lf)


def _run_common(
    config: dict[str, Any],
    label: str,
    raw_traces: list[dict[str, Any]],
    conversations: list[dict[str, Any]],
    lf: Any,
) -> None:
    """Sample, judge, correct, write scores, and append to history."""
    import os as _os

    from monitoring.correct import corrected_mode_prevalence
    from monitoring.sample import DEFAULT_RISK_GROUPS, select_traces
    from monitoring.write_scores import build_score_records, post_scores

    judge_id = config["judge_id"]
    judge_mode = config["judge_mode"]
    random_rate = config["random_rate"]
    risk_group_names = config.get("risk_groups", ["policy_lookup"])
    threshold = config["threshold"]

    trace_dicts = _conversations_to_trace_dicts(conversations)

    configured_risk_groups = {
        name: DEFAULT_RISK_GROUPS[name]
        for name in risk_group_names
        if name in DEFAULT_RISK_GROUPS
    }

    plan = select_traces(trace_dicts, random_rate, configured_risk_groups)

    n_random = len(plan["random"])
    n_risk_total = sum(len(v) for v in plan["risk_groups"].values())
    n_to_judge = len(plan["to_judge"])

    print(f"\nSampling plan for '{label}':")
    print(f"  Conversations: {len(conversations)}")
    print(f"  Random sample ({random_rate:.0%}): {n_random}")
    for grp, traces in plan["risk_groups"].items():
        print(f"  Risk group '{grp}': {len(traces)}")
    print(f"  To judge (deduplicated): {n_to_judge}")

    print(f"\nRunning judge '{judge_id}' on {n_to_judge} traces...")

    # Ollama cloud models are mapped to "openai/..." in LITELLM_COURSE_MODELS.
    # Temporarily point LiteLLM's OpenAI-compatible calls at Ollama cloud so
    # the judge uses OLLAMA_API_KEY, not OPENAI_API_KEY.
    from agent.agent import OLLAMA_CLOUD_BASE_URL
    from monitoring.run_judges import judge_sample, judge_test_data

    # Corporate SSL proxy needs truststore so LiteLLM/httpx can verify certs.
    try:
        import truststore
        truststore.inject_into_ssl()
    except Exception:
        pass  # not available or not needed outside the corporate network

    _saved_base = _os.environ.get("OPENAI_API_BASE")
    _saved_key = _os.environ.get("OPENAI_API_KEY")
    _os.environ["OPENAI_API_BASE"] = OLLAMA_CLOUD_BASE_URL
    _os.environ["OPENAI_API_KEY"] = _os.environ.get("OLLAMA_API_KEY", "")
    try:
        all_verdicts = judge_sample(judge_id, plan["to_judge"])
    finally:
        if _saved_base is not None:
            _os.environ["OPENAI_API_BASE"] = _saved_base
        else:
            _os.environ.pop("OPENAI_API_BASE", None)
        if _saved_key is not None:
            _os.environ["OPENAI_API_KEY"] = _saved_key
        else:
            _os.environ.pop("OPENAI_API_KEY", None)

    random_ids = {t["id"] for t in plan["random"]}
    random_verdicts = {tid: v for tid, v in all_verdicts.items() if tid in random_ids}

    risk_verdicts: dict[str, int] = {}
    for grp_traces in plan["risk_groups"].values():
        for t in grp_traces:
            risk_verdicts[t["id"]] = all_verdicts[t["id"]]

    test_labels, test_preds = judge_test_data(judge_id)
    sample_preds = [random_verdicts[t["id"]] for t in plan["random"]]
    estimate = corrected_mode_prevalence(sample_preds, test_labels, test_preds)

    print(f"\nEstimate for '{label}':")
    print(f"  Raw flag rate:  {estimate['raw']:.4f}")
    print(f"  Corrected:      {estimate['corrected']:.4f}")
    print(f"  95% CI:         [{estimate['ci_low']:.4f}, {estimate['ci_high']:.4f}]")
    print(f"  Threshold:      {threshold}")
    if estimate["corrected"] > threshold:
        print("  *** Corrected rate EXCEEDS threshold — start error analysis ***")

    records = build_score_records(
        judge_mode, random_verdicts, risk_verdicts, estimate, label
    )
    n_written = post_scores(records)
    print(f"\nWrote {n_written} Langfuse scores for period '{label}'")

    history_record = {
        "period": label,
        "judge_id": judge_id,
        "model": config["model"],
        "n_langfuse_traces": len(raw_traces),
        "n_conversations": len(conversations),
        "n_random": n_random,
        "n_risk": n_risk_total,
        "raw": estimate["raw"],
        "corrected": estimate["corrected"],
        "ci_low": estimate["ci_low"],
        "ci_high": estimate["ci_high"],
        "failure_sensitivity": estimate["failure_sensitivity"],
        "pass_specificity": estimate["pass_specificity"],
    }
    with open(HISTORY_PATH, "a") as fh:
        fh.write(json.dumps(history_record) + "\n")
    print(f"Appended record to {HISTORY_PATH}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run one Cartwheel monitoring period")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--period", metavar="LABEL", help="named period from config.json")
    group.add_argument(
        "--last-hours", type=int, metavar="N", help="monitor traces from the last N hours"
    )
    args = parser.parse_args()

    config = _load_config()
    from analysis.helpers.langfuse_io import _client

    lf = _client()

    if args.period:
        run_period(args.period, config, lf)
    else:
        run_last_hours(args.last_hours, config, lf)


if __name__ == "__main__":
    main()

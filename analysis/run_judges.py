"""HW5: judge development for the denial_without_reason failure mode.

Run from the repo root:
    uv run python analysis/run_judges.py prepare
    uv run python analysis/run_judges.py split
    uv run python analysis/run_judges.py dev   --judge <judge_id> --prompt <prompt_path>
    uv run python analysis/run_judges.py test  --judge <judge_id>
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from analysis.helpers import (
    freeze_judge,
    judge_alignment,
    register_judge,
    run_judge,
    split_labels,
)
from observability.instrument import load_env

# Load .env so OPENAI_API_KEY is available to the DocETL backend
load_env()

REPO_ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = REPO_ROOT / "analysis" / "state"
MODE = "denial_without_reason"
JUDGE_MODEL = "gpt-4o-mini"


# ---------------------------------------------------------------------------
# Part B helpers
# ---------------------------------------------------------------------------

def prepare_inputs() -> None:
    """Read HW4 traces and save one record per labeled conversation."""
    trace_path = REPO_ROOT / "traces" / "support_traces.json"
    labels_path = STATE_DIR / "hw5_labels" / f"{MODE}.jsonl"

    with open(trace_path) as f:
        raw = json.load(f)
    all_traces = raw.get("traces", [])

    # Build index: scenario_id -> list of traces (sorted by timestamp)
    by_scenario: dict[str, list[dict]] = {}
    for t in all_traces:
        sid = t.get("cartwheel_scenario_id", "")
        if sid:
            by_scenario.setdefault(sid, []).append(t)
    for sid in by_scenario:
        by_scenario[sid].sort(key=lambda t: t.get("timestamp", ""))

    # Load labeled IDs
    labeled_ids = set()
    for line in labels_path.read_text().splitlines():
        if line.strip():
            labeled_ids.add(json.loads(line)["trace_id"])

    def extract_text(data):
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except (json.JSONDecodeError, ValueError):
                return data
        if isinstance(data, list):
            parts = []
            for item in data:
                if isinstance(item, dict):
                    for p in item.get("parts", []):
                        if isinstance(p, dict) and p.get("type") == "text":
                            parts.append(str(p.get("content", "")))
            return "\n".join(parts)
        return str(data)

    records = []
    for sid in sorted(labeled_ids):
        traces = by_scenario.get(sid, [])
        if not traces:
            continue

        messages = []
        for trace in traces:
            # User message
            user_text = extract_text(trace.get("input", []))
            if user_text:
                messages.append({"role": "user", "content": user_text})

            # Tool calls and results
            obs = sorted(
                trace.get("observations", []),
                key=lambda o: o.get("startTime", o.get("start_time", "")),
            )
            for o in obs:
                if o.get("type") == "TOOL":
                    inp = o.get("input", {})
                    out = o.get("output", {})
                    messages.append({
                        "role": "tool_call",
                        "name": o.get("name", ""),
                        "content": json.dumps(inp) if not isinstance(inp, str) else inp,
                    })
                    messages.append({
                        "role": "tool_result",
                        "name": o.get("name", ""),
                        "content": json.dumps(out) if not isinstance(out, str) else out,
                    })

            # Agent reply
            agent_text = extract_text(trace.get("output", []))
            if agent_text:
                messages.append({"role": "assistant", "content": agent_text})

        records.append({"trace_id": sid, "trace": messages})

    out_path = STATE_DIR / "hw5_trace_inputs.json"
    with open(out_path, "w") as f:
        json.dump(records, f, indent=2)

    print(f"Wrote {len(records)} trace inputs to {out_path}")
    missing = labeled_ids - {r["trace_id"] for r in records}
    if missing:
        print(f"WARNING: no trace data found for {len(missing)} labeled IDs: {sorted(missing)[:5]}")


def split_data(mode: str = MODE) -> None:
    """Split labels 20/40/40 and report class counts."""
    inputs_path = STATE_DIR / "hw5_trace_inputs.json"
    records = json.loads(inputs_path.read_text())
    eligible_ids = [r["trace_id"] for r in records]

    splits = split_labels(
        mode,
        fractions=(0.20, 0.40, 0.40),
        seed=7,
        min_per_class=6,
        eligible_trace_ids=eligible_ids,
    )

    # Load labels for counts
    labels_path = STATE_DIR / "hw5_labels" / f"{mode}.jsonl"
    labels = {json.loads(l)["trace_id"]: json.loads(l)["label"]
              for l in labels_path.read_text().splitlines() if l.strip()}

    print(f"\nSplit for mode: {mode}")
    print(f"{'Set':<8} {'Pass':>6} {'Fail':>6} {'Total':>7}")
    print("-" * 30)
    for name in ("train", "dev", "test"):
        ids = splits[name]
        p = sum(1 for tid in ids if labels.get(tid, 0) == 1)
        f = sum(1 for tid in ids if labels.get(tid, 0) == 0)
        print(f"{name:<8} {p:>6} {f:>6} {len(ids):>7}")
    print(f"\nTotal labeled: {len(eligible_ids)}")


def _ollama_classify(trace_inputs: dict) -> object:
    """Return a classify(prompt, trace_ids) callable backed by Ollama cloud.

    Bypasses DocETL — calls gemma4:31b directly via LiteLLM. Used because
    OPENAI_API_KEY / GEMINI_API_KEY are not configured; only OLLAMA_API_KEY is.
    """
    import truststore
    truststore.inject_into_ssl()
    import litellm
    from analysis.helpers.scale import JudgeBatch

    ollama_key = os.environ.get("OLLAMA_API_KEY", "")
    if not ollama_key:
        raise RuntimeError("OLLAMA_API_KEY is not set in .env")

    def _fmt(record: dict) -> str:
        lines = []
        for m in record.get("trace", []):
            role = m.get("role", "")
            content = str(m.get("content", ""))
            name = m.get("name", "")
            if role == "user":
                lines.append(f"[User] {content}")
            elif role == "assistant":
                lines.append(f"[Agent] {content}")
            elif role == "tool_call":
                lines.append(f"[Tool call: {name}] {content[:300]}")
            elif role == "tool_result":
                lines.append(f"[Tool result: {name}] {content[:400]}")
        return "\n".join(lines)

    def classify(prompt_text: str, trace_ids: list) -> JudgeBatch:
        batch = JudgeBatch()
        for tid in trace_ids:
            record = trace_inputs.get(tid)
            if not record:
                raise ValueError(f"No trace input for {tid}")
            full_prompt = (
                f"{prompt_text}\n\n"
                "--- Trace to evaluate ---\n"
                f"{_fmt(record)}\n\n"
                "Return your assessment as a JSON object with two fields: "
                "\"critique\" (detailed reasoning) and \"result\" (exactly Pass or Fail)."
            )
            resp = litellm.completion(
                model="openai/gemma4:31b",
                messages=[{"role": "user", "content": full_prompt}],
                api_base="https://ollama.com/v1",
                api_key=ollama_key,
                response_format={"type": "json_object"},
            )
            content = resp.choices[0].message.content or ""
            try:
                parsed = json.loads(content)
                result = str(parsed.get("result", "")).strip()
                critique = str(parsed.get("critique", content))
            except (json.JSONDecodeError, ValueError):
                result = "Pass" if "Pass" in content else "Fail"
                critique = content
            batch[tid] = 1 if result == "Pass" else 0
            batch.critiques[tid] = critique
        return batch

    return classify


# ---------------------------------------------------------------------------
# Part C helper
# ---------------------------------------------------------------------------

def run_development(mode: str, prompt_path: str) -> None:
    """Register prompt, run on dev, print alignment metrics."""
    prompt_text = Path(prompt_path).read_text()

    record = register_judge(
        mode=mode,
        prompt_text=prompt_text,
        judge_model="gemma4:31b",
    )
    judge_id = record["judge_id"]
    print(f"Registered judge: {judge_id}  (hash {record['prompt_hash']})")
    print(f"Model: gemma4:31b via Ollama cloud  |  Split: dev")

    inputs_path = STATE_DIR / "hw5_trace_inputs.json"
    trace_inputs = {r["trace_id"]: r for r in json.loads(inputs_path.read_text())}
    classify_fn = _ollama_classify(trace_inputs)

    run_judge(judge_id, split="dev", batch_size=5, classify=classify_fn)
    result = judge_alignment(judge_id, split="dev")

    out = REPO_ROOT / "analysis" / "report" / f"dev-{judge_id}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w") as f:
        json.dump(result, f, indent=2)

    _print_metrics(result, "Development")
    print(f"\nMetrics saved to {out}")
    if result["disagreements"]:
        print(f"\nDisagreements ({len(result['disagreements'])}): {result['disagreements']}")


# ---------------------------------------------------------------------------
# Part D helper
# ---------------------------------------------------------------------------

def run_test(judge_id: str) -> None:
    """Freeze judge, run on test, save metrics."""
    freeze_judge(judge_id)
    print(f"Frozen judge: {judge_id}")

    inputs_path = STATE_DIR / "hw5_trace_inputs.json"
    trace_inputs = {r["trace_id"]: r for r in json.loads(inputs_path.read_text())}
    classify_fn = _ollama_classify(trace_inputs)

    run_judge(judge_id, split="test", batch_size=5, classify=classify_fn)
    result = judge_alignment(judge_id, split="test")

    out = REPO_ROOT / "analysis" / "report" / f"test-{judge_id}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w") as f:
        json.dump(result, f, indent=2)

    _print_metrics(result, "Test (final)")
    print(f"\nMetrics saved to {out}")


# ---------------------------------------------------------------------------
# Shared display
# ---------------------------------------------------------------------------

def _print_metrics(result: dict, label: str) -> None:
    print(f"\n{'─'*40}")
    print(f"{label} metrics  |  judge: {result['judge_id']}")
    print(f"{'─'*40}")
    print(f"  TPR (Pass agreement):  {result['tpr']:.3f}  "
          f"95% CI {result['tpr_interval']}")
    print(f"  TNR (Fail agreement):  {result['tnr']:.3f}  "
          f"95% CI {result['tnr_interval']}")
    print(f"  Overall agreement:     {result['agreement']:.3f}")
    print(f"  Confusion: TP={result['tp']} FN={result['fn']} "
          f"TN={result['tn']} FP={result['fp']}  n={result['n']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("prepare")
    sub.add_parser("split")
    dev_p = sub.add_parser("dev")
    dev_p.add_argument("--judge", required=False)
    dev_p.add_argument("--prompt", required=True)
    test_p = sub.add_parser("test")
    test_p.add_argument("--judge", required=True)
    args = parser.parse_args()

    if args.cmd == "prepare":
        prepare_inputs()
    elif args.cmd == "split":
        split_data()
    elif args.cmd == "dev":
        run_development(MODE, args.prompt)
    elif args.cmd == "test":
        run_test(args.judge)
    else:
        parser.print_help()

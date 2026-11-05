"""Custom review server for HW4 error analysis.

Adapted from the error-discovery skill and analysis/server.py.
Loads traces from traces/support_traces.json and scenarios from
scenarios/support_scenarios.jsonl, groups them by scenario_id,
and serves the merged data through the same API the skill uses.

Run from the repo root:
    python analysis/review_app/server.py        # port 8030
    python analysis/review_app/server.py --port 8031
"""
from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
HERE      = Path(__file__).resolve().parent
STATE_DIR = REPO_ROOT / "analysis" / "state"
UI_DIR    = HERE / "ui"

API_FILES: dict[str, Path] = {
    "/api/samples":     STATE_DIR / "samples.json",
    "/api/annotations": STATE_DIR / "annotations.json",
    "/api/graph":       STATE_DIR / "graph.json",
    "/api/patterns":    STATE_DIR / "patterns.json",
    "/api/suggestions": STATE_DIR / "suggestions.json",
    "/api/splits":      STATE_DIR / "splits.json",
}
API_DEFAULTS: dict[str, Any] = {
    "/api/samples":     [],
    "/api/annotations": [],
    "/api/graph":       {"nodes": [], "clusters": []},
    "/api/patterns":    {},
    "/api/suggestions": [],
    "/api/splits":      {},
}


def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(path)


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

def _extract_text(data: Any) -> str:
    """Pull plain text from the OTel GenAI message format."""
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except (json.JSONDecodeError, ValueError):
            return data
    if isinstance(data, list):
        parts: list[str] = []
        for item in data:
            if isinstance(item, dict):
                for part in item.get("parts", []):
                    if isinstance(part, dict) and part.get("type") == "text":
                        parts.append(str(part.get("content", "")))
        return "\n".join(parts)
    return str(data)


def _load_scenarios() -> dict[str, dict[str, Any]]:
    path = REPO_ROOT / "scenarios" / "support_scenarios.jsonl"
    out: dict[str, dict[str, Any]] = {}
    if not path.exists():
        return out
    for line in path.read_text().splitlines():
        line = line.strip()
        if line:
            try:
                s = json.loads(line)
                out[s["id"]] = s
            except (json.JSONDecodeError, KeyError):
                pass
    return out


def build_samples() -> list[dict[str, Any]]:
    """Build the full sample list from traces + scenarios."""
    scenarios = _load_scenarios()

    trace_path = REPO_ROOT / "traces" / "support_traces.json"
    if not trace_path.exists():
        return []
    raw = json.loads(trace_path.read_text())
    traces_raw: list[dict[str, Any]] = raw.get("traces", [])

    # Group by scenario_id, sort turns by timestamp
    by_sc: dict[str, list[dict[str, Any]]] = {}
    for t in traces_raw:
        sid = t.get("cartwheel_scenario_id")
        if sid:
            by_sc.setdefault(sid, []).append(t)
    for sid in by_sc:
        by_sc[sid].sort(key=lambda t: t.get("timestamp", ""))

    samples: list[dict[str, Any]] = []
    for sid in sorted(by_sc.keys()):
        traces = by_sc[sid]
        scenario = scenarios.get(sid, {})
        tuple_ = scenario.get("tuple", {})

        turns: list[dict[str, Any]] = []
        for i, trace in enumerate(traces):
            # Extract cartwheel.* attrs from metadata
            md = trace.get("metadata", {})
            if isinstance(md, str):
                try:
                    md = json.loads(md)
                except (json.JSONDecodeError, ValueError):
                    md = {}
            attrs = md.get("attributes", {}) if isinstance(md, dict) else {}

            user_text = _extract_text(trace.get("input", []))
            agent_text = _extract_text(trace.get("output", []))

            # Tool steps from TOOL observations, ordered by startTime
            obs = sorted(
                trace.get("observations", []),
                key=lambda o: o.get("startTime", o.get("start_time", "")),
            )
            tools: list[dict[str, Any]] = []
            for o in obs:
                if o.get("type") == "TOOL":
                    inp = o.get("input", {})
                    out_ = o.get("output", {})
                    tools.append({
                        "name": o.get("name", "tool"),
                        "arguments": inp if isinstance(inp, (dict, list)) else {"raw": inp},
                        "result": out_ if isinstance(out_, (dict, list)) else {"raw": out_},
                        "latency_ms": round(float(o.get("latency", 0)) * 1000),
                    })

            html_path = trace.get("htmlPath", "")
            turns.append({
                "turn_num": i + 1,
                "trace_id": trace.get("id", ""),
                "langfuse_url": f"http://localhost:3000{html_path}" if html_path else "",
                "user": user_text,
                "tools": tools,
                "agent": agent_text,
                "prompt_version": attrs.get("cartwheel.prompt_version", ""),
                "user_id": attrs.get("cartwheel.user_id", ""),
            })

        expected = scenario.get("expected", {})
        if expected.get("evaluation") == "objective":
            exp_text = expected.get("outcome", "") + " — " + expected.get("reason", "")
            exp_src = expected.get("source", {}).get("reference", "")
        else:
            exp_text = expected.get("criterion", "")
            exp_src = expected.get("source", {}).get("reference", "")

        samples.append({
            "trace_id": sid,
            "turns": turns,
            "meta": {
                "scenario_id": sid,
                "group": scenario.get("scenario_group", ""),
                "role": tuple_.get("role", ""),
                "intent": (tuple_.get("intent") or "").replace("_", " "),
                "difficulty": (tuple_.get("difficulty") or "").replace("_", " "),
                "user_style": (tuple_.get("user_style") or "").replace("_", " "),
                "turn_count": tuple_.get("turn_count", 1),
                "dq": scenario.get("data_quality_case_id"),
                "user_id": tuple_.get("user_id"),
            },
            "expected_text": exp_text,
            "expected_src": exp_src,
            "expected_eval": expected.get("evaluation", ""),
        })

    return samples


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------

class ReviewHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        return  # quiet

    def _send_json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path, content_type: str) -> None:
        if not path.exists():
            self._send_json({"error": "not found"}, status=404)
            return
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> Any:
        length = int(self.headers.get("Content-Length", 0))
        if length == 0:
            return None
        raw = self.rfile.read(length)
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return None

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send_json({}, status=204)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self._send_file(UI_DIR / "index.html", "text/html; charset=utf-8")
            return
        if path.startswith("/ui/"):
            asset = UI_DIR / path[len("/ui/"):]
            if asset.is_file():
                self._send_file(asset, _guess_type(asset))
                return
        # /api/samples is built fresh from the data files every time
        if path == "/api/samples":
            existing = _read_json(API_FILES["/api/samples"], [])
            if not existing:
                data = build_samples()
                _write_json(API_FILES["/api/samples"], data)
                self._send_json(data)
            else:
                self._send_json(existing)
            return
        if path in API_FILES:
            self._send_json(_read_json(API_FILES[path], API_DEFAULTS[path]))
            return
        self._send_json({"error": f"unknown: {path}"}, status=404)

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        # Allow rebuilding samples by POSTing to /api/samples/rebuild
        if path == "/api/samples/rebuild":
            data = build_samples()
            _write_json(API_FILES["/api/samples"], data)
            self._send_json({"ok": True, "count": len(data)})
            return
        if path not in API_FILES:
            self._send_json({"error": f"cannot POST to {path}"}, status=404)
            return
        data = self._read_body()
        if data is None:
            self._send_json({"error": "expected JSON body"}, status=400)
            return
        _write_json(API_FILES[path], data)
        self._send_json({"ok": True, "count": _count(data)})


def _count(data: Any) -> int:
    if isinstance(data, (list, dict)):
        return len(data)
    return 0


def _guess_type(path: Path) -> str:
    return {".html": "text/html; charset=utf-8", ".css": "text/css",
            ".js": "text/javascript", ".json": "application/json"}.get(
        path.suffix, "application/octet-stream")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8030)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--rebuild", action="store_true",
                        help="force rebuild samples.json from trace + scenario files")
    args = parser.parse_args()

    STATE_DIR.mkdir(parents=True, exist_ok=True)

    if args.rebuild:
        data = build_samples()
        _write_json(API_FILES["/api/samples"], data)
        print(f"rebuilt {len(data)} samples → {API_FILES['/api/samples']}")

    server = ThreadingHTTPServer((args.host, args.port), ReviewHandler)
    url = f"http://{args.host}:{args.port}/"
    print(f"Cartwheel review interface: {url}")
    print(f"State files: {STATE_DIR}")
    print("Keyboard: ←/→ navigate  ·  n = no failure  ·  f = failure (type note)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()

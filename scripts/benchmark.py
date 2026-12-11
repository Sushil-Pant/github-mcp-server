#!/usr/bin/env python
"""Reproducible benchmark for the GitHub MCP server. Nothing here is hard-coded: every number
printed (and written to benchmark_results.json) is measured during this run.

    python scripts/benchmark.py                  # replay mode: recorded real payloads, offline
    python scripts/benchmark.py --live           # real GitHub API (uses GITHUB_TOKEN if set)
    python scripts/benchmark.py --rounds 200     # more latency samples

MODES (the output labels which one produced each number):
  replay  Serves REAL GitHub responses recorded by scripts/capture_fixtures.py through a mock
          transport. Deterministic and offline. Latency here is SERVER + MCP PROTOCOL OVERHEAD
          ONLY (no network). Payload/token reduction is exact, because the payloads are real.
  live    Calls api.github.com. Latency includes real network time. Subject to rate limits.

WHAT IS MEASURED
  1. Tool-call success rate and schema-validation pass rate (input args against the tool's
     JSON schema; output against the Pydantic output model), through the full MCP protocol.
  2. Average and P95 latency per tool call (nearest-rank percentile).
  3. Payload / token reduction vs. the raw GitHub JSON a naive proxy would forward.
  4. Error-handling accuracy over simulated failures (see ERROR_SCENARIOS).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import platform
import statistics
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib.metadata import version
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from jsonschema import Draft202012Validator  # noqa: E402  (installed as a dependency of mcp)

from github_mcp.models import outputs as out  # noqa: E402
from tests.helpers import call, open_session  # noqa: E402
from tests.replay import Fixtures, replay_transport  # noqa: E402

RESULTS_FILE = ROOT / "benchmark_results.json"

# Tools that fetch and reshape GitHub data. Only these count toward payload-reduction totals.
DATA_TOOLS = {
    "search_repositories", "get_repo_overview", "get_file_contents",
    "list_issues", "list_pull_requests", "get_pr_diff_summary",
}


# --------------------------------------------------------------------------- measuring transport
@dataclass
class RawResponse:
    path: str
    size: int
    text: str
    auxiliary: bool  # internal helper request (e.g. per_page=1 count): not part of the naive baseline


class MeasuringTransport(httpx.AsyncBaseTransport):
    """Wraps any transport and records exactly what GitHub sent back, byte for byte."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self.inner = inner
        self.records: list[RawResponse] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self.inner.handle_async_request(request)
        body = await response.aread()
        auxiliary = request.url.params.get("per_page") == "1" and not request.url.path.startswith("/search")
        self.records.append(
            RawResponse(request.url.path, len(body), body.decode("utf-8", "replace"), auxiliary)
        )
        return response

    async def aclose(self) -> None:
        await self.inner.aclose()


def make_token_counter() -> tuple[Callable[[str], int], str]:
    try:
        import tiktoken

        encoding = tiktoken.get_encoding("cl100k_base")
        encoding.encode("probe")
        return (lambda text: len(encoding.encode(text, disallowed_special=())), "tiktoken cl100k_base (exact)")
    except Exception:  # noqa: BLE001 - offline sandbox, missing package, etc.
        return (
            lambda text: math.ceil(len(text) / 4),
            "APPROXIMATION ceil(chars/4); install tiktoken (pip install -e '.[bench]') for exact counts",
        )


def percentile(values: list[float], p: float) -> float:
    """Nearest-rank percentile."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]


# --------------------------------------------------------------------------- success cases
@dataclass
class Case:
    tool: str
    args: dict[str, Any]
    model: type
    label: str = ""

    @property
    def name(self) -> str:
        return self.label or self.tool


def build_cases(meta: dict[str, Any]) -> list[Case]:
    owner, repo = meta["owner"], meta["repo"]
    return [
        Case("search_repositories", {"query": "mcp server", "language": "Python", "min_stars": 1000,
                                     "sort": "stars", "limit": 10}, out.RepoSearchResult),
        Case("get_repo_overview", {"owner": owner, "repo": repo}, out.RepoOverview),
        Case("get_file_contents", {"owner": owner, "repo": repo, "path": "README.md"},
             out.FileContents, "get_file_contents (file)"),
        Case("get_file_contents", {"owner": owner, "repo": repo, "path": ""},
             out.DirectoryListing, "get_file_contents (dir)"),
        Case("list_issues", {"owner": owner, "repo": repo, "limit": 30}, out.IssueList),
        Case("list_pull_requests", {"owner": owner, "repo": repo, "limit": 10}, out.PullRequestList),
        Case("get_pr_diff_summary", {"owner": owner, "repo": repo, "number": meta["pr_number"]},
             out.PRDiffSummary),
        Case("get_rate_limit_status", {}, out.RateLimitStatus),
        Case("create_issue", {"owner": owner, "repo": repo, "title": "benchmark dry run"},
             out.IssueCreationPreview, "create_issue (dry_run)"),
    ]


@dataclass
class CaseStats:
    case: Case
    latencies_ms: list[float] = field(default_factory=list)
    calls: int = 0
    successes: int = 0
    input_valid: int = 0
    output_valid: int = 0
    raw_bytes: int = 0
    raw_tokens: int = 0
    pruned_bytes: int = 0
    pruned_tokens: int = 0
    failure_samples: list[str] = field(default_factory=list)


async def run_success_cases(
    cases: list[Case], transport: MeasuringTransport, rounds: int, count_tokens: Callable[[str], int],
    settings: dict[str, Any],
) -> list[CaseStats]:
    stats = [CaseStats(c) for c in cases]
    async with open_session(transport, **settings) as session:
        schemas = {t.name: Draft202012Validator(t.inputSchema) for t in (await session.list_tools()).tools}
        for round_no in range(rounds):
            for st in stats:
                transport.records.clear()
                started = time.perf_counter()
                result, data = await call(session, st.case.tool, **st.case.args)
                elapsed_ms = (time.perf_counter() - started) * 1000

                st.calls += 1
                st.latencies_ms.append(elapsed_ms)
                st.input_valid += schemas[st.case.tool].is_valid(st.case.args)
                ok = not result.isError
                st.successes += ok
                if ok:
                    try:
                        st.case.model.model_validate(data)
                        st.output_valid += 1
                    except Exception as exc:  # noqa: BLE001
                        st.failure_samples.append(f"output schema: {str(exc)[:120]}")
                else:
                    st.failure_samples.append(json.dumps(data)[:160])

                if round_no == 0 and ok:  # sizes are deterministic per call; measure once
                    text = result.content[0].text  # type: ignore[union-attr]
                    raw = [r for r in transport.records if not r.auxiliary]
                    st.raw_bytes = sum(r.size for r in raw)
                    st.raw_tokens = sum(count_tokens(r.text) for r in raw)
                    st.pruned_bytes = len(text.encode())
                    st.pruned_tokens = count_tokens(text)
    return stats


# --------------------------------------------------------------------------- error scenarios
@dataclass
class Scenario:
    name: str
    tool: str
    args: dict[str, Any]
    handler: Callable[[httpx.Request], httpx.Response]
    expect_code: str | None  # None => the call must SUCCEED (transparent recovery)
    expect_retryable: bool | None = None
    settings: dict[str, Any] = field(default_factory=dict)
    repeat: int = 1  # call the tool this many times; the LAST call is judged
    max_upstream_calls: int | None = None  # behavioural assertion on how many requests escaped
    retry_after_between: tuple[int, int] | None = None
    needs_detail: str | None = None  # key that must be present in error.details


def build_scenarios(fx: Fixtures) -> list[Scenario]:
    o, r = fx.meta["owner"], fx.meta["repo"]
    base = {"owner": o, "repo": r}
    now = int(time.time())

    def json_resp(status: int, body: Any, **headers: str) -> Callable[[httpx.Request], httpx.Response]:
        return lambda req: httpx.Response(status, json=body, headers=headers)

    def flaky_then_ok(req: httpx.Request, _state: dict[str, int] = {"n": 0}) -> httpx.Response:  # noqa: B006
        _state["n"] += 1
        return httpx.Response(503) if _state["n"] == 1 else fx.response(req)

    def secondary_then_ok(req: httpx.Request, _state: dict[str, int] = {"n": 0}) -> httpx.Response:  # noqa: B006
        _state["n"] += 1
        if _state["n"] == 1:
            return httpx.Response(403, json={"message": "You have exceeded a secondary rate limit"},
                                  headers={"retry-after": "1", "x-ratelimit-remaining": "40"})
        return fx.response(req)

    def timeout(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("simulated timeout")

    def post_422(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            return httpx.Response(422, json={"message": "Validation Failed", "errors": [
                {"resource": "Issue", "field": "labels", "code": "invalid"}]})
        return fx.response(req)

    exhausted = {"x-ratelimit-remaining": "0", "x-ratelimit-limit": "60", "x-ratelimit-reset": str(now + 3600)}
    fast = {"max_retries": 1}  # keep simulated-outage scenarios quick

    return [
        Scenario("404 not found (real recorded body)", "get_repo_overview", {"owner": o, "repo": "this-repo-does-not-exist-xyz"},
                 fx.response, "not_found", False),
        Scenario("401 bad credentials (real recorded body)", "get_repo_overview", base,
                 lambda req: httpx.Response(401, json=fx.body("error_401")), "authentication_failed", False,
                 settings={"github_token": "ghp_" + "x" * 36}),
        Scenario("403 permission denied", "list_issues", base,
                 json_resp(403, {"message": "Resource not accessible by integration"}, **{"x-ratelimit-remaining": "100"}),
                 "permission_denied", False),
        Scenario("403 primary rate limit (reset in 1h)", "list_issues", base,
                 json_resp(403, {"message": "API rate limit exceeded"}, **exhausted),
                 "rate_limited", True, retry_after_between=(3590, 3610)),
        Scenario("429 with Retry-After: 120", "list_pull_requests", base,
                 json_resp(429, {"message": "slow down"}, **{"retry-after": "120"}), "rate_limited", True,
                 retry_after_between=(120, 120)),
        Scenario("403 secondary limit, Retry-After: 90", "list_issues", base,
                 json_resp(403, {"message": "You have exceeded a secondary rate limit"},
                           **{"retry-after": "90", "x-ratelimit-remaining": "40"}),
                 "rate_limited", True, retry_after_between=(90, 90)),
        Scenario("exhausted quota: 2nd call must not hit network", "list_issues", base,
                 json_resp(403, {"message": "API rate limit exceeded"}, **exhausted),
                 "rate_limited", True, repeat=2, max_upstream_calls=1),
        Scenario("422 on issue creation (details preserved)", "create_issue",
                 {**base, "title": "x", "dry_run": False}, post_422, "validation_failed", False,
                 settings={"github_token": "t", "allow_writes": True}, needs_detail="field"),
        Scenario("500 after retries", "get_repo_overview", base, lambda req: httpx.Response(500),
                 "upstream_unavailable", True, settings=fast),
        Scenario("502 non-JSON HTML body", "get_repo_overview", base,
                 lambda req: httpx.Response(502, text="<html>Bad Gateway</html>"),
                 "upstream_unavailable", True, settings=fast),
        Scenario("network timeout", "get_repo_overview", base, timeout, "upstream_unavailable", True, settings=fast),
        Scenario("bad input: malformed owner", "get_repo_overview", {"owner": "bad owner!", "repo": r},
                 fx.response, "invalid_input", False, max_upstream_calls=0),
        Scenario("bad input: limit out of range", "list_issues", {**base, "limit": 9999},
                 fx.response, "invalid_input", False, max_upstream_calls=0),
        Scenario("bad input: path traversal", "get_file_contents", {**base, "path": "../../etc/passwd"},
                 fx.response, "invalid_input", False, max_upstream_calls=0),
        Scenario("write blocked: flag/token absent", "create_issue", {**base, "title": "x", "dry_run": False},
                 fx.response, "writes_disabled", False, max_upstream_calls=0),
        Scenario("recovers: 503 then 200 (transparent retry)", "get_repo_overview", base, flaky_then_ok, None,
                 settings=fast),
        Scenario("recovers: Retry-After 1s waited out", "list_issues", base, secondary_then_ok, None),
    ]


async def run_scenario(sc: Scenario) -> tuple[bool, str]:
    upstream = {"n": 0}

    def counting(req: httpx.Request) -> httpx.Response:
        upstream["n"] += 1
        return sc.handler(req)

    problems: list[str] = []
    async with open_session(httpx.MockTransport(counting), **sc.settings) as session:
        result, data = None, None
        for _ in range(sc.repeat):
            result, data = await call(session, sc.tool, **sc.args)

    assert result is not None
    if sc.expect_code is None:
        if result.isError:
            problems.append(f"expected success, got {json.dumps(data)[:100]}")
    else:
        err = data.get("error", {}) if isinstance(data, dict) else {}
        if not result.isError:
            problems.append("expected isError=true")
        if err.get("code") != sc.expect_code:
            problems.append(f"code {err.get('code')!r} != {sc.expect_code!r}")
        if sc.expect_retryable is not None and err.get("retryable") is not sc.expect_retryable:
            problems.append(f"retryable {err.get('retryable')!r} != {sc.expect_retryable!r}")
        if not err.get("hint"):
            problems.append("missing hint")
        if sc.retry_after_between and not (
            sc.retry_after_between[0] <= (err.get("retry_after_seconds") or -1) <= sc.retry_after_between[1]
        ):
            problems.append(f"retry_after_seconds {err.get('retry_after_seconds')} outside {sc.retry_after_between}")
        if sc.needs_detail and not any(sc.needs_detail in d for d in (err.get("details") or [])):
            problems.append(f"details missing '{sc.needs_detail}'")
        if result.structuredContent != data:
            problems.append("structuredContent differs from text content")
    if sc.max_upstream_calls is not None and upstream["n"] > sc.max_upstream_calls:
        problems.append(f"{upstream['n']} upstream calls (max {sc.max_upstream_calls})")
    return (not problems), "; ".join(problems)


# --------------------------------------------------------------------------- live helpers
async def live_quota_check(needed: int, token: str | None) -> tuple[bool, int, int]:
    headers = {"User-Agent": "github-mcp-server-benchmark"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    async with httpx.AsyncClient(base_url="https://api.github.com", headers=headers, timeout=15) as c:
        core = (await c.get("/rate_limit")).json()["resources"]["core"]
    return core["remaining"] >= needed, core["remaining"], core["reset"]


# --------------------------------------------------------------------------- reporting
def pct(a: float, b: float) -> str:
    return f"{100 * a / b:.1f}%" if b else "n/a"


def reduction(raw: int, pruned: int) -> float:
    return 100 * (1 - pruned / raw) if raw else 0.0


def print_report(r: dict[str, Any]) -> None:
    m = r["meta"]
    print(f"\n=== GitHub MCP server benchmark ({m['mode'].upper()} mode) ===")
    print(f"python {m['python']} | mcp {m['mcp']} | rounds={m['rounds']} | tokens: {m['token_method']}")
    print(f"data: {m['data_source']}\n")

    print("1) Success & schema validation")
    s = r["success"]
    print(f"   calls: {s['calls']}   tool success rate: {s['success_rate_pct']:.1f}%   "
          f"input-schema pass: {s['input_schema_pass_pct']:.1f}%   output-schema pass: {s['output_schema_pass_pct']:.1f}%\n")

    print(f"2) Latency ({m['latency_scope']})")
    print(f"   {'tool':<28}{'n':>5}{'avg ms':>10}{'p95 ms':>10}")
    for row in r["per_tool"]:
        print(f"   {row['name']:<28}{row['n']:>5}{row['avg_ms']:>10.2f}{row['p95_ms']:>10.2f}")
    a = r["latency"]
    print(f"   {'ALL TOOLS':<28}{a['n']:>5}{a['avg_ms']:>10.2f}{a['p95_ms']:>10.2f}\n")

    print("3) Payload / token reduction vs raw GitHub JSON (naive proxy baseline)")
    print(f"   {'tool':<28}{'raw B':>9}{'out B':>8}{'bytes↓':>9}{'raw tok':>9}{'out tok':>9}{'tokens↓':>9}")
    for row in r["per_tool"]:
        if not row["raw_bytes"]:
            continue
        tag = "" if row["counts_toward_total"] else "  (excluded from total)"
        print(f"   {row['name']:<28}{row['raw_bytes']:>9,}{row['pruned_bytes']:>8,}{row['bytes_reduction_pct']:>8.1f}%"
              f"{row['raw_tokens']:>9,}{row['pruned_tokens']:>9,}{row['token_reduction_pct']:>8.1f}%{tag}")
    t = r["reduction"]
    print(f"   TOTAL over {t['tools_counted']} data cases: {t['raw_bytes']:,} B -> {t['pruned_bytes']:,} B "
          f"({t['bytes_reduction_pct']:.1f}% smaller); {t['raw_tokens']:,} -> {t['pruned_tokens']:,} tokens "
          f"({t['token_reduction_pct']:.1f}% fewer)\n")

    print("4) Error handling (simulated failures)")
    e = r["errors"]
    for sc in e["scenarios"]:
        print(f"   [{'PASS' if sc['passed'] else 'FAIL'}] {sc['name']}" + (f"  -> {sc['detail']}" if sc["detail"] else ""))
    print(f"   accuracy: {e['passed']}/{e['total']} = {e['accuracy_pct']:.1f}%\n")


# --------------------------------------------------------------------------- main
async def main_async(args: argparse.Namespace) -> int:
    fx = Fixtures()
    count_tokens, token_method = make_token_counter()
    live = args.live
    token = (os.getenv("GITHUB_TOKEN") or "").strip() or None
    rounds = args.rounds or (3 if (live and not token) else 10 if live else 100)

    if live:
        needed = rounds * 12 + 5
        enough, remaining, reset = await live_quota_check(needed, token)
        if not enough:
            print(f"Live mode needs ~{needed} requests but only {remaining} remain "
                  f"(resets in {max(0, reset - int(time.time()))}s). Lower --rounds, set GITHUB_TOKEN, or wait.",
                  file=sys.stderr)
            return 2
        inner: httpx.AsyncBaseTransport = httpx.AsyncHTTPTransport()
        settings: dict[str, Any] = {"github_token": token}
        data_source = f"live api.github.com ({'authenticated' if token else 'unauthenticated'})"
        latency_scope = "end-to-end incl. real network time"
    else:
        inner = replay_transport(fx)
        settings = {}
        captured = time.strftime("%Y-%m-%d", time.gmtime(fx.meta["captured_at_unix"]))
        data_source = (f"real GitHub responses for {fx.meta['owner']}/{fx.meta['repo']} recorded {captured}, "
                       "replayed offline")
        latency_scope = "server + MCP protocol overhead only, NO network"

    transport = MeasuringTransport(inner)
    cases = build_cases(fx.meta)
    stats = await run_success_cases(cases, transport, rounds, count_tokens, settings)

    calls = sum(s.calls for s in stats)
    all_lat = [x for s in stats for x in s.latencies_ms]
    per_tool = []
    for s in stats:
        counts = s.case.tool in DATA_TOOLS
        per_tool.append({
            "name": s.case.name, "n": s.calls,
            "avg_ms": statistics.fmean(s.latencies_ms), "p95_ms": percentile(s.latencies_ms, 95),
            "success_rate_pct": 100 * s.successes / s.calls,
            "raw_bytes": s.raw_bytes, "pruned_bytes": s.pruned_bytes,
            "bytes_reduction_pct": reduction(s.raw_bytes, s.pruned_bytes),
            "raw_tokens": s.raw_tokens, "pruned_tokens": s.pruned_tokens,
            "token_reduction_pct": reduction(s.raw_tokens, s.pruned_tokens),
            "counts_toward_total": counts,
        })
    counted = [s for s in stats if s.case.tool in DATA_TOOLS and s.raw_bytes]
    totals = {
        "tools_counted": len(counted),
        "raw_bytes": sum(s.raw_bytes for s in counted), "pruned_bytes": sum(s.pruned_bytes for s in counted),
        "raw_tokens": sum(s.raw_tokens for s in counted), "pruned_tokens": sum(s.pruned_tokens for s in counted),
    }
    totals["bytes_reduction_pct"] = reduction(totals["raw_bytes"], totals["pruned_bytes"])
    totals["token_reduction_pct"] = reduction(totals["raw_tokens"], totals["pruned_tokens"])

    scenario_results = []
    for sc in build_scenarios(fx):
        passed, detail = await run_scenario(sc)
        scenario_results.append({"name": sc.name, "passed": passed, "detail": detail})
    n_pass = sum(x["passed"] for x in scenario_results)

    report = {
        "meta": {
            "mode": "live" if live else "replay", "rounds": rounds, "token_method": token_method,
            "data_source": data_source, "latency_scope": latency_scope,
            "python": platform.python_version(), "mcp": version("mcp"), "httpx": version("httpx"),
            "platform": platform.platform(), "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "command": "python scripts/benchmark.py" + (" --live" if live else "") + (f" --rounds {args.rounds}" if args.rounds else ""),
        },
        "success": {
            "calls": calls,
            "success_rate_pct": 100 * sum(s.successes for s in stats) / calls,
            "input_schema_pass_pct": 100 * sum(s.input_valid for s in stats) / calls,
            "output_schema_pass_pct": 100 * sum(s.output_valid for s in stats) / calls,
            "failures": [f for s in stats for f in s.failure_samples][:10],
        },
        "latency": {"n": len(all_lat), "avg_ms": statistics.fmean(all_lat), "p95_ms": percentile(all_lat, 95)},
        "per_tool": per_tool,
        "reduction": totals,
        "errors": {"total": len(scenario_results), "passed": n_pass,
                   "accuracy_pct": 100 * n_pass / len(scenario_results), "scenarios": scenario_results},
    }
    print_report(report)
    out_path = Path(args.output) if args.output else RESULTS_FILE
    if not live or args.output:
        out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"wrote {out_path}")
    else:
        live_path = ROOT / "benchmark_results_live.json"
        live_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"wrote {live_path}")
    return 0 if (report["success"]["success_rate_pct"] == 100 and n_pass == len(scenario_results)) else 1


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live", action="store_true", help="hit the real GitHub API instead of replaying fixtures")
    parser.add_argument("--rounds", type=int, default=0, help="repetitions of every case (default: 100 replay, 10 live w/ token, 3 live w/o)")
    parser.add_argument("--output", help="results JSON path (default: benchmark_results.json / benchmark_results_live.json)")
    sys.exit(asyncio.run(main_async(parser.parse_args())))


if __name__ == "__main__":
    main()
# github-mcp-server

A production-grade **Model Context Protocol (MCP) server for GitHub**, built in Python with the official `mcp` SDK (`FastMCP`). It is designed around one idea: **an LLM is a different kind of API client**, so tools are atomic, schemas are self-explaining, responses are pruned to save tokens, and every error tells the model what to do next.

Cost: **$0**. Runs locally over `stdio`, uses the free GitHub REST API, no hosted infrastructure.

---

## 1. What You Built

**Problem.** Pointing an LLM at the raw GitHub API wastes context (a single repo object is ~7 KB of URL templates and IDs), fails opaquely on rate limits, and risks accidental writes. This server sits in between: it validates inputs, prunes outputs, translates errors into recoverable, structured messages, and gates every write.

**Key capabilities**

- **8 tools, 3 resources, 3 prompts** over MCP (`stdio`; Streamable HTTP is an optional, experimental flag).
- **Async GitHub client** (`httpx`) with timeouts, exponential backoff + jitter, `Link`-header pagination, and per-bucket rate-limit tracking (`X-RateLimit-*`). Once quota is known to be exhausted, it stops sending requests.
- **Structured errors** (`isError: true` + JSON with `code`, `retryable`, `hint`, `retry_after_seconds`) for 401 / 403 / 404 / 422 / 429 / 5xx / timeouts.
- **Response pruning** by whitelist: roughly 95% smaller payloads on real data (see Results).
- **Safety:** read tools can only issue `GET` (method allow-list). `create_issue` defaults to `dry_run=true`, and a real write needs *both* `GITHUB_ALLOW_WRITES=true` and a token. Write requests are never auto-retried (a timeout could mean it succeeded).
- **Logs go to `stderr` only** (stdout is the JSON-RPC channel) and tokens are redacted.

**Tool catalog**

| Tool | Type | Purpose |
|---|---|---|
| `search_repositories` | read | Search repos by keywords, language, min stars, sort |
| `get_repo_overview` | read | One-call snapshot: topics, language mix, stars/forks, license, open issues / PRs |
| `get_file_contents` | read | File text or directory listing at a ref; truncation flagged, binaries refused |
| `list_issues` | read | Filter by state / labels / assignee; PRs excluded |
| `list_pull_requests` | read | Triage view: draft state, reviewers, auto-merge, age |
| `get_pr_diff_summary` | read | Per-file +/-, exact totals, mergeable state, heuristic risk notes (patches opt-in) |
| `get_rate_limit_status` | read | Remaining quota + reset time (free to call) |
| `create_issue` | **write** | `dry_run=true` by default; real creation is double-gated |

**Resources:** `github://repo/{owner}/{repo}/readme`, `github://repo/{owner}/{repo}/tree`, `github://rate-limit`
**Prompts:** `triage_pull_requests`, `onboard_to_repo`, `draft_bug_report`

**Quickstart**

macOS / Linux:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,bench]"
cp .env.example .env            # add GITHUB_TOKEN (optional; raises the limit from 60 to 5,000 requests/hour)
python -m github_mcp            # starts the stdio server (waits silently for a client; Ctrl+C to stop)
```

Windows (PowerShell):

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1      # if blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
pip install -e ".[dev,bench]"
Copy-Item .env.example .env     # add GITHUB_TOKEN (optional)
python -m github_mcp
```

Requires Python 3.11+. Tested on Python 3.12 (Linux) and 3.14 (Windows).

> Pinned to `mcp>=1.10,<2`: the 2.x SDK renamed `FastMCP` to `MCPServer`. See [DECISIONS.md](DECISIONS.md).

### Connect a client

> The server was verified with an in-memory MCP client and a raw stdio subprocess (stdout contained only valid JSON-RPC). The three client configs below follow each client's documented format but have **not been verified inside those clients**. Use the absolute path to your venv's Python (Windows: `...\.venv\Scripts\python.exe`, with doubled backslashes in JSON).

**MCP Inspector** (needs Node.js):

```bash
npx @modelcontextprotocol/inspector python -m github_mcp
```

**VS Code** (`.vscode/mcp.json`):

```json
{
  "servers": {
    "github": {
      "type": "stdio",
      "command": "/absolute/path/to/.venv/bin/python",
      "args": ["-m", "github_mcp"],
      "env": { "GITHUB_TOKEN": "ghp_your_token_here" }
    }
  }
}
```

**Claude Desktop** (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "github": {
      "command": "/absolute/path/to/.venv/bin/python",
      "args": ["-m", "github_mcp"],
      "env": { "GITHUB_TOKEN": "ghp_your_token_here" }
    }
  }
}
```

---

## 2. Architecture Diagram

```mermaid
flowchart LR
    C["MCP Client<br/>(VS Code / Claude / Inspector)"]
    subgraph S["MCP Server (FastMCP, stdio)"]
        direction TB
        M["Tools · Resources · Prompts"]
        V["Validation & Pruning Layer<br/>Pydantic inputs → whitelist pruners → compact outputs"]
        G["Async GitHub Client<br/>Rate-limit tracker · Retry/backoff · Pagination"]
        M --> V --> G
    end
    A["GitHub REST API"]
    C -- "JSON-RPC over stdio" --> M
    G -- "HTTPS (httpx)" --> A
    A -. "pruned JSON / structured errors" .-> C
```

Dependencies point one way: `tools → pruners/models → client`. The `client/` package has no MCP imports.

---

## 3. Results with Actual Numbers

Produced by `scripts/benchmark.py` in **replay mode**: real GitHub responses recorded from `modelcontextprotocol/python-sdk` on 2026-12-11, replayed offline through the full MCP protocol (in-process). **100 rounds × 9 cases = 900 tool calls.** Environment: Python 3.14.6, `mcp` 1.30.0, Windows. Token counts use `tiktoken` `cl100k_base` (exact).

| Metric | Result |
|---|---|
| Tool call success rate | **100%** (900/900) |
| Input-schema validation pass rate | **100%** |
| Output-schema validation pass rate | **100%** |
| Avg latency (no network) | **9.11 ms** |
| P95 latency (no network) | **14.34 ms** |
| Error-handling accuracy (17 simulated scenarios) | **100%** (17/17) |
| Payload reduction vs raw GitHub JSON (7 data cases) | **94.9%** (520,516 → 26,794 bytes) |
| Token reduction (exact) | **94.5%** (138,980 → 7,684 tokens) |

Per tool, bytes reduced: `list_pull_requests` 98.2% · `get_pr_diff_summary` 97.5% · `list_issues` 95.1% · `get_file_contents` (directory) 91.9% · `get_repo_overview` 91.2% · `search_repositories` 89.5% · `get_file_contents` (single file) **31.9% bytes, 71.7% tokens**.

**What the numbers do and don't mean**

- **Latency is server + MCP protocol overhead only, with no network time.** It measures an in-process call through the full MCP stack against replayed responses. Real-network latency is measured with `--live`, which has **not been run for this table**. Do not read the figures above as end-to-end latency.
- The "raw" baseline is the GitHub response(s) a naive proxy would forward. Internal helper requests (e.g. the single-item fetch used only to count PRs) are excluded so savings are not inflated.
- Part of the `list_issues` saving comes from dropping pull requests, which GitHub mixes into that endpoint.
- A single-file read saves little in bytes (31.9%), because only base64 overhead is removed, but saves 71.7% of tokens, since base64 text tokenizes poorly.
- Latency varies by machine and Python version. Re-run on your hardware before quoting it.

**Reproduce**

```bash
# 1. Record real fixtures (once; needs ~22 requests. Set GITHUB_TOKEN to avoid the 60/hour limit)
python scripts/capture_fixtures.py

# 2. Tests (121)
pytest

# 3. Benchmark (replay mode, writes
# github-mcp-server

A production-grade **Model Context Protocol (MCP) server for GitHub**, built in Python with the official `mcp` SDK (`FastMCP`). It lets AI assistants such as GitHub Copilot and Claude read repositories, issues and pull requests through compact, validated tools, with clear errors and a safe path for writes.

Cost: **$0**. Runs locally over `stdio`, uses the free GitHub REST API, and needs no hosted infrastructure.

---

## 1. What I Built

I built this server to solve a specific problem: pointing an LLM at the raw GitHub API wastes context (a single repository object is about 7 KB of URL templates and IDs), fails opaquely on rate limits, and risks accidental writes. My server sits in between. It validates inputs, prunes outputs, translates errors into messages the model can act on, and gates every write.

**Key capabilities I implemented**

- **8 tools, 3 resources and 3 prompts** over MCP, using `stdio` as the transport. I also added Streamable HTTP as an optional, experimental flag.
- **An async GitHub client** built on `httpx`, with timeouts, exponential backoff with jitter, `Link`-header pagination, and per-bucket rate-limit tracking (`X-RateLimit-*`). Once it knows the quota is exhausted, it stops sending requests.
- **Structured errors**: `isError: true` plus JSON containing `code`, `retryable`, `hint` and `retry_after_seconds`, covering 401, 403, 404, 422, 429, 5xx and timeouts.
- **Response pruning by whitelist**, which cuts payloads by roughly 95% on real data (see Results).
- **Safety controls.** Read tools can only issue `GET`, enforced by a method allow-list. `create_issue` defaults to `dry_run=true`, and a real write requires both `GITHUB_ALLOW_WRITES=true` and a token. I never auto-retry writes, because a timeout could mean the write succeeded.
- **Logging to `stderr` only**, since stdout carries the JSON-RPC channel, with tokens redacted from logs.

**Tool catalog**

| Tool | Type | Purpose |
|---|---|---|
| `search_repositories` | read | Search repos by keywords, language, minimum stars and sort order |
| `get_repo_overview` | read | One-call snapshot: topics, language mix, stars and forks, license, open issues and PRs |
| `get_file_contents` | read | File text or directory listing at a ref; truncation flagged, binaries refused |
| `list_issues` | read | Filter by state, labels or assignee; pull requests excluded |
| `list_pull_requests` | read | Triage view: draft state, reviewers, auto-merge, age |
| `get_pr_diff_summary` | read | Per-file +/-, exact totals, mergeable state, heuristic risk notes (patches opt-in) |
| `get_rate_limit_status` | read | Remaining quota and reset time (free to call) |
| `create_issue` | **write** | `dry_run=true` by default; real creation is double-gated |

**Resources:** `github://repo/{owner}/{repo}/readme`, `github://repo/{owner}/{repo}/tree`, `github://rate-limit`

**Prompts:** `triage_pull_requests`, `onboard_to_repo`, `draft_bug_report`

---

## 2. What It's Used For

MCP is an open standard that lets AI applications call external tools in a consistent way. This server exposes GitHub as those tools.

- **Inside an AI coding assistant.** In VS Code, Copilot in Agent mode starts the server and answers questions such as "what are the open issues in this repo?" with live data. The same configuration works in Claude Desktop.
- **Repository triage and onboarding.** The prompts rank open pull requests by review urgency, write a "start here" guide for an unfamiliar repository, and draft bug reports that are previewed before anything is filed.
- **A worked example** of a production-style MCP server: validated inputs, compact outputs, structured errors, rate-limit handling and a gated write path.
- **Learning and portfolio use**, covering async Python, API integration, testing against recorded real data, and reproducible benchmarking.

It is a **local, single-user tool**. It doesn't share one token across a team, has no central logging, and its HTTP transport has no authentication, so it should only be bound to localhost. These trade-offs are documented in [DECISIONS.md](DECISIONS.md).

---

## 3. Quickstart

### Windows (PowerShell)

```powershell
cd github-mcp-server
python -m venv .venv
.venv\Scripts\Activate.ps1        # if blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
pip install -e ".[dev,bench]"
Copy-Item .env.example .env       # then add your token after GITHUB_TOKEN= (optional)
python -m github_mcp              # starts the stdio server; it waits for a client. Ctrl+C to stop
```

### macOS / Linux

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,bench]"
cp .env.example .env              # add GITHUB_TOKEN (optional)
python -m github_mcp
```

Requires **Python 3.11+**. Tested on Python 3.12 (Linux) and 3.14 (Windows).

**Token:** without `GITHUB_TOKEN` you get 60 requests per hour on public data. With a free fine-grained token you get 5,000 per hour. Never commit `.env`; `.gitignore` already excludes it.

> The package is pinned to `mcp>=1.10,<2`, because the 2.x SDK renamed `FastMCP` to `MCPServer`. See [DECISIONS.md](DECISIONS.md).

---

## 4. Use It from an AI Client

### VS Code with GitHub Copilot (Agent mode)

The repository includes a workspace configuration at `.vscode/mcp.json`:

```json
{
  "servers": {
    "github": {
      "type": "stdio",
      "command": "${workspaceFolder}/.venv/Scripts/python.exe",
      "args": ["-m", "github_mcp"],
      "envFile": "${workspaceFolder}/.env"
    }
  }
}
```

On macOS or Linux, change `command` to `${workspaceFolder}/.venv/bin/python`.

1. Open the `github-mcp-server` folder in VS Code and make sure the virtual environment and `.env` exist.
2. Open `.vscode/mcp.json` and click **Start** above `"github"`. It should show **Running**.
3. Open Copilot Chat, set the mode to **Agent**, and enable the `github` tools.
4. Ask: `Give me an overview of modelcontextprotocol/python-sdk`

The token is read from `.env`, so it never appears in the config file.

### Claude Desktop

Add this to `claude_desktop_config.json`, using the full path to your venv's Python (on Windows, double the backslashes):

```json
{
  "mcpServers": {
    "github": {
      "command": "C:\\path\\to\\github-mcp-server\\.venv\\Scripts\\python.exe",
      "args": ["-m", "github_mcp"],
      "env": { "GITHUB_TOKEN": "ghp_your_token_here" }
    }
  }
}
```

### MCP Inspector (no AI needed)

Good for calling each tool directly. Requires Node.js.

```powershell
npx @modelcontextprotocol/inspector .venv\Scripts\python.exe -m github_mcp
```

> The configurations above follow each client's documented format. I verified the server itself with an in-memory MCP client and a raw stdio subprocess (stdout carried only valid JSON-RPC). I have not verified the client configurations inside every client, so report any differences you find.

---

## 5. Architecture

```mermaid
flowchart LR
    C["MCP Client<br/>VS Code, Claude, Inspector"]
    M["MCP Server<br/>Tools, Resources, Prompts"]
    V["Validation and Pruning Layer<br/>Pydantic inputs, whitelist pruners"]
    G["Async GitHub Client<br/>Rate-limit tracker, Retry, Pagination"]
    A["GitHub REST API"]
    C -->|JSON-RPC over stdio| M
    M --> V
    V --> G
    G -->|HTTPS httpx| A
    A -.->|pruned JSON or structured errors| C
```

Dependencies point one way: `tools → pruners/models → client`. The `client/` package has no MCP imports, so it can be tested and reused on its own.

---

## 6. Results

Produced by `scripts/benchmark.py` in **replay mode**: real GitHub responses recorded from `modelcontextprotocol/python-sdk` on 2026-12-11, replayed offline through the full MCP protocol. **100 rounds × 9 cases = 900 tool calls.** Environment: Python 3.14.6, `mcp` 1.30.0, Windows. Token counts use `tiktoken` `cl100k_base` (exact).

| Metric | Result |
|---|---|
| Tool call success rate | **100%** (900/900) |
| Input-schema validation pass rate | **100%** |
| Output-schema validation pass rate | **100%** |
| Avg latency (no network) | **7–9 ms** across runs |
| P95 latency (no network) | **10–14 ms** across runs |
| Error-handling accuracy (17 simulated scenarios) | **100%** (17/17) |
| Payload reduction vs raw GitHub JSON (7 data cases) | **94.9%** (520,516 → 26,794 bytes) |
| Token reduction (exact) | **94.5%** (138,980 → 7,684 tokens) |

Per tool, bytes reduced: `list_pull_requests` 98.2% · `get_pr_diff_summary` 97.5% · `list_issues` 95.1% · `get_file_contents` (directory) 91.9% · `get_repo_overview` 91.2% · `search_repositories` 89.5% · `get_file_contents` (single file) **31.9% bytes, 71.7% tokens**.

**What the numbers do and don't mean**

- **Latency is server and MCP protocol overhead only, with no network time.** It measures in-process calls through the full MCP stack against replayed responses. It is not end-to-end latency. Real-network latency is measured with `--live`, which has **not been run for this table**.
- The "raw" baseline is what a naive proxy would forward. Internal helper requests (such as the single-item fetch used only to count PRs) are excluded, so savings are not inflated.
- Part of the `list_issues` saving comes from dropping pull requests, which GitHub mixes into that endpoint.
- A single-file read saves little in bytes because only base64 overhead is removed, but saves 71.7% of tokens because base64 tokenizes poorly.
- Latency varies by machine and Python version. Re-run on your hardware before quoting it.

---

## 7. Verification

Every claim in this README can be reproduced from the repository:

| Check | Command | Expected result |
|---|---|---|
| Unit and integration tests | `pytest` | 121 passed |
| Lint | `ruff check src tests scripts` | All checks passed |
| Type checking | `mypy src` | No issues (strict mode) |
| Error-handling scenarios | `python scripts/benchmark.py` | 17/17 pass |
| Real GitHub data | `python scripts/capture_fixtures.py` | Records the fixtures used by the tests |

The tests replay real responses recorded from `modelcontextprotocol/python-sdk` rather than hand-written mocks, so they exercise the payload shapes GitHub actually returns. The test suite does not cover live GitHub behaviour; `scripts/benchmark.py --live` measures that separately.

---

## 8. Reproduce

```bash
# 1. Record real fixtures (once; about 22 requests. Set GITHUB_TOKEN to avoid the 60/hour limit)
python scripts/capture_fixtures.py

# 2. Tests (121)
pytest

# 3. Benchmark (replay mode, writes benchmark_results.json)
python scripts/benchmark.py

# 4. Real network numbers (writes benchmark_results_live.json)
GITHUB_TOKEN=ghp_... python scripts/benchmark.py --live
```

PowerShell for step 4: `$env:GITHUB_TOKEN="ghp_..."; python scripts/benchmark.py --live`

Quality gates: `ruff check src tests scripts` and `mypy src` (strict).

---

## 9. Project Structure

```
github-mcp-server/
├── .vscode/mcp.json          VS Code Copilot configuration
├── src/github_mcp/
│   ├── client/               Async GitHub client (no MCP imports)
│   ├── models/               Pydantic input and output schemas
│   ├── pruners/              Raw GitHub JSON to compact models
│   ├── tools/                MCP tool functions
│   ├── server.py             FastMCP assembly and lifecycle
│   ├── resources.py          github:// resources
│   └── prompts.py            Reusable workflow prompts
├── tests/                    121 tests, replaying recorded fixtures
├── scripts/
│   ├── capture_fixtures.py   Records real GitHub responses
│   └── benchmark.py          Reproducible metrics
├── DECISIONS.md              Engineering decisions and trade-offs
└── pyproject.toml
```

---

## 10. Engineering Decisions

Full reasoning, alternatives and trade-offs: **[DECISIONS.md](DECISIONS.md)**

1. **Direct async `httpx` + REST** instead of `PyGithub` or GraphQL.
2. **`stdio` transport** instead of a remote hosted server. Streamable HTTP is an optional, unauthenticated, localhost-only extension.
3. **Aggressive whitelist pruning** instead of passing raw GitHub payloads to the LLM.

---

## License

MIT
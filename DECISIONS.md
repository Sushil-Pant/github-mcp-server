# Engineering Decisions

Three decisions that shaped this project: the choice, the reason, and what it costs.

---

## 1. Direct async `httpx` + GitHub REST vs. `PyGithub` or GraphQL

**Choice.** A small purpose-built async client (`client/github_client.py`) over `httpx`, calling the REST API directly.

**Why**

- **Rate-limit control needs the raw headers.** The client reads `X-RateLimit-Remaining/Reset/Resource` on every response, tracks the `core` and `search` buckets separately, and skips requests it knows will be rejected. It also distinguishes primary from secondary limits via `Retry-After`. Wrapper libraries tend to hide this behind their own abstractions.
- **MCP is async.** The server runs on an event loop. `PyGithub` is synchronous, so using it would mean pushing every call onto threads, which loses control over per-request timeouts and cancellation.
- **Retry policy must differ by method.** GETs retry with backoff + jitter; POSTs never auto-retry on timeout, because the write may have succeeded and a retry could create a duplicate issue. That rule is easy to enforce in code we own.
- **Graceful public fallback.** The GitHub GraphQL API requires authentication. REST works unauthenticated (60 requests/hour), which is what lets the server be useful with zero setup.
- **Tiny dependency surface.** `httpx` + `pydantic` and nothing else.

**Trade-offs**

- We own the plumbing: pagination, retries, error translation (about 300 lines plus tests that a library would have given us). Mitigation: the client is isolated, MCP-free, and covered by dedicated tests.
- GraphQL could fetch exactly the fields needed in one round trip, and some tools here make 2-3 REST calls (e.g. `get_repo_overview`). We accept the extra requests; the pruning layer, not the query language, is what controls output size.
- We only cover the endpoints we need. A library covers far more of the API surface.

---

## 2. `stdio` transport (optional Streamable HTTP) vs. a remote hosted server

**Choice.** Default to `stdio`: the client launches the server as a local subprocess. A `--transport http` flag exists as an experimental extension, bound to `127.0.0.1` by default.

**Why**

- **$0 and zero ops.** No hosting, domain, TLS, or uptime to maintain.
- **The token never leaves the machine.** It lives in the user's own `.env` or client config and is only sent to GitHub. A hosted server would need to store or proxy credentials for every user.
- **No network attack surface.** There is no listening port to authenticate, rate-limit, or harden.
- **Broad client support.** VS Code, Claude Desktop and MCP Inspector all spawn stdio servers.

**Trade-offs**

- **One user per process.** No sharing across a team, and no central audit log or quota pooling.
- **stdout discipline.** In stdio, stdout *is* the protocol. A stray `print()` corrupts the stream, so logging is bound to `stderr` explicitly and tested (a test asserts stdout stays empty and tokens are redacted).
- **The HTTP flag is not production-ready.** It has **no authentication**, so anyone who can reach the port can use the configured token. It warns loudly and defaults to localhost. A real remote deployment would need OAuth or a per-user token model, which is deliberately out of scope.

---

## 3. Aggressive JSON pruning vs. passing raw GitHub payloads to the LLM

**Choice.** Every tool maps GitHub JSON through a **whitelist** pruner into a compact Pydantic model, then serialises it as minified JSON with `None` and empty containers dropped.

**Why**

- **Tokens are the scarce resource.** Raw GitHub objects are dominated by fields an LLM cannot use: dozens of `*_url` templates, `node_id`s, avatar URLs, nested owner objects. In the benchmark (real recorded payloads) pruning cut payload size by about **94.9%** over seven data cases.
- **Whitelist, not blacklist.** Only named fields survive, so new fields GitHub adds later can never silently inflate responses.
- **Better signal, not just less.** Pruning also computes what the raw API doesn't give: open issues *excluding* PRs, language percentages, PR age in days, and heuristic risk notes. It also makes truncation explicit (`truncated: true`) instead of silent.
- **A stable contract.** Output models are validated on every call, so the shape the LLM sees does not drift with GitHub's.

**Trade-offs**

- **Information loss.** If the model needs a field we dropped, it can't get it. Mitigations: opt-in switches for the expensive-but-useful parts (`include_body`, `include_patches`), and `has_more` / `truncated` flags so the model knows when to narrow a query.
- **Maintenance.** Each pruner is a mapping we maintain against GitHub's schema. It is covered by tests against real recorded payloads.
- **Heuristics can be wrong.** `risk_notes` (e.g. "source changed, no tests touched") are prompts for a human look, not verdicts, and are worded that way.
- **Gains are uneven.** Lists shrink 90-98%, but a single-file read only shrinks about 32% (base64 overhead is all that can be removed). We report that number rather than hiding it.

---

## Addendum: smaller decisions worth recording

- **`mcp>=1.10,<2`.** The 2.x SDK removed `mcp.server.fastmcp` (renamed `MCPServer`). We target `FastMCP` and pin accordingly; migrating is a contained change in `server.py`, `tools/_common.py`, `resources.py` and `prompts.py`.
- **Tools return `CallToolResult` directly.** That gives compact (non-indented) JSON text and `isError: true` on failures. The cost is that tools publish no `outputSchema`; output shape is enforced server-side by the Pydantic models instead.
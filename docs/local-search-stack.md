# Local search and page retrieval

[Project](../README.md) · [Runtime](runtime.md) · [简体中文](local-search-stack.zh-CN.md)

Search is optional. The repository includes integration code and configuration. Install the provider projects and browsers separately. Review their licenses, resource requirements and network access first. No service keys are preconfigured.

## Suggested loopback ports

| Service | Endpoint | Purpose |
| --- | --- | --- |
| SearXNG | `http://127.0.0.1:8889` | Browser search and aggregated JSON results. Configurable engines include DuckDuckGo, Bing, Google, Brave, Sogou and Baidu. |
| web-search-fast | `http://127.0.0.1:8897` | Camoufox search. The gateway uses the authenticated `/search` endpoint. |
| web-search-mcp adapter | `http://127.0.0.1:8898` | Its upstream SearchEngine and EnhancedContentExtractor handle Bing and Brave browser search and static content extraction. |
| Firecrawl | `http://127.0.0.1:3002` | Self-hosted `/v2/scrape` for page content and Markdown. |
| Hive search MCP | `http://127.0.0.1:8899/mcp` | Private bearer authentication for `search`, `read_page`, `source_status` and `probe_engine`. |

DuckDuckGo and other engines maintain remote indexes. The local services send requests to them. An enabled engine can still reject a query or return no useful result.

The suggested deployment runs SearXNG, Firecrawl and their Redis, RabbitMQ, PostgreSQL and Playwright dependencies in Docker. The two browser helpers and MCP gateway run as separate local processes. Bind published ports only to `127.0.0.1`. Keep database and queue ports internal.

## How workers retrieve evidence

```mermaid
flowchart LR
  W[Worker with a grant] --> S[web.search]
  S --> M[Structured MCP route]
  M --> X[SearXNG]
  X -->|No usable results| F[web-search-fast]
  F -->|No usable results| B[web-search-mcp]
  B -->|Failure| L[Built-in search]
  W --> R[web.read]
  R --> C[Local Firecrawl]
  C -->|Failure| E[Static extraction]
  E -->|Failure| H[Built-in HTTP reader]
  M --> A[Stored receipt and short summary]
```

The user's MCP record holds the route. A typical `retrieval` value looks like this.

```json
{"search_tool":"search","read_tool":"read_page","priority":10}
```

Edit the connection in MCP settings, enable retrieval, save and select **Test and discover**. Lower priority numbers are tried first. The server must return MCP `structuredContent`. A JSON string in a text block is insufficient. Search returns `results` with `title`, `url` and `snippet`. Page reading returns a public `url` and the full `content`. The local route handles pagination.

Every call checks the web grant, specific MCP tool alias, enabled connection, execution mode, worker phase, private network grant and the scope of the task and its ancestors. Private connections stay with their owner. Include the necessary search and read tools when creating a new grant.

Retrieval filters by domain and relevance, removes duplicates and resolves standard Bing, Google and DuckDuckGo redirects to the source. Receipts retain the provider and `attempts`. Model summaries are limited to 3,000 bytes. Failures, empty pages and CAPTCHA challenges cannot substantiate a claim. Check an article's publication date separately from indexing and access times.

## Prepare the dependencies

Use [the version inventory](../integrations/search/versions.json) and [Compose files](../integrations/search/) to check the required revisions and services. The scripts expect provider checkouts in `.hive/integrations/` under `web-search-fast`, `web-search-mcp` and `firecrawl`.

- In web-search-fast, run `uv sync --no-dev` and install the matching Camoufox browser. Verify any manually downloaded binary against the provider's checksums.
- In web-search-mcp, run `npm ci --ignore-scripts`, `npm run build` and `npx playwright install chromium firefox`.
- Prepare the Docker services and images first. The startup script assumes an existing Firecrawl image. Use lightweight mode to omit it.

## Start and verify

Run from the repository root with the existing virtual environment. The standalone scripts default to `.hive/local`. Quick start uses `.hive`. For a fresh quick-start instance, pass the same data directory consistently as shown here. If you already use another directory, keep the previously configured value.

```powershell
.\scripts\search-stack.ps1 -Action Status -DataDir .hive
.\scripts\search-stack.ps1 -Action Start -DataDir .hive
# Or start without Firecrawl
.\scripts\search-stack.ps1 -Action Start -Lightweight -DataDir .hive
```

Replace `USER_ID` and `GRANT_ID` with local identifiers. Registration updates that grant with the service's search and read tools and permission to connect to the private service. It leaves token budgets, usage and task state intact.

```powershell
.\.venv\Scripts\python.exe scripts\search_stack.py register --owner USER_ID --grant GRANT_ID
.\scripts\search-stack.ps1 -Action Test -Owner USER_ID -DataDir .hive
.\scripts\search-stack.ps1 -Action Stop -DataDir .hive
```

The start action runs `scripts/search_stack.py configure --data-dir .hive` and starts the helpers. For manual management with the Docker services already available, run the configure command with the project interpreter, then `scripts/search_stack.py start`. The test exercises actual search and reading without a model. It creates a temporary grant and leased task, then revokes the grant and cancels the task. Receipts remain available for review. A successful retrieval check does not test model behavior or task acceptance.

Configuration, PIDs and logs live under `.hive/integrations/search-stack/`. Hive SecretVault encrypts the MCP, browser adapter and internal API secrets. The SearXNG signing key lives in a local ignored `.env` file. Stop preserves container volumes. Container restart policies cover only those containers. Use a script or service manager to start the Python and Node helpers.

## Upstream references

[SearXNG containers](https://docs.searxng.org/admin/installation-docker.html) · [SearXNG output settings](https://docs.searxng.org/admin/settings/settings_search.html) · [Firecrawl self-hosting](https://docs.firecrawl.dev/contributing/self-host) · [web-search-fast](https://github.com/uk0/web-search-fast) · [web-search-mcp](https://github.com/mrkrsl/web-search-mcp)

Provider licenses and notices remain in the respective source trees.

# GUI-Less Bing Search

An unofficial tool for accessing Bing search results in environments **without a graphical user interface**, built for personal study and research on headless information retrieval.

In many server, container, or embedded environments there is no desktop or browser available, yet users still need to look up information on the web. This tool wraps Qt6 WebEngine (PySide6) as a headless Chromium engine and exposes a minimal HTTP API so that users can query Bing via `curl` or similar command-line utilities.

Because no result links are fed back to Bing, the tool does not leak which results the user actually visited, offering a degree of privacy protection compared to using a regular browser.

**Automatic pagination:** when the requested `count` exceeds one SERP page of the selected vertical (web ~10, images ~35, videos ~25, news ~10), the engine automatically follows Bing's own next-page links (carrying the native `FORM`/`FPIG` request-signature parameters) and falls back to `first=` offsets when the first SERP renders no pager. Deduplicated results are aggregated across pages until `count` is satisfied, Bing runs out of results, or the per-vertical page cap (pages needed + 2, hard cap 24) is reached. Cross-page deduplication guarantees no repeated links in the response.

**Disclaimer:** This tool is an independent, unofficial project created for educational purposes, personal accessibility, and academic research on headless information retrieval. It acts as a local browser wrapper to facilitate personal workflows and interoperability. It is not intended for bulk scraping, commercial use, or bypassing of any official APIs. Users are encouraged to respect fair use principles and the terms of service of the websites they access.

## Dependencies

- `python>=3.10.0`
- `pyside6`
- `qt6-webengine`

## Installation on Arch Linux

This package is available on the [AUR](https://aur.archlinux.org/packages/guiless-bing-search). You can install it with an AUR helper such as `paru` or `yay`:

```bash
paru -S guiless-bing-search
# or
yay -S guiless-bing-search
```

After installation, you can edit the configuration file (optional) and then enable the service:

```bash
sudo systemctl enable --now guiless-bing-search
```

The service listens on `127.0.0.1:8765` by default. You can then query it via `curl` as shown in [Usage Examples](#usage-examples).

## Quick Start

```bash
# Start the service (headless, no display needed)
python guiless_bing_search.py

# Custom profile directory
python guiless_bing_search.py --profile-dir /path/to/profile
```

## Docker

A prebuilt amd64 image is published via GitHub CI:

```bash
docker run -d -p 8765:8765 -v $PWD/data:/data ghcr.io/cshdotcom/guiless-bing-search:latest
```

Full deployment guide (Chinese): [docs/DEPLOYMENT.zh-CN.md](docs/DEPLOYMENT.zh-CN.md) — Docker / docker compose / systemd, environment variables, mainland-China network notes, reverse proxy and FAQ.

## Usage Examples

Once the service is running, search Bing from the command line:

```bash
# Health check
curl http://localhost:8765/health

# Simple search
curl -s -X POST http://localhost:8765/search \
    -H "Content-Type: application/json" \
    -d '{"query": "Python tutorial"}' | python -m json.tool

# Limit the number of results
curl -s -X POST http://localhost:8765/search \
    -H "Content-Type: application/json" \
    -d '{"query": "Linux kernel", "count": 3}' | python -m json.tool

# Images (returns image + thumbnail URLs, host page link)
curl -s -X POST http://localhost:8765/search \
    -H "Content-Type: application/json" \
    -d '{"query": "red panda", "type": "images", "count": 20}' | python -m json.tool

# Videos (duration + channel)
curl -s -X POST http://localhost:8765/search \
    -H "Content-Type: application/json" \
    -d '{"query": "rise of rust", "type": "videos", "count": 15}' | python -m json.tool

# News (source + date)
curl -s -X POST http://localhost:8765/search \
    -H "Content-Type: application/json" \
    -d '{"query": "AI chip", "type": "news", "count": 10}' | python -m json.tool

# All four verticals in one call
curl -s -X POST http://localhost:8765/search \
    -H "Content-Type: application/json" \
    -d '{"query": "AI chip", "type": "all", "count": 5}' | python -m json.tool
```

Response format:

```json
[
    {"link": "https://...", "title": "...", "snippet": "..."},
    ...
]
```

Per-vertical extra fields:

| type | extra fields |
|---|---|
| `web` | `snippet` |
| `images` | `image` (full-size), `thumbnail`, `link` (host page) |
| `videos` | `thumbnail`, `duration`, `snippet` (channel) |
| `news` | `source`, `date`, `snippet` |

`type: "all"` returns `{"query", "type", "total", "groups": {web, images, videos, news}}`.

Note: `count` up to 100 is honored — requests larger than one SERP page of the selected vertical are transparently paginated and aggregated (see **Automatic pagination** above). `images` / `videos` / `news` force the international Bing layout (`ensearch=1`), because the cn.bing verticals do not render their grids for Chinese queries. If the egress network is restricted (news SERP redirected to a home page or left as an empty skeleton), the `news` vertical may return an empty list; the selectors are in place for when the network allows it.

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `BING_ENSEARCH` | (auto) | `1` = force international, `0` = force domestic on cn.bing.com, unset = adaptive: add `ensearch=1` only when the base URL host is `cn.bing.com` |
| `BING_BASE_URL` | `https://www.bing.com` | Base URL for Bing search. Outside mainland China, keep the default. If your network redirects `www.bing.com` to `cn.bing.com`, set this explicitly to `https://cn.bing.com` |
| `HOST` | `127.0.0.1` | Listen address |
| `PORT` | `8765` | Listen port |
| `USER_AGENT` | (auto) | Custom User-Agent |
| `SEARCH_INTERVAL` | `1` | Minimum seconds between searches; random jitter of 0-50% is added automatically to avoid causing concentrated access pressure on the server |
| `BING_U_COOKIE` | (empty) | See [Cookie Troubleshooting](#cookie-troubleshooting) |
| `BING_EXTRA_COOKIES` | (empty) | Extra cookies as JSON object, e.g. `{"MUID":"..."}` |
| `BING_COOKIE_JSON` | (empty) | Browser-exported cookies as an inline JSON array (`[{name,value,domain,...}]`) or object; entries not referencing `bing` are skipped |
| `BING_COOKIE_FILE` | (empty) | Path to a browser-exported cookie JSON file (same array/object format as `BING_COOKIE_JSON`) |
| `API_KEY` | (empty) | API key for `Bearer` token auth; if empty, no auth required |

## Command-Line Options

```
--host HOST           Listen address (default: 127.0.0.1)
--port PORT           Listen port (default: 8765)
--profile-dir DIR     Custom profile directory
--u-cookie COOKIE     Set _U cookie for Bing (see Cookie Troubleshooting)
--base-url URL        Bing base URL
--search-interval N   Minimum seconds between searches (default: 1)
--api-key KEY         API key for Bearer token auth (optional)
```

## Cookie Troubleshooting

In certain network environments (notably mainland China), accessing `www.bing.com` may redirect to `cn.bing.com` or involve cookie-dependent routing, which can leave the browser profile in a broken state and cause searches to fail or return incorrect results.

If you experience this problem, try one of the following:

1. **Delete the profile directory** to start with a clean state.
2. **Set `BING_BASE_URL=https://cn.bing.com`** if your network reliably lands on the mainland endpoint and you want deterministic behavior.
3. **Set `BING_U_COOKIE`** or `BING_EXTRA_COOKIES` to supply known-good cookie values that resolve the redirect issue.
4. **Import a whole browser export**: dump your bing.com cookies from a Cookie-Editor / browser export into `BING_COOKIE_JSON` (inline JSON) or `BING_COOKIE_FILE` (file path). The service converts the array to a `{name: value}` map and merges it; explicit `BING_U_COOKIE` / `BING_EXTRA_COOKIES` take precedence.

If your network can reach `bing.com` without issues, you do not need to
set any cookie variables.

By default, the program behaves as follows:

1. If the base URL host is `www.bing.com`, it uses the normal international search flow and does not append `ensearch`.
2. If the base URL host is `cn.bing.com`, it appends `ensearch=1` by default to stay on the international results path.
3. If you set `BING_ENSEARCH=0`, it forces the domestic cn.bing.com mode.

## Profile Storage

By default, profile data (cookies, local storage) is stored under the
platform-appropriate user data directory:

| Platform | Path |
|---|---|
| Linux (User) | `$XDG_DATA_HOME/io.github.wszqkzqk/guiless-bing-search/` (typically `~/.local/share/...`) |
| Linux (systemd with `StateDirectory=`) | `/var/lib/io.github.wszqkzqk/guiless-bing-search/` (via `$STATE_DIRECTORY`) |
| macOS | `~/Library/Application Support/io.github.wszqkzqk/guiless-bing-search/` |
| Windows | `%LOCALAPPDATA%\io.github.wszqkzqk\guiless-bing-search\` |

Override with `--profile-dir` for portability.

## Firecrawl API Compatibility

Since **v0.2.0** this service also speaks the **Firecrawl API protocol (both v1 and v2)**, so any client that supports a custom Firecrawl base URL (OpenWebUI, Dify, LangChain, firecrawl-py, firecrawl-js, ...) can use this service as a drop-in Firecrawl backend — powered by the same headless QtWebEngine and Bing search engine:

| Endpoint | Description |
|---|---|
| `POST /v1/scrape`, `POST /v2/scrape` | Scrape a single page into markdown / html / rawHtml / links / images |
| `POST /v1/crawl`, `POST /v2/crawl` | Async site crawl (`GET /v{1,2}/crawl/{id}` for status, `.../cancel` to stop) |
| `POST /v1/map`, `POST /v2/map` | URL discovery; with `search` it uses Bing `site:` queries |
| `POST /v1/search`, `POST /v2/search` | Web search (v2 groups results under `data.web`) |
| `POST /v1/batch/scrape`, `POST /v2/batch/scrape` | Batch scraping (async job) |

Quick examples:

```bash
# Scrape a page as markdown (Firecrawl v1/v2 protocol)
curl -s -X POST http://localhost:8765/v1/scrape \
    -H "Content-Type: application/json" \
    -d '{"url": "https://example.com"}'

# Web search, Firecrawl v2 response shape
curl -s -X POST http://localhost:8765/v2/search \
    -H "Content-Type: application/json" \
    -d '{"query": "Python tutorial", "limit": 5}'
```

Auth reuses `API_KEY` (`Authorization: Bearer <KEY>`); when `API_KEY` is unset the endpoints are keyless, like Firecrawl's free mode. Error bodies follow the Firecrawl shape (`{"success": false, "error": "..."}`).

Full protocol details, client integration recipes and known behavioral differences: [docs/FIRECRAWL.zh-CN.md](docs/FIRECRAWL.zh-CN.md) (Chinese).

## SearXNG / Bing Web Search API Compatibility

Besides the legacy `/search` list and the Firecrawl layer, the service can render the same Bing results in two other common search-engine response shapes:

| Endpoint | Method | Response shape |
|---|---|---|
| `/searxng`, `/searxng/search` | POST / GET | [SearXNG](https://docs.searxng.org/) web JSON: `{query, number_of_results, results:[{title,url,content,engine,score,category,position,...}]}` |
| `/search` | GET | Standard SearXNG drop-in: same web JSON as `/searxng/search` (e.g. `GET /search?q=...&format=json`). `POST /search` keeps the legacy list format. |
| `/bing`, `/bing/search` | POST / GET | Bing Web Search API v7 style: `{_type:"SearchResponse", queryContext, webPages:{value:[{name,url,displayUrl,snippet,position,...}]}}` |

Query parameters (GET): `q` / `query`, `count` / `limit` (1–30, default 5).
POST body: `{"query": "...", "count": 5}` (or `q` / `limit`).

```bash
# SearXNG JSON (GET)
curl -s "http://localhost:8765/searxng/search?q=Python+tutorial&count=5"

# SearXNG JSON (POST)
curl -s -X POST http://localhost:8765/searxng \
    -H "Content-Type: application/json" \
    -d '{"query": "Python tutorial", "count": 5}'

# Bing Web Search API v7 style (POST)
curl -s -X POST http://localhost:8765/bing \
    -H "Content-Type: application/json" \
    -d '{"query": "Python tutorial", "count": 5}'
```

These endpoints reuse the same `API_KEY` Bearer auth as the rest of the service.

## OpenWebUI Integration

While this tool is primarily designed for CLI usage, its standard HTTP JSON interface allows for local interoperability with other tools, such as [OpenWebUI](https://github.com/open-webui/open-webui). Beyond the native `/search` endpoint, the built-in [Firecrawl-compatible API](#firecrawl-api-compatibility) lets OpenWebUI use this service via its native Firecrawl integration (set the Firecrawl base URL to `http://127.0.0.1:8765`).

> **Note on Interoperability**
> 
> Connecting this tool to local frontends is provided as an example of personal workflow enhancement. This setup is intended for low-frequency, local debugging and study purposes. It is not a replacement for commercial search APIs, and users should ensure their usage respects fair use guidelines.

If you choose to configure this integration, the technical configuration in **Admin Panel > Settings > Web Search** is:

1. **Web Search Engine**: select `external`
2. **External Search URL**: `http://127.0.0.1:8765/search`
3. **External Search API Key**: your `API_KEY` value if configured, or any
   non-empty string if not

## MCP integration

> **Note on MCP Integration**
>
> The built-in MCP (Model Context Protocol) endpoint demonstrates local interoperability between headless browsers and AI agents for personal, low-frequency workflows. This integration allows individuals to streamline their daily research tasks in a privacy-respecting manner.
>
> It is provided strictly as an educational example of local agent integration. For any commercial or production-grade automated search workflows, please use the official [Grounding with Bing Search API](https://www.microsoft.com/en-us/bing/apis).

The built-in MCP endpoint (`/mcp`) reuses the same running server process.
No extra wrapper process is required.
MCP uses the same Bearer authentication as `/search`.

Available MCP tool:
- `search_bing` with input `{ "query": "...", "count": 5, "type": "web" }`
  - `query` — search string (required)
  - `count` — 1–100; values above one SERP page trigger automatic pagination
  - `type` — `web` (default) · `images` · `videos` · `news` · `all`
  - `market` — optional Bing market, e.g. `zh-CN`, `en-US`
  - `safe_search` — `off` · `moderate` · `strict`
- Returns rendered Markdown (image thumbnails embedded, video duration/channel,
  news source/date) plus `structuredContent` with the raw result objects.
  `type: "all"` returns every vertical grouped under `groups`.

Claude Code example:

```bash
# no auth
claude mcp add --transport http web-search http://127.0.0.1:8765/mcp

# if server uses --api-key
claude mcp add --transport http web-search http://127.0.0.1:8765/mcp \
  --header "Authorization: Bearer mysecretkey"
```

Optional Claude Code config:

These files are user-managed and are not auto-created by package installation.

- **Project-scoped**: create `.mcp.json` in your project root.
- **User-scoped (global)**: configure `~/.claude.json` under `mcpServers`, or run:
  ```bash
  claude mcp add --transport http --scope user web-search http://127.0.0.1:8765/mcp
  ```

Example `.mcp.json` (project-scoped):

```json
{
  "mcpServers": {
    "web-search": {
      "type": "http",
      "url": "${BING_SEARCH_MCP_URL:-http://127.0.0.1:8765/mcp}",
      "headers": {
        "Authorization": "Bearer ${BING_SEARCH_API_KEY:-}"
      }
    }
  }
}
```

OpenCode config (`opencode.json` in project root, or `~/.config/opencode/opencode.json` for global user config):

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "web_search": {
      "type": "remote",
      "url": "http://127.0.0.1:8765/mcp",
      "enabled": true,
      "oauth": false,
      "headers": {
        "Authorization": "Bearer {env:BING_SEARCH_API_KEY}"
      }
    }
  }
}
```

Hardcoded values are also valid in both configs, for example: `"Authorization": "Bearer mysecretkey"`.

When auth is disabled, the `Authorization` header can be omitted.

## systemd Deployment

```bash
sudo $EDITOR /etc/guiless-bing-search.conf
sudo systemctl enable --now guiless-bing-search
```

## Disclaimer

This project is provided **for personal study and research purposes only**. It is intended strictly for manual, interactive use via command-line interfaces (CLI) by individual users. It is not designed, authorized, or intended for automated scraping, bulk data extraction, or any high-frequency programmatic access. Any use of this tool for automated data collection or other purposes that violate the Terms of Service of the target search engine is strictly prohibited.

**For production deployment, automated workflows, or large-scale usage, please purchase and use Microsoft's official [Grounding with Bing](https://www.microsoft.com/en-us/bing/apis) service.** This tool is not a substitute for the official API and should not be used as such.

It is the user's sole responsibility to comply with all applicable laws and the terms of service of any third-party services accessed through this software. The author does **not** encourage or endorse any use that violates the [Microsoft Services Agreement](https://www.microsoft.com/servicesagreement).

By using this software you agree that **you bear all responsibility** for ensuring your usage complies with applicable terms of service and laws.

### Trademark Disclaimer

"Bing" is a registered trademark of Microsoft Corporation. This project is an independent, unofficial tool and is **not** affiliated with, authorized, maintained, sponsored, or endorsed by Microsoft Corporation or any of its affiliates.

## License

This project is licensed under the GNU General Public License v3.0 or later (GPL-3.0-or-later). See the [COPYING](COPYING) file for details.

This program is distributed in the hope that it will be useful, but **WITHOUT ANY WARRANTY**; without even the implied warranty of **MERCHANTABILITY** or **FITNESS FOR A PARTICULAR PURPOSE**. See the [GNU General Public License](https://www.gnu.org/licenses/gpl-3.0.html) for more details.

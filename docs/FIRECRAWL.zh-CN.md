# Firecrawl API 协议兼容层(v0.2.0+)

本服务在原生 `/search`、`/mcp` 端点之外,内置 **Firecrawl API 协议兼容层**,同时支持 **v1 与 v2 两代协议**。任何支持"自定义 Firecrawl API Base URL"的客户端(OpenWebUI、Dify、LangChain、firecrawl-py、firecrawl-js 等)把 API 地址指向本服务,即可把 Bing 搜索与无头浏览器抓取当作 Firecrawl 使用,无需任何代码改动。

- 部署方式见 [DEPLOYMENT.zh-CN.md](DEPLOYMENT.zh-CN.md)
- 协议依据:Firecrawl 官方文档(docs.firecrawl.dev,v2 为最新一代协议;v1 仍被大量存量客户端使用,故双协议并行支持)

## 端点总览

| 端点 | 方法 | 说明 |
|---|---|---|
| `/v1/scrape`、`/v2/scrape` | POST | 单页抓取 → markdown / html / rawHtml / links / images |
| `/v1/crawl`、`/v2/crawl` | POST | 启动异步站点爬取,返回 job id |
| `/v1/crawl/{id}`、`/v2/crawl/{id}` | GET | 查询爬取进度与结果(支持 `?limit=` `?skip=` 分页) |
| `/v1/crawl/{id}/cancel` | POST | 取消爬取(也支持 `DELETE /v2/crawl/{id}`) |
| `/v1/crawl/errors/{id}` | GET | 任务内单页错误列表 |
| `/v1/map`、`/v2/map` | POST | 站点链接发现(带 `search` 时走 Bing `site:` 检索) |
| `/v1/search`、`/v2/search` | POST | Bing Web 搜索 |
| `/v1/batch/scrape`、`/v2/batch/scrape` | POST | 批量抓取给定 URL 列表(异步 job) |
| `/v1/batch/scrape/{id}`、`/v2/batch/scrape/{id}` | GET | 批量任务状态与结果 |

## 鉴权

与原生端点一致,复用 `API_KEY` 环境变量:

```
Authorization: Bearer <你的 API_KEY>
```

- `API_KEY` 未设置(默认):所有端点免鉴权,行为等同 Firecrawl 官方的 keyless 模式
- `API_KEY` 已设置:缺失/错误令牌返回 `401`,响应体为 Firecrawl 格式:

  ```json
  {"success": false, "error": "Unauthorized: Invalid token"}
  ```

- v1 风格的 `?api_key=<KEY>` 查询参数同样接受

错误响应统一为 `{"success": false, "error": "..."}`,可选 `details` 字段,与 Firecrawl 官方错误目录对齐(`400 Invalid URL`、`408 Request Timeout`、`404 Crawl job not found` 等)。

## 单页抓取:POST /v1/scrape、/v2/scrape

请求(两代协议同构):

```bash
curl -s -X POST http://127.0.0.1:8765/v2/scrape \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer mysecretkey" \
  -d '{
    "url": "https://example.com",
    "formats": ["markdown", "html", "rawHtml", "links", "images"],
    "onlyMainContent": true,
    "includeTags": ["h1", "p"],
    "excludeTags": [".ad", "#footer"],
    "waitFor": 1000,
    "timeout": 45000
  }'
```

响应(v1/v2 一致):

```json
{
  "success": true,
  "data": {
    "markdown": "# Example Domain\n\nThis domain is for use in illustrative examples...",
    "html": "<!DOCTYPE html><html>...",
    "rawHtml": "<!DOCTYPE html><html>...",
    "links": ["https://www.iana.org/domains/example"],
    "images": [],
    "metadata": {
      "title": "Example Domain",
      "description": "Example domain description",
      "language": "en",
      "keywords": "",
      "sourceURL": "https://example.com",
      "url": "https://example.com",
      "statusCode": 200,
      "error": null
    }
  }
}
```

参数说明:

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `url` | string | (必填) | 绝对 http(s) 地址 |
| `formats` | array | `["markdown"]` | 支持字符串与 `{"type": "..."}` 对象两种写法 |
| `onlyMainContent` | bool | `true` | 自动聚焦 `<main>`/`<article>` 等主内容容器,剥离 nav/footer/aside |
| `includeTags` / `excludeTags` | array | — | 简化选择器:`"tag"`、`".class"`、`"#id"` |
| `waitFor` | int(ms) | `0` | 页面加载后额外等待(上限 5000),适配 JS 渲染 |
| `timeout` | int(ms) | `60000` | 请求超时(1000~120000) |

**格式支持范围**:`markdown`、`html`、`rawHtml`、`links`、`images` 可用;`screenshot`、`json`、`summary`、`changeTracking` 等依赖云端 LLM/截图管线的格式不支持,请求不会失败,而是在响应的 `warning` 字段中说明已忽略。

## Web 搜索:POST /v1/search、/v2/search

```bash
curl -s -X POST http://127.0.0.1:8765/v2/search \
  -H "Content-Type: application/json" \
  -d '{"query": "docker tutorial", "limit": 5}'
```

**v2 响应**(按来源分组,官方 v2 结构;本后端仅支持 `web` 组):

```json
{
  "success": true,
  "data": {
    "web": [
      {"url": "https://...", "title": "Docker Tutorial", "description": "...", "position": 1},
      {"url": "https://...", "title": "...", "description": "...", "position": 2}
    ]
  }
}
```

**v1 响应**(对象数组,含合成 markdown 与 metadata):

```json
{
  "success": true,
  "data": [
    {
      "title": "Docker Tutorial",
      "description": "...",
      "url": "https://...",
      "markdown": "[Docker Tutorial](https://...)\n\n...",
      "metadata": {"title": "...", "description": "...", "url": "...", "sourceURL": "...", "statusCode": 200, "error": null}
    }
  ]
}
```

参数:`query`(必填)、`limit`(1~30,默认 5)、`includeDomains` / `excludeDomains`(内部转译为 Bing `site:` / `-site:` 语法,二者互斥)、`scrapeOptions`(同 scrape 参数,提供时逐条抓取结果页正文,受引擎串行限制最多抓前 5 条,`warning` 会说明)。`sources`(仅 web)、`tbs`、`categories` 等官方参数不适用,均在 `warning` 中说明后忽略。

## 站点爬取:POST /v1/crawl、/v2/crawl

```bash
# 启动(返回 job id)
JOB=$(curl -s -X POST http://127.0.0.1:8765/v2/crawl \
  -H "Content-Type: application/json" \
  -d '{
    "url": "https://docs.example.com/",
    "limit": 10,
    "includePaths": ["^/docs/.*$"],
    "excludePaths": ["^/admin/.*$"],
    "allowSubdomains": false,
    "allowExternalLinks": false,
    "scrapeOptions": {"formats": ["markdown"]}
  }')
echo "$JOB"
# → {"success": true, "id": "<uuid>", "url": "/v2/crawl/<uuid>"}

# 轮询状态
curl -s "http://127.0.0.1:8765/v2/crawl/<uuid>"
# → {"success": true, "status": "scraping", "current": 3, "completed": 3, "total": 10,
#    "creditsUsed": 3, "expiresAt": "...", "data": [...]}
```

- `status`:`scraping` → `completed` / `cancelled`;运行中不返回 `data`,完成后返回
- v1 客户端读 `current` 字段,v2 客户端读 `completed`/`creditsUsed` 字段(两者都提供)
- `includePaths` / `excludePaths` 为 Rust/RE2 风格正则(默认匹配 path,`regexOnFullURL: true` 时匹配完整 URL);编译失败返回 400
- 域名范围:默认仅同 host;`allowSubdomains` 放开子域,`allowExternalLinks` 放开外域
- 结果保留 24 小时(`expiresAt`),支持 `?limit=` `?skip=` 分页,未读完时返回 `next` 链接
- 自托管安全上限:单任务最多 20 页(超出时 `warning` 说明),每页抓取间隔遵守全局 `SEARCH_INTERVAL`

取消:`POST /v1/crawl/{id}/cancel` 或 `DELETE /v2/crawl/{id}`;错误页列表:`GET /v1/crawl/errors/{id}`。

## 链接发现:POST /v1/map、/v2/map

```bash
# 全量链接(抓取种子页提取同域/子域链接)
curl -s -X POST http://127.0.0.1:8765/v2/map \
  -H "Content-Type: application/json" \
  -d '{"url": "https://docs.example.com/", "limit": 100}'

# 站内搜索(Firecrawl 同款行为:借助搜索引擎 site: 语法)
curl -s -X POST http://127.0.0.1:8765/v2/map \
  -H "Content-Type: application/json" \
  -d '{"url": "https://docs.example.com/", "search": "deployment"}'
```

- v1 响应:`{"success": true, "links": ["https://...", "..."]}`(字符串数组)
- v2 响应:`{"success": true, "links": [{"url": "...", "title": "...", "description": "..."}]}`(对象数组;`search` 模式下来自 Bing 摘要,全量模式仅含 `url`)
- 参数:`limit`(1~200,默认 100)、`search`、`includeSubdomains`(默认 true)

## 批量抓取:POST /v1/batch/scrape、/v2/batch/scrape

```bash
curl -s -X POST http://127.0.0.1:8765/v1/batch/scrape \
  -H "Content-Type: application/json" \
  -d '{"urls": ["https://a.com", "https://b.com"], "formats": ["markdown"]}'
# → {"success": true, "id": "<uuid>", "url": "/v1/batch/scrape/<uuid>"}

curl -s "http://127.0.0.1:8765/v1/batch/scrape/<uuid>"   # 轮询,响应结构同 crawl
```

单任务 URL 数上限 20(自托管保护,超出时 `warning` 说明并截断)。

## 客户端接入示例

### curl(直接调用)

见上文各端点示例,把 `http://127.0.0.1:8765` 换成你的服务地址即可。

### firecrawl-py(官方 Python SDK)

```python
from firecrawl import Firecrawl

# 新版 SDK(直接指定自托管 base url 与任意 key)
firecrawl = Firecrawl(api_url="http://127.0.0.1:8765",
                       api_key="mysecretkey")   # API_KEY 未设置时随意填

doc = firecrawl.scrape("https://example.com")
print(doc.markdown)

results = firecrawl.search("docker tutorial", limit=5)
for item in results.web or []:
    print(item.url, item.title)
```

### OpenWebUI

管理面板 → 设置 → Web 搜索:

- **Web Search Engine**: `firecrawl`
- **Firecrawl API Key**: 你设置的 `API_KEY`(未设置则任意非空)
- **Firecrawl Base URL**: `http://127.0.0.1:8765`

之后聊天中的联网搜索即走本服务的 Bing 引擎;网页阅读(Web Loader)选择 firecrawl 时同样指向本服务抓取正文。

### Dify

工具 → Firecrawl → 配置凭证时填入 API Key;自托管 Dify 可通过环境变量 `FIRECRAWL_API_BASE` 把默认地址指向 `http://host.docker.internal:8765`(容器网络内按实际地址填写)。

### LangChain

```python
from langchain_community.tools.firecrawl import FirecrawlSearchTool
from langchain_community.document_loaders import FireCrawlLoader

loader = FireCrawlLoader(
    api_key="mysecretkey",
    url="https://example.com",
    mode="scrape",
    api_url="http://127.0.0.1:8765",   # 自托管地址
)
docs = loader.load()
```

## 行为差异与限制(相对 Firecrawl 云服务)

| 项 | 本服务 | Firecrawl 云 |
|---|---|---|
| 搜索后端 | Bing(无头真实浏览器) | 自研搜索 |
| 抓取引擎 | 单实例 QtWebEngine,串行执行 | 分布式浏览器集群 |
| 全局限速 | `SEARCH_INTERVAL`(默认 1s + 抖动) | 按套餐并发 |
| crawl / batch 上限 | 20 页/任务 | 最高 10000 页 |
| search 带 scrapeOptions | 最多抓前 5 条结果 | 全量抓取 |
| LLM 相关格式 | 不支持(`json`/`summary`/`changeTracking` 等,`warning` 说明) | 支持 |
| screenshot | 不支持 | 支持 |
| 缓存 / maxAge | 忽略(每次实时抓取) | 2 天缓存 |
| 代理 / 地区伪装 | 忽略 | 支持 |

兼容层的设计目标是"协议形状兼容",让存量客户端零改动接入;凡依赖云端增值能力的参数均安全忽略并在 `warning` 中说明,不会导致请求失败。

# 部署教程(GUI-Less Bing Search)

本教程覆盖 Docker(推荐)、docker compose、裸机/systemd 三种部署方式,以及鉴权、数据持久化、大陆网络调优、反向代理与常见问题。v0.2.0 起服务额外内置 **Firecrawl API 协议兼容层**(v1 + v2),部署后即可被 OpenWebUI、Dify、LangChain 等客户端当作 Firecrawl 服务使用,详见 [FIRECRAWL.zh-CN.md](FIRECRAWL.zh-CN.md)。

| 项 | 值 |
|---|---|
| 镜像地址 | `ghcr.io/cshdotcom/guiless-bing-search` |
| 常用标签 | `latest`(master 最新)、`vX.Y.Z`(版本)、`sha-xxxxxxx`(提交) |
| 基础镜像 | `python:3.12-slim-bookworm` |
| 镜像体积 | 压缩约 500 MB(QtWebEngine 自带完整 Chromium,属正常水平) |
| 监听端口 | 容器内 `8765`(由 `PORT` 环境变量控制) |
| 架构 | linux/amd64(PySide6 6.9+ 上游停发 aarch64 wheel,暂不提供 arm64) |
| 内存占用 | 典型 300~500 MB(QtWebEngine 渲染进程) |

## 一、Docker 快速开始

```bash
# 拉取并启动(大陆网络一般可直连 ghcr.io)
docker run -d --name bing-search \
  -p 8765:8765 \
  -v $PWD/data:/data \
  ghcr.io/cshdotcom/guiless-bing-search:latest

# 健康检查
curl http://127.0.0.1:8765/health
# → {"status": "ok"}

# 首次搜索(同时完成浏览器 profile 热身)
curl -s -X POST http://127.0.0.1:8765/search \
  -H "Content-Type: application/json" \
  -d '{"query": "云计算", "count": 5}'

# 垂直域:images / videos / news / all;count 最大 100,超出单页自动翻页聚合
curl -s -X POST http://127.0.0.1:8765/search \
  -H "Content-Type: application/json" \
  -d '{"query": "赤熊猫", "type": "images", "count": 20}'
```

**务必挂载 `-v $PWD/data:/data`**:浏览器 profile(Cookie、本地存储)存放在容器内 `/data`,持久会话能显著提升深翻页可靠性;删除 `data/` 目录即重置会话。

### 指定版本

```bash
docker run -d --name bing-search -p 8765:8765 -v $PWD/data:/data \
  ghcr.io/cshdotcom/guiless-bing-search:v0.2.0
```

版本 tag 由 GitHub CI 在推送 `v*` 标签时自动构建发布。

## 二、docker compose 部署(推荐长期运行)

仓库已提供 [docker-compose.yml](../docker-compose.yml):

```bash
git clone https://github.com/cshdotcom/GUILessBingSearch.git
cd GUILessBingSearch
docker compose up -d          # 拉取 GHCR 镜像并启动
docker compose logs -f        # 观察启动与搜索日志
```

需要调整配置时编辑 `docker-compose.yml` 的 `environment` 段后 `docker compose up -d` 重建:

```yaml
services:
  bing-search:
    image: ghcr.io/cshdotcom/guiless-bing-search:latest
    container_name: bing-search
    restart: unless-stopped
    ports:
      - "8765:8765"
    environment:
      - PORT=8765
      - SEARCH_INTERVAL=1
      - API_KEY=change-me            # 建议公网部署必设
      # - BING_BASE_URL=https://cn.bing.com
    volumes:
      - ./data:/data
    # shm_size: 512m                 # 低内存机器崩溃时启用
    # mem_limit: 1g
```

## 三、裸机 / systemd 部署

依赖:`python>=3.10`、`pyside6`、`qt6-webengine`(Arch Linux 可直接 `paru -S guiless-bing-search`,其它发行版 `pip install PySide6` 并安装 QtWebEngine 运行库)。

```bash
git clone https://github.com/cshdotcom/GUILessBingSearch.git
cd GUILessBingSearch
pip install -r requirements.txt

# 前台运行(无显示环境也可,自动 offscreen)
python guiless_bing_search.py --host 0.0.0.0 --port 8765

# 带 Bearer 鉴权
python guiless_bing_search.py --host 0.0.0.0 --api-key mysecretkey
```

systemd 服务(参考仓库内 `guiless-bing-search.service` 与 `guiless-bing-search.conf.example`):

```bash
sudo cp guiless-bing-search.service /etc/systemd/system/
sudo cp guiless-bing-search.conf.example /etc/guiless-bing-search.conf
sudo $EDITOR /etc/guiless-bing-search.conf      # 按需修改
sudo systemctl daemon-reload
sudo systemctl enable --now guiless-bing-search
```

## 四、环境变量与命令行参数

| 变量 | 默认 | 说明 |
|---|---|---|
| `PORT` / `HOST` | `8765` / `127.0.0.1` | 监听端口与地址(容器内默认 `0.0.0.0`) |
| `API_KEY` | (空) | 设置后**所有端点**(`/search`、`/mcp`、`/v1/*`、`/v2/*`)要求 `Authorization: Bearer <KEY>`,错误响应为 Firecrawl 格式 `{"success": false, "error": "Unauthorized: Invalid token"}` |
| `SEARCH_INTERVAL` | `1` | 相邻搜索/抓取最小间隔秒数,自动附加 0~50% 抖动,善待上游 |
| `BING_BASE_URL` | `https://www.bing.com` | 大陆网络若被重定向到 cn,显式固定为 `https://cn.bing.com` |
| `BING_ENSEARCH` | (自适应) | `1` 强制国际版 / `0` 强制国内版(cn 域名时有效) |
| `BING_U_COOKIE` | (空) | 排障用,注入已知良好 `_U` Cookie |
| `BING_EXTRA_COOKIES` | (空) | 额外 Cookie(JSON),如 `{"MUID":"..."}` |
| `USER_AGENT` | (自动) | 自定义 User-Agent |

命令行等价参数:`--host`、`--port`、`--api-key`、`--base-url`、`--u-cookie`、`--profile-dir`、`--search-interval`。

容器内置(一般无需覆盖):`QT_QPA_PLATFORM=offscreen`、`QTWEBENGINE_DISABLE_SANDBOX=1`、`QTWEBENGINE_CHROMIUM_FLAGS="--disable-gpu --disable-software-rasterizer --no-sandbox"`、`XDG_DATA_HOME=/data`。

## 五、公网安全建议

1. **必须设置 `API_KEY`**:服务本质是一个可驱动真实浏览器的 HTTP 服务,暴露公网且无鉴权等于向全世界开放免费代理。
2. 用反向代理收口并加 TLS(Nginx 示例):

   ```nginx
   server {
       listen 443 ssl;
       server_name search.example.com;
       # ssl_certificate ...; ssl_certificate_key ...;

       location / {
           proxy_pass http://127.0.0.1:8765;
           proxy_read_timeout 180s;   # scrape/crawl 可能较长
           proxy_set_header Host $host;
       }
   }
   ```

3. 搜索/抓取频率由 `SEARCH_INTERVAL` 全局限速;Firecrawl 兼容层的 crawl 单任务页数上限 20,批量抓取单任务 URL 上限 20,防止被滥用为批量爬虫。

## 六、验证部署

```bash
# 1. 健康
curl -s http://127.0.0.1:8765/health

# 2. 原生搜索
curl -s -X POST http://127.0.0.1:8765/search \
  -H "Content-Type: application/json" -d '{"query":"hello","count":3}'

# 3. Firecrawl v1 协议
curl -s -X POST http://127.0.0.1:8765/v1/scrape \
  -H "Content-Type: application/json" \
  -d '{"url":"https://example.com"}' | python3 -m json.tool

# 4. Firecrawl v2 协议(按来源分组的搜索)
curl -s -X POST http://127.0.0.1:8765/v2/search \
  -H "Content-Type: application/json" \
  -d '{"query":"docker tutorial","limit":3}'
```

## 七、大陆网络注意事项

1. **拉取镜像**:ghcr.io 大陆一般可直连;若超时可配 `https://ghcr.nju.edu.cn` 等镜像加速,或本地构建(见下)。
2. **搜索流量**:服务本身访问 `www.bing.com` 在大陆无需代理。若网络把 `www.bing.com` 重定向到 `cn.bing.com`,建议显式设 `BING_BASE_URL=https://cn.bing.com`。
3. **国际版结果**:`cn.bing.com` 域名下默认自动附加 `ensearch=1` 保持国际结果路径;`BING_ENSEARCH=0` 可切回国内版。

## 八、本地构建(不依赖 GHCR)

```bash
git clone https://github.com/cshdotcom/GUILessBingSearch.git
cd GUILessBingSearch
docker build -t guiless-bing-search .
docker run -d -p 8765:8765 -v $PWD/data:/data guiless-bing-search
```

## 九、常见问题

**Q: 启动后 `/health` 一直不通?**
`docker logs bing-search` 查看。首次启动需初始化 QtWebEngine(数秒);若见 `lib*.so: cannot open` 说明镜像系统库不完整(CI 已实测校准,本地魔改 Dockerfile 时注意保留依赖清单)。

**Q: 搜索返回 0 条?**
查看日志中 `navigate` 行之后的页面情况。偶发为 Bing 对新会话的质询页(challenge),稍等重试即可;频繁出现时删除 `data/` 重置 profile,或配置 `BING_U_COOKIE`。

**Q: `/v1/scrape`、`/v2/scrape` 报 502/408?**
目标站点加载失败或超时。重试、增大请求里的 `timeout`(毫秒),或为动态页面加大 `waitFor`。数据中心 IP 常被目标站风控,属预期行为。

**Q: crawl 结果比 `limit` 少?**
单页可用链接不足、部分页面抓取失败(见 `GET /v1/crawl/errors/{id}`),或触达 20 页上限。响应里的 `warning` 会说明截断原因。

**Q: 内存占用高?**
QtWebEngine 渲染进程典型 300~500 MB RSS;低内存设备建议 `docker run --shm-size=512m --memory=1g`。

**Q: 与上游 wszqkzqk/GUILessBingSearch 的差异?**
本 fork 增加多页自动聚合(count>10 场景)、Docker/CI 交付链,以及 v0.2.0 的 Firecrawl API 协议兼容层(v1 + v2)。上游其余功能(HTTP API、MCP 端点、Cookie 注入、systemd 部署等)完全一致。

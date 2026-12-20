#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Copyright (C) 2026 Zhou Qiankang <wszqkzqk@qq.com>
#
# This file is part of GUI-Less Bing Search.
#
# GUI-Less Bing Search is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# GUI-Less Bing Search is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with GUI-Less Bing Search. If not, see <https://www.gnu.org/licenses/>.

"""GUI-Less Bing Search.

A tool for accessing Bing search results in environments without a
graphical user interface, using Qt6 WebEngine (PySide6) as a headless
Chromium browser engine.  Runs without GPU or display.

Disclaimer: This tool is intended strictly for manual, interactive use via
command-line interfaces (CLI) by individual users. It is not designed,
authorized, or intended for automated scraping, bulk data extraction, or
any high-frequency programmatic access.

Usage:
    python guiless_bing_search.py [--port 8765] [--host 127.0.0.1] [--api-key KEY]
"""

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault(
    "QTWEBENGINE_CHROMIUM_FLAGS",
    "--disable-gpu --disable-software-rasterizer",
)

import argparse
import base64
import datetime
import itertools
import json
import logging
import math
import platform
import queue
import random
import re
import signal
import threading
import time
import uuid
from collections import deque
from html.parser import HTMLParser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import parse_qs, quote_plus, urlparse

from PySide6.QtCore import QUrl, QTimer, QObject
from PySide6.QtNetwork import QNetworkCookie
from PySide6.QtWebEngineCore import (
    QWebEnginePage,
    QWebEngineProfile,
    QWebEngineScript,
    QWebEngineSettings,
)
from PySide6.QtWidgets import QApplication

_VENDOR_ID = "io.github.wszqkzqk"
_APP_NAME = "guiless-bing-search"

BING_ENSEARCH = os.environ.get("BING_ENSEARCH", "").strip()
BING_BASE_URL = os.environ.get(
    "BING_BASE_URL", "https://www.bing.com",
).rstrip("/")
BING_U_COOKIE = os.environ.get("BING_U_COOKIE", "")
BING_EXTRA_COOKIES = os.environ.get("BING_EXTRA_COOKIES", "")
# 浏览器导出的 Cookie:可内联 JSON 数组(Cookie-Editor / 浏览器导出格式),
# 或通过文件路径从磁盘读取。二者均会被解析成 {name: value} 后合并注入。
BING_COOKIE_JSON = os.environ.get("BING_COOKIE_JSON", "")
BING_COOKIE_FILE = os.environ.get("BING_COOKIE_FILE", "")
USER_AGENT = os.environ.get("USER_AGENT", "")
API_KEY = os.environ.get("API_KEY", "")

# Minimum seconds between consecutive searches (0 = no limit).
# A random jitter of 0~50% is added on top to avoid causing concentrated access pressure on the server.
SEARCH_INTERVAL = float(os.environ.get("SEARCH_INTERVAL", "1"))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("bing-search")

_MCP_PROTOCOL_VERSION = "2024-11-05"
_MCP_MAX_RESULT_CHARS = 120000

# PySide6 runJavaScript cannot marshal JS objects directly;
# we JSON.stringify on the JS side instead.
_EXTRACT_JS = """\
(function() {
    var results = [];
    document.querySelectorAll('li.b_algo').forEach(function(li) {
        var a = li.querySelector('h2 a');
        if (!a || !a.href) return;
        var p = li.querySelector('.b_caption p') ||
                li.querySelector('.b_lineclamp') ||
                li.querySelector('.b_algoSlug');
        results.push({
            link: a.href,
            title: (a.textContent || '').trim(),
            snippet: p ? (p.textContent || '').trim() : ''
        });
    });
    // Bing 自家下一页链接(sb_pagN,携带 FORM/FPIG 签名参数),
    // 跟随它是浏览器自然行为,比裸构造 first= 更可靠。
    var next = null;
    var candidates = [
        'a.sb_pagN',
        '.b_pag a[title="下一页"]',
        '.b_pag a[title="Next results"]',
        '.b_pag a[aria-label="Next page"]'
    ];
    for (var i = 0; i < candidates.length && !next; i++) {
        var el = document.querySelector(candidates[i]);
        if (el && el.href && el.href.indexOf('first=') >= 0) next = el.href;
    }
    return JSON.stringify({results: results, next: next});
})()
"""

# ── 垂直域提取脚本 ────────────────────────────────────────────
# Bing 四个垂直域的 DOM 结构完全不同,分别提取;同一份脚本内带兜底
# 选择器,上游改版时尽量仍能取到结果而不是空列表。
_EXTRACT_JS_IMAGES = """\
(function() {
    var results = [];
    document.querySelectorAll('a.iusc').forEach(function(a) {
        var raw = a.getAttribute('m');
        if (!raw) return;
        var m = null;
        try { m = JSON.parse(raw); } catch (e) { return; }
        if (!m || (!m.murl && !m.purl)) return;
        results.push({
            link: m.purl || m.murl,
            title: (m.t || '').trim(),
            snippet: (m.desc || '').trim(),
            image: m.murl || '',
            thumbnail: m.turl || '',
            media: 'image'
        });
    });
    if (!results.length) {
        document.querySelectorAll('img.mimg, div.imgpt img').forEach(function(img) {
            var a = img.closest('a');
            var src = img.src || img.getAttribute('data-src') || '';
            if (!src) return;
            results.push({
                link: (a && a.href) || src,
                title: (img.alt || '').trim(),
                snippet: '',
                image: src,
                thumbnail: src,
                media: 'image'
            });
        });
    }
    var next = null;
    var sels = ['a.sb_pagN', 'a[title="下一页"]', 'a[title="Next page"]',
                'a[aria-label="Next page"]'];
    for (var i = 0; i < sels.length && !next; i++) {
        var el = document.querySelector(sels[i]);
        if (el && el.href && el.href.indexOf('first=') >= 0) next = el.href;
    }
    return JSON.stringify({results: results, next: next});
})()
"""

_EXTRACT_JS_VIDEOS = """\
(function() {
    var results = [], seen = {};
    function pushVideo(href, title, channel, duration, thumb) {
        if (!href || seen[href]) return;
        if (!title && !thumb && !duration) return;
        seen[href] = 1;
        results.push({
            link: href,
            title: (title || '').trim(),
            snippet: (channel || '').trim(),
            thumbnail: thumb || '',
            duration: (duration || '').trim(),
            media: 'video'
        });
    }
    // 主路径:新版布局卡片 div.mc_vtvc,mmeta 属性带结构化 JSON。
    document.querySelectorAll('div.mc_vtvc').forEach(function(box) {
        var m = null;
        var raw = box.getAttribute('mmeta');
        if (raw) { try { m = JSON.parse(raw); } catch (e) { m = null; } }
        var link = box.querySelector('a.mc_vtvc_link');
        var href = (link && link.href) || (m && (m.murl || m.pgurl)) || '';
        var tEl = box.querySelector('.mc_vtvc_title');
        var title = tEl ? (tEl.getAttribute('title') || tEl.textContent) : '';
        var chEl = box.querySelector('.mc_vtvc_meta_row_channel');
        var durEl = box.querySelector('.mc_bc_rc.items, .mc_bc_rc, .mc_vtvc_length');
        var imgEl = box.querySelector('img.rms_img, img.mimg, img');
        var thumb = (m && m.turl) ||
                    (imgEl && (imgEl.src || imgEl.getAttribute('data-src-hq'))) || '';
        pushVideo(href, title,
                  chEl ? chEl.textContent : '',
                  durEl ? durEl.textContent : '',
                  thumb);
    });
    // 兜底:旧版/其它布局下的独立视频链接。
    if (!results.length) {
        document.querySelectorAll('a.mc_vtvc_link, div.dg_u a[href]').forEach(function(a) {
            var href = a.href || '';
            if (!href || href.indexOf('http') !== 0) return;
            var box = a.closest('div.dg_u, div.mc_vtvc, li') || a;
            var tEl = box.querySelector('.mc_vtvc_title, h3, .title');
            var chEl = box.querySelector('.mc_vtvc_meta_row_channel, .channel');
            var durEl = box.querySelector('.mc_bc_rc.items, .mc_vtvc_length, .length');
            var imgEl = box.querySelector('img');
            var title = tEl ? tEl.textContent :
                        (a.getAttribute('title') || '');
            pushVideo(href, title,
                      chEl ? chEl.textContent : '',
                      durEl ? durEl.textContent : '',
                      imgEl ? (imgEl.src || imgEl.getAttribute('data-src')) : '');
        });
    }
    var next = null;
    var sels = ['a.sb_pagN', 'a[title="下一页"]', 'a[title="Next page"]',
                'a[aria-label="Next page"]'];
    for (var i = 0; i < sels.length && !next; i++) {
        var el = document.querySelector(sels[i]);
        if (el && el.href && el.href.indexOf('first=') >= 0) next = el.href;
    }
    return JSON.stringify({results: results, next: next});
})()
"""

_EXTRACT_JS_NEWS = r"""\
(function() {
    var results = [], seen = {};
    var cards = document.querySelectorAll(
        'div.news-card, div.newsitem, li.newsitem, div.news-card-content, '
        + 'div.card_body, li.item, div.item'
    );
    cards.forEach(function(c) {
        var a = c.querySelector('a.title, a[class*="title"], h2 a, h3 a, a[href]');
        if (!a || !a.href || seen[a.href]) return;
        // 排除顶部导航/菜单链接:新闻卡片链接通常指向新闻详情域。
        if (!/\/news\/|msn\.com|bing\.com\/news/i.test(a.href) &&
            !c.querySelector('.title, h2, h3')) return;
        var tEl = c.querySelector('.title, h2, h3, [class*="title"], strong');
        var srcEl = c.querySelector('.source, .provider, [class*="source"], [class*="provider"]');
        var ageEl = c.querySelector('.age, .time, [class*="age"], [class*="time"], [class*="date"]');
        var snEl = c.querySelector('.snippet, [class*="snippet"], p, .desc');
        var title = (tEl ? tEl.textContent : (a.textContent || '')).trim();
        if (!title) return;
        seen[a.href] = 1;
        results.push({
            link: a.href,
            title: title,
            snippet: (snEl ? snEl.textContent : '').trim(),
            source: (srcEl ? srcEl.textContent : '').trim(),
            date: (ageEl ? ageEl.textContent : '').trim(),
            media: 'news'
        });
    });
    if (!results.length) {
        document.querySelectorAll('a[href*="/news/"], a[href*="msn.com"]').forEach(function(a) {
            var t = (a.textContent || '').trim();
            if (!t || seen[a.href]) return;
            seen[a.href] = 1;
            results.push({
                link: a.href, title: t, snippet: '',
                source: '', date: '', media: 'news'
            });
        });
    }
    var next = null;
    var sels = ['a.sb_pagN', 'a[title="下一页"]', 'a[title="Next page"]',
                'a[aria-label="Next page"]'];
    for (var i = 0; i < sels.length && !next; i++) {
        var el = document.querySelector(sels[i]);
        if (el && el.href && el.href.indexOf('first=') >= 0) next = el.href;
    }
    return JSON.stringify({results: results, next: next});
})()
"""

_EXTRACT_JS_BY_TYPE = {
    "web": _EXTRACT_JS,
    "images": _EXTRACT_JS_IMAGES,
    "videos": _EXTRACT_JS_VIDEOS,
    "news": _EXTRACT_JS_NEWS,
}

# Firecrawl 兼容层:通用页面抓取(/v1|v2/scrape、/crawl、/map、/batch 底层)。
# 与搜索共用同一 QWebEnginePage,提取页面元数据/HTML/链接/图片。
_EXTRACT_PAGE_JS = """\
(function() {
    function meta(name) {
        var el = document.querySelector('meta[name="' + name + '"]');
        if (el && el.content) return el.content;
        el = document.querySelector('meta[property="og:' + name + '"]');
        return (el && el.content) ? el.content : '';
    }
    function abs(u) {
        try { return new URL(u, location.href).href.split('#')[0]; }
        catch (e) { return null; }
    }
    var links = [], seenLink = {};
    document.querySelectorAll('a[href]').forEach(function(a) {
        var u = abs(a.href);
        if (u && !seenLink[u]) { seenLink[u] = 1; links.push(u); }
    });
    var images = [], seenImg = {};
    document.querySelectorAll('img[src]').forEach(function(img) {
        var u = abs(img.src);
        if (u && !seenImg[u]) { seenImg[u] = 1; images.push(u); }
    });
    return JSON.stringify({
        title: document.title || '',
        description: meta('description'),
        language: (document.documentElement.getAttribute('lang')
                   || navigator.language || ''),
        url: location.href,
        html: document.documentElement.outerHTML,
        links: links,
        images: images
    });
})()
"""

# 页面加载完成后的基础沉淀时间(等待 JS 渲染),叠加请求的 waitFor。
_PAGE_SETTLE_MS = 500

# Normalize screen dimensions and chrome object for offscreen mode.
_BROWSER_INIT_JS = """\
Object.defineProperty(navigator, 'webdriver', {get: () => false});

var _W = 1920, _H = 1080;
['width','availWidth'].forEach(function(k){
    Object.defineProperty(screen, k, {get: () => _W});
});
['height','availHeight'].forEach(function(k){
    Object.defineProperty(screen, k, {get: () => _H});
});
Object.defineProperty(screen, 'colorDepth', {get: () => 24});
Object.defineProperty(screen, 'pixelDepth', {get: () => 24});

Object.defineProperty(window, 'outerWidth',  {get: () => _W});
Object.defineProperty(window, 'outerHeight', {get: () => _H});
Object.defineProperty(window, 'innerWidth',  {get: () => _W});
Object.defineProperty(window, 'innerHeight', {get: () => _H - 80});
Object.defineProperty(window, 'devicePixelRatio', {get: () => 1});

if (!window.chrome) window.chrome = {};
if (!window.chrome.runtime) {
    window.chrome.runtime = {connect: function(){}, sendMessage: function(){}};
}
if (!window.chrome.app) window.chrome.app = {isInstalled: false};
"""


# ── 自动翻页聚合(v2 修复)──────────────────────────────────────
# Bing SERP 单页仅渲染 ~10 条 li.b_algo;当 count 超出单页结果数时,
# 自动追加 first 偏移(Bing 自家翻页链接同款参数:0 基、10 的倍数)
# 聚合多页结果,直至满足 count / 结果耗尽 / 页数上限。
# 真浏览器会话(WebEngine 持久化 Cookie)下 first 生效;若上游忽略
# first 返回重复页,新增数为 0,自动终止并返回已聚合部分(安全降级)。
_PAGE_SIZE = 10                  # Web SERP 每页结果数(向后兼容)
_MAX_PAGES_PER_QUERY = 8         # 单次查询最大翻页数(向后兼容)
_MAX_PAGES_HARD = 24             # 任意类型单次查询硬上限(防失控翻页)
_PAGE_TURN_DELAY_MS = 500        # 翻页间隔,温和对待上游

# ── 垂直搜索(vertical)配置 ────────────────────────────────────
# Bing 各垂直域的路径、单页条数与 first 步进基准都不同:
#   web    /search        first=0,10,20...   (0 基)
#   images /images/search first=1,36,71...   (1 基,步进约为单页条数)
#   videos /videos/search first=1,26,51...
#   news   /news/search   first=1,11,21...
# 翻页时优先跟随 SERP 自家的下一页链接(带签名参数),跟随不到才用
# 上面的 first 偏移兜底,因此步进只需"大致正确"即可。
SEARCH_TYPES = ("web", "images", "videos", "news")
_TYPE_CONFIG: dict[str, dict] = {
    "web":    {"path": "/search",        "page_size": 10, "first_base": 0},
    "images": {"path": "/images/search", "page_size": 35, "first_base": 1},
    "videos": {"path": "/videos/search", "page_size": 25, "first_base": 1},
    "news":   {"path": "/news/search",   "page_size": 10, "first_base": 1},
}


def _norm_type(value) -> str:
    """把客户端传入的 type/vertical/category 归一化到受支持的类型。"""
    if not isinstance(value, str):
        return "web"
    v = value.strip().lower()
    aliases = {
        "web": "web", "webpages": "web", "webpagesearch": "web",
        "general": "web", "text": "web", "": "web",
        "image": "images", "images": "images", "img": "images",
        "photo": "images", "photos": "images", "pictures": "images",
        "video": "videos", "videos": "videos", "movie": "videos",
        "news": "news", "article": "news", "articles": "news",
    }
    return aliases.get(v, "web")


class _SearchRequest:
    __slots__ = ("query", "count", "results", "done",
                 "next_first", "pages", "seen_links",
                 "stype", "market", "safe", "first")

    kind = "search"

    def __init__(self, query: str, count: int,
                 stype: str = "web", market: str = "", safe: str = ""):
        self.query = query
        self.count = count
        self.results: list[dict] = []
        self.done = threading.Event()
        self.next_first = 0      # 下一次导航的 first 偏移
        self.pages = 0           # 已抓取页数
        self.seen_links: set[str] = set()
        self.stype = _norm_type(stype)
        self.market = (market or "").strip()
        self.safe = (safe or "").strip()
        self.first = _TYPE_CONFIG[self.stype]["first_base"]


# 搜索与页面抓取任务共用同一队列(单一 QWebEnginePage 串行处理,
# 天然遵守 SEARCH_INTERVAL 间隔,对上游保持温和访问)。
_task_queue: queue.Queue = queue.Queue()
# 向后兼容别名
_search_queue = _task_queue

_page_token_seq = itertools.count(1)


class _PageRequest:
    """Firecrawl 兼容层的一次通用页面抓取请求。"""

    kind = "page"

    __slots__ = ("url", "wait_for", "timeout", "token",
                 "result", "error", "done")

    def __init__(self, url: str, wait_for: int = 0, timeout: float = 45.0):
        self.url = url
        self.wait_for = wait_for
        self.timeout = timeout
        self.token = next(_page_token_seq)
        self.result: dict | None = None
        self.error: str | None = None
        self.done = threading.Event()


def _resolve_ensearch() -> tuple[str, str, str]:
    """Return (ensearch_url_value, form_code, mode_label).

    `ensearch` is mainly relevant for cn.bing.com, where it selects the
    international mode. For www.bing.com we keep the request in the normal
    international flow and do not add `ensearch` unless the user explicitly
    forces cn.bing.com behavior via BING_BASE_URL.
    """
    hostname = (urlparse(BING_BASE_URL).hostname or "").lower()
    is_cn_host = hostname == "cn.bing.com"

    if BING_ENSEARCH == "0":
        return "", "QBLH", "local/forced"
    if BING_ENSEARCH == "1":
        return ("1", "QBLHCN", "intl/forced") if is_cn_host else (
            "", "QBLHCN", "intl/forced",
        )
    if is_cn_host:
        return "1", "QBLHCN", "intl/auto-cn"
    return "", "QBLHCN", "intl/auto"


def _decode_bing_redirect(url: str) -> str:
    """Decode Bing's /ck/a redirect URLs to the actual target.
    This is done to allow users to copy and paste the actual target URL
    directly from the CLI output, rather than having to go through Bing's
    redirect tracker which might not work well in headless environments.
    Additionally, this acts as a privacy-enhancing feature by preventing
    the search engine from tracking which specific results the user clicks.
    """
    try:
        parsed = urlparse(url)
        if parsed.hostname not in (
            "www.bing.com", "bing.com", "cn.bing.com",
        ):
            return url
        if parsed.path != "/ck/a":
            return url
        qs = parse_qs(parsed.query)
        u_vals = qs.get("u")
        if not u_vals or not u_vals[0].startswith("a1"):
            return url
        encoded = u_vals[0][2:]
        padded = encoded + "=" * (-len(encoded) % 4)
        decoded = base64.urlsafe_b64decode(padded).decode(
            "utf-8", errors="replace",
        )
        if decoded.startswith("http"):
            return decoded
    except Exception:
        pass
    return url


def _parse_js(data) -> list[dict]:
    if isinstance(data, str) and data:
        try:
            return json.loads(data)
        except json.JSONDecodeError:
            pass
    if isinstance(data, list):
        return data
    return []


def _default_profile_dir() -> str:
    """Return platform-appropriate user data directory for this app.

    When running under systemd with StateDirectory=, the STATE_DIRECTORY
    environment variable is set automatically and takes precedence.
    """
    state_dir = os.environ.get("STATE_DIRECTORY")
    if state_dir:
        return state_dir
    s = platform.system()
    if s == "Windows":
        base = os.environ.get("LOCALAPPDATA", os.path.expanduser("~"))
    elif s == "Darwin":
        base = os.path.join(
            os.path.expanduser("~"), "Library", "Application Support",
        )
    else:
        base = os.environ.get(
            "XDG_DATA_HOME",
            os.path.join(os.path.expanduser("~"), ".local", "share"),
        )
    return os.path.join(base, _VENDOR_ID, _APP_NAME)


class BingEngine(QObject):
    """Navigate to Bing search URLs and extract results via QWebEnginePage."""

    def __init__(self, profile: QWebEngineProfile):
        super().__init__()
        self._page = QWebEnginePage(profile, self)
        self._page.settings().setAttribute(
            QWebEngineSettings.WebAttribute.AutoLoadImages, False,
        )
        self._page.settings().setAttribute(
            QWebEngineSettings.WebAttribute.PluginsEnabled, False,
        )

        script = QWebEngineScript()
        script.setSourceCode(_BROWSER_INIT_JS)
        script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
        script.setInjectionPoint(
            QWebEngineScript.InjectionPoint.DocumentCreation,
        )
        script.setRunsOnSubFrames(True)
        self._page.scripts().insert(script)

        self._current: _SearchRequest | None = None
        self._last_search_time: float = 0.0

        # 统一的 loadFinished 分发(search/page 共用),
        # 以代际号(_load_gen)作废超时放弃后的过期回调。
        self._load_gen = 0
        self._pending_load: tuple | None = None
        self._page.loadFinished.connect(self._on_any_load_finished)

        # 页面抓取看门狗:loadFinished 迟迟不来时强制完成请求,防引擎卡死。
        self._page_watchdog = QTimer(self)
        self._page_watchdog.setSingleShot(True)
        self._page_watchdog.timeout.connect(self._on_page_watchdog)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)
        self._timer.start(50)

    def _poll(self):
        if self._current is not None:
            return
        try:
            self._current = _task_queue.get_nowait()
        except queue.Empty:
            return

        # Enforce minimum interval with random jitter to avoid causing
        # concentrated access pressure on upstream servers. Applies to both
        # search and page-scrape tasks sharing the single engine.
        if SEARCH_INTERVAL > 0:
            elapsed = time.monotonic() - self._last_search_time
            jitter = random.uniform(0, SEARCH_INTERVAL * 0.5)
            required = SEARCH_INTERVAL + jitter
            if elapsed < required:
                delay_ms = int((required - elapsed) * 1000)
                QTimer.singleShot(delay_ms, self._dispatch_current)
                return

        self._dispatch_current()

    def _dispatch_current(self):
        """按任务类型分发到搜索或通用页面抓取流程。"""
        task = self._current
        assert task is not None
        if getattr(task, "kind", "search") == "page":
            self._start_page()
        else:
            self._start_search()

    def _start_search(self):
        assert self._current is not None
        self._last_search_time = time.monotonic()
        log.info("Searching: '%s'", self._current.query)
        self._navigate()

    def _navigate(self, first: int | None = None, url: str = ""):
        """导航到搜索页。url 非空时直接跟随(SERP 自家下一页链接),
        否则按当前垂直域的路径与 first 偏移构造首屏/后续页 URL。"""
        assert self._current is not None
        req = self._current
        cfg = _TYPE_CONFIG.get(getattr(req, "stype", "web"), _TYPE_CONFIG["web"])
        if first is None:
            first = getattr(req, "first", cfg["first_base"])
        if not url:
            q = quote_plus(req.query)
            ensearch_param, form_code, _mode = _resolve_ensearch()
            if getattr(req, "stype", "web") != "web":
                # 垂直域强制国际模式:cn.bing.com 的图片/视频/新闻网格对
                # 中文查询不渲染首屏卡片,带 ensearch=1 走国际版布局。
                ensearch_param = "1"
            params = [f"q={q}", f"form={form_code}"]
            if ensearch_param:
                params.append(f"ensearch={ensearch_param}")
            market = getattr(req, "market", "")
            if market:
                params.append(f"mkt={quote_plus(market)}")
            safe = getattr(req, "safe", "")
            if safe in ("off", "moderate", "strict"):
                params.append(f"adlt={safe}")
            if first > 0:
                params.append(f"first={first}")
            url = f"{BING_BASE_URL}{cfg['path']}?{'&'.join(params)}"
        req.first = first
        log.info("navigate [%s] %s", getattr(req, "stype", "web"), url)
        self._begin_load(url, "search")

    def _begin_load(self, url: str, kind: str, req=None):
        """发起导航并登记待完成的 load(代际号作废过期回调)。"""
        self._load_gen += 1
        self._pending_load = (self._load_gen, kind, req)
        self._page.load(QUrl(url))

    def _on_any_load_finished(self, ok: bool):
        """loadFinished 统一入口:按 _pending_load 分发到搜索或页面抓取。"""
        pending = self._pending_load
        self._pending_load = None
        if pending is None:
            return  # 已被超时放弃或重复触发
        gen, kind, req = pending
        if gen != self._load_gen:
            return  # 过期回调(期间又发起了新的导航)
        if kind == "page":
            self._handle_page_loaded(req, ok)
        else:
            self._on_loaded(ok)

    def _on_loaded(self, ok: bool):
        if not ok:
            log.warning("Page load failed")
            # 翻页中途加载失败:返回已聚合的部分结果(若有),而非清空
            partial = self._current.results if self._current is not None else []
            self._finish(partial)
            return
        log.info("Page loaded: %s", self._page.url().toString())
        self._poll_count = 0
        QTimer.singleShot(200, self._probe)

    # 各垂直域的"结果已渲染"探测选择器:web 沿用 li.b_algo,其余
    # 垂直域用各自卡片节点,避免在非 web 域白等满轮询上限。
    _PROBE_SELECTORS = {
        "web": "li.b_algo",
        "images": "a.iusc, img.mimg, div.imgpt img",
        "videos": "div.mc_vtvc, a.mc_vtvc_link",
        "news": "div.news-card, div.newsitem, li.newsitem, div.card_body, div.item",
    }
    # 垂直域网格异步加载慢,轮询上限比 web 宽松(每轮 200ms)。
    _MAX_POLLS_WEB = 10
    _MAX_POLLS_VERT = 22
    _POLL_MS = 200

    def _max_polls(self) -> int:
        stype = getattr(self._current, "stype", "web")
        return self._MAX_POLLS_WEB if stype == "web" else self._MAX_POLLS_VERT

    def _probe_js(self) -> str:
        stype = getattr(self._current, "stype", "web")
        sel = self._PROBE_SELECTORS.get(stype, self._PROBE_SELECTORS["web"])
        return "document.querySelectorAll(" + json.dumps(sel) + ").length"

    def _probe(self):
        self._poll_count += 1
        self._page.runJavaScript(self._probe_js(), 0, self._on_probe)

    def _on_probe(self, n):
        n = int(n) if n else 0
        if n > 0:
            self._extract()
        elif self._poll_count < self._max_polls():
            QTimer.singleShot(self._POLL_MS, self._probe)
        else:
            log.warning("No results after %d polls, extracting anyway",
                        self._poll_count)
            self._extract()

    def _extract(self):
        stype = getattr(self._current, "stype", "web")
        script = _EXTRACT_JS_BY_TYPE.get(stype, _EXTRACT_JS)
        self._page.runJavaScript(script, 0, self._on_results)

    def _on_results(self, data):
        req = self._current
        assert req is not None
        payload = _parse_js(data)
        if isinstance(payload, dict):
            results = payload.get("results") or []
            next_url = payload.get("next") or ""
        else:  # 旧格式纯数组(兼容)
            results = payload
            next_url = ""
        added = 0
        for r in results:
            if "link" in r:
                r["link"] = _decode_bing_redirect(r["link"])
            link = r.get("link") or ""
            if link:
                if link in req.seen_links:
                    continue  # 跨页重复,跳过
                req.seen_links.add(link)
            req.results.append(r)
            added += 1
        req.pages += 1

        # 自动翻页:已聚合不足 count、本页有新增、未达页数上限。
        # 优先跟随 SERP 自家下一页链接(带 FORM 签名,浏览器自然行为);
        # SERP 明确无下一页链接时,以 Bing 侧信号为准终止。
        cfg = _TYPE_CONFIG.get(getattr(req, "stype", "web"), _TYPE_CONFIG["web"])
        need_pages = max(1, math.ceil(req.count / cfg["page_size"]))
        max_pages = min(_MAX_PAGES_HARD, need_pages + 2)
        if (added > 0
                and len(req.results) < req.count
                and req.pages < max_pages):
            if not next_url:
                # 首屏有时不渲染分页栏;先按 first 偏移兜底试一页,
                # 若仍无新增会在下一轮 added==0 处自然终止。
                if req.pages == 1 and req.count > cfg["page_size"]:
                    nf = req.first + cfg["page_size"]
                    log.info(
                        "No next-page link; trying first=%d fallback [%s]",
                        nf, req.stype,
                    )
                    QTimer.singleShot(
                        _PAGE_TURN_DELAY_MS,
                        lambda: self._navigate(nf, ""),
                    )
                    return
                log.info(
                    "No next-page link on SERP; stopping [%s] aggregation "
                    "at %d results (requested %d)",
                    req.stype, len(req.results), req.count,
                )
            else:
                log.info(
                    "Aggregating [%s]: %d/%d results after page %d, "
                    "following SERP next-page link",
                    req.stype, len(req.results), req.count, req.pages,
                )
                QTimer.singleShot(
                    _PAGE_TURN_DELAY_MS,
                    lambda: self._navigate(None, next_url),
                )
                return
        elif added == 0 and req.pages > 1:
            log.info(
                "Next page yielded no new results; stopping "
                "aggregation at %d results (requested %d)",
                len(req.results), req.count,
            )

        if req.pages > 1:
            log.info(
                "Aggregation done: %d results over %d pages "
                "(requested %d)",
                len(req.results), req.pages, req.count,
            )
        self._finish(req.results[: req.count])

    def _finish(self, results: list[dict]):
        assert self._current is not None
        req = self._current
        self._current = None
        req.results = results
        req.done.set()
        _, _, mode = _resolve_ensearch()
        log.info(
            "Query '%s' [%s] -> %d results (%s)",
            req.query, getattr(req, "stype", "web"), len(results), mode,
        )
        for i, r in enumerate(results, 1):
            log.info(
                "  [%d] %s | %s",
                i, r.get("title", ""), r.get("link", ""),
            )

    # ── Firecrawl 兼容:通用页面抓取(与搜索共用引擎) ─────────────
    def _start_page(self):
        """处理一个 _PageRequest:导航到任意 URL 并提取内容。"""
        req = self._current
        assert req is not None and getattr(req, "kind", "") == "page"
        self._last_search_time = time.monotonic()
        log.info("Scraping page: %s", req.url)
        # 看门狗:超时后强制完成,防 loadFinished 永不到来卡死引擎
        self._page_watchdog.start(int((req.timeout + 15.0) * 1000))
        self._begin_load(req.url, "page", req)

    def _handle_page_loaded(self, req, ok: bool):
        if not ok:
            req.error = "Page load failed"
            self._finish_page()
            return
        log.info("Page loaded: %s", self._page.url().toString())
        wait_ms = min(max(int(req.wait_for), 0), 5000)
        token = req.token
        QTimer.singleShot(
            _PAGE_SETTLE_MS + wait_ms,
            lambda: self._extract_page(token),
        )

    def _extract_page(self, token: int):
        req = self._current
        if (req is None or getattr(req, "kind", "") != "page"
                or req.token != token):
            return  # 过期回调(看门狗已放弃该请求)
        self._page.runJavaScript(
            _EXTRACT_PAGE_JS, 0,
            lambda data, t=token: self._on_page_extracted(t, data),
        )

    def _on_page_extracted(self, token: int, data):
        req = self._current
        if (req is None or getattr(req, "kind", "") != "page"
                or req.token != token):
            return  # 过期回调
        payload = _parse_js(data)
        if isinstance(payload, dict) and payload.get("html"):
            req.result = payload
            req.result.setdefault("url", req.url)
        else:
            req.error = "Failed to extract page content"
        self._finish_page()

    def _on_page_watchdog(self):
        req = self._current
        if req is None or getattr(req, "kind", "") != "page":
            return
        log.warning("Page watchdog fired (load too slow): %s", req.url)
        self._finish_page(error="Request Timeout")

    def _finish_page(self, error: str | None = None):
        req = self._current
        if req is None or getattr(req, "kind", "") != "page":
            return
        self._current = None
        self._pending_load = None
        self._load_gen += 1  # 作废可能在途的 loadFinished 回调
        self._page_watchdog.stop()
        if error and not req.error:
            req.error = error
        log.info("Page scrape done: %s (error=%s)",
                 req.url, req.error or "none")
        req.done.set()


def scrape_bing(query: str, count: int = 10, stype: str = "web",
                market: str = "", safe: str = "") -> list[dict]:
    """Enqueue a search request and block until results are ready.

    ``stype`` selects the Bing vertical: ``web`` / ``images`` / ``videos`` /
    ``news``.  When ``count`` exceeds the single-page size of that vertical,
    the engine automatically paginates (following the SERP's own next-page
    link, falling back to ``first=`` offsets) and aggregates deduplicated
    results until ``count`` is satisfied, the SERP is exhausted, or the page
    cap is reached.
    """
    stype = _norm_type(stype)
    req = _SearchRequest(query, count, stype=stype, market=market, safe=safe)
    _search_queue.put(req)
    page_size = _TYPE_CONFIG[stype]["page_size"]
    pages_needed = max(1, math.ceil(count / page_size))
    # 每多翻一页预留 12s(导航 + DOM 探测 + 翻页延时),上限 180s
    timeout = min(30 + 12 * (pages_needed - 1), 180)
    if not req.done.wait(timeout=timeout):
        log.warning("Search timed out: '%s' [%s]", query, stype)
    return req.results


def search_all_types(query: str, count: int = 10,
                     market: str = "", safe: str = "") -> dict[str, list[dict]]:
    """依次跑全部垂直域,返回 ``{type: [...results]}``。

    引擎是单页串行的,这里顺序执行以避免并发争用同一 WebEnginePage;
    单个类型失败不影响其余类型(异常吞掉并记录为空列表)。
    """
    out: dict[str, list[dict]] = {}
    for t in SEARCH_TYPES:
        try:
            out[t] = scrape_bing(query, count, stype=t,
                                 market=market, safe=safe)
        except Exception:  # noqa: BLE001 - 单类型失败降级为空
            log.exception("search_all_types failed for %s", t)
            out[t] = []
    return out


def scrape_page(url: str, wait_for: int = 0,
                timeout: float = 45.0) -> _PageRequest:
    """Enqueue a page-scrape request and block until it is ready.

    Firecrawl 兼容层核心原语:用与搜索相同的 QtWebEngine 无头内核
    渲染任意 URL,返回页面元数据/HTML/链接/图片(见 _EXTRACT_PAGE_JS)。
    调用方负责检查 ``req.error`` 与 ``req.result``。
    """
    req = _PageRequest(url, wait_for, timeout)
    _task_queue.put(req)
    if not req.done.wait(timeout=min(max(timeout, 5.0), 120.0) + 20.0):
        if not req.error:
            req.error = "Request Timeout"
        log.warning("Page scrape timed out: %s", url)
    return req


def _format_results_markdown(results: list[dict], stype: str = "web") -> str:
    """Render search results to concise Markdown for MCP text output.

    Handles all verticals: web snippets, image thumbnails, video duration /
    channel and news source / date.
    """
    if not results:
        return "No results found."

    lines: list[str] = []
    for idx, item in enumerate(results, 1):
        title = (item.get("title") or "").strip() or "(untitled)"
        link = (item.get("link") or "").strip()
        snippet = " ".join((item.get("snippet") or "").split())
        media = item.get("media") or (
            "image" if stype == "images"
            else "video" if stype == "videos"
            else "news" if stype == "news" else "web"
        )

        if media == "image":
            img = (item.get("image") or item.get("thumbnail") or "").strip()
            if img:
                lines.append(f"{idx}. ![{title}]({img})")
                lines.append(f"   * title: {title}")
            else:
                lines.append(f"{idx}. {title}")
            if link:
                lines.append(f"   * page: {link}")
            thumb = (item.get("thumbnail") or "").strip()
            if thumb and thumb != img:
                lines.append(f"   * thumbnail: {thumb}")
        elif media == "video":
            lines.append(f"{idx}. [{title}]({link})" if link else f"{idx}. {title}")
            if item.get("duration"):
                lines.append(f"   * duration: {item['duration']}")
            if snippet:
                lines.append(f"   * channel: {snippet}")
            thumb = (item.get("thumbnail") or "").strip()
            if thumb:
                lines.append(f"   * thumbnail: {thumb}")
        elif media == "news":
            lines.append(f"{idx}. [{title}]({link})" if link else f"{idx}. {title}")
            meta = " · ".join(
                x for x in ((item.get("source") or "").strip(),
                            (item.get("date") or "").strip()) if x
            )
            if meta:
                lines.append(f"   * {meta}")
            if snippet:
                lines.append(f"   * snippet: {snippet}")
        else:
            if link:
                lines.append(f"{idx}. [{title}]({link})")
            else:
                lines.append(f"{idx}. {title}")
            if snippet:
                lines.append(f"   * snippet: {snippet}")
        lines.append("")

    return "\n".join(lines).strip()


# ══════════════════════════════════════════════════════════════════
# Firecrawl API 兼容层(v1 + v2 双协议)
#
# 在既有 /search、/mcp 之上,额外暴露 Firecrawl 协议端点,使任何
# 支持"自定义 Firecrawl API Base URL"的客户端(OpenWebUI、Dify、
# LangChain、firecrawl-py 等)可以无改动接入本服务:
#   POST /v1/scrape   POST /v2/scrape    单页抓取 → markdown/html/links
#   POST /v1/crawl    POST /v2/crawl     站点爬取(异步 job)
#   GET  /v1/crawl/{id}  GET /v2/crawl/{id}   查询爬取进度/结果
#   POST /v1/crawl/{id}/cancel            取消爬取
#   POST /v1/map      POST /v2/map        站点链接发现(支持 site: 搜索)
#   POST /v1/search   POST /v2/search     Web 搜索(Bing 引擎)
#   POST /v1/batch/scrape  POST /v2/batch/scrape  批量抓取(异步 job)
# 详细协议差异(如 v1 crawl 的 current 字段、v2 map 的对象数组)
# 按 Firecrawl 官方文档实现。
# ══════════════════════════════════════════════════════════════════

_FC_MAX_CRAWL_PAGES = 20     # 自托管单任务抓取页数上限(引擎串行,保护上游)
_FC_SCRAPE_TIMEOUT = 45.0    # 单页抓取默认超时(秒)
_FC_SEARCH_SCRAPE_MAX = 5    # search 带 scrapeOptions 时最多抓取的结果数
_FC_DEFAULT_SEARCH_LIMIT = 5
_FC_JOB_TTL_SECONDS = 24 * 3600  # crawl/batch 任务结果保留时长


class _MainContentProbe(HTMLParser):
    """快速探测页面是否含主内容容器。

    <main>/<article>/[role=main]/常见内容 id 命中任一即认为存在,
    转换器据此进入"主内容模式"(剥离 nav/footer/aside 等外围)。
    """

    _MAIN_IDS = frozenset({
        "content", "main", "post", "post-content", "article",
        "article-body", "page-content", "main-content", "primary",
    })

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found = False

    def handle_starttag(self, tag, attrs):
        if self.found:
            return
        if tag in ("main", "article"):
            self.found = True
            return
        d = dict(attrs)
        if d.get("role") == "main" or d.get("id") in self._MAIN_IDS:
            self.found = True


class _HtmlToMarkdown(HTMLParser):
    """轻量 HTML→Markdown 转换器(标准库实现,零额外依赖)。

    设计取舍(服务于 Firecrawl markdown 格式兼容):
    - 支持:标题/段落/链接/图片/强调/行内代码/引用块/列表/表格/分隔线
    - main_mode 时只输出主内容容器,并跳过 nav/footer/aside/header/form
    - include/exclude 选择器支持 "tag"、".class"、"#id" 三种简化形式
    - <pre> 内容按原样保留在 ``` 围栏内(已知限制:输出后处理会折叠
      代码块内 3 个以上的连续空行)
    """

    _HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
    _SKIP_ALWAYS = frozenset({
        "script", "style", "noscript", "template", "svg", "head",
        "iframe", "canvas", "audio", "video", "object", "embed",
        "select", "textarea", "button", "input",
    })
    _SKIP_MAIN_ONLY = frozenset({"nav", "footer", "aside", "header", "form"})
    _BLOCKS = frozenset({
        "p", "div", "section", "article", "main", "figure", "figcaption",
        "details", "summary", "dt", "dd", "address", "fieldset", "center",
    })

    def __init__(self, main_mode: bool = False,
                 include_tags=None, exclude_tags=None):
        super().__init__(convert_charrefs=True)
        self._main_mode = main_mode
        self._include = self._norm_sel(include_tags)
        self._exclude = self._norm_sel(exclude_tags)
        self._parts: list[str] = []
        self._depth = 0
        self._skip_depth: int | None = None
        self._exclude_depth: int | None = None
        self._include_depth: int | None = None
        self._main_depth: int | None = None
        self._main_left = False
        self._in_pre = 0
        self._list_stack: list[tuple[str, int]] = []
        self._a_marks: list[tuple[int, str | None]] = []
        self._bq_marks: list[int] = []
        self._rows: list[list[str]] | None = None
        self._cells: list[str] | None = None
        self._cell: list[str] | None = None

    # -- 选择器归一化: "tag" / ".class" / "#id" --------------------
    @staticmethod
    def _norm_sel(sels) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for s in sels or []:
            s = (s or "").strip()
            if not s:
                continue
            if s.startswith("."):
                out.append(("class", s[1:]))
            elif s.startswith("#"):
                out.append(("id", s[1:]))
            else:
                tag = re.split(r"[.#]", s, 1)[0].strip().lower()
                if tag:
                    out.append(("tag", tag))
        return out

    def _match_sels(self, sels, tag: str, attrs) -> bool:
        if not sels:
            return False
        d = None
        for kind, val in sels:
            if kind == "tag":
                if tag == val:
                    return True
            else:
                if d is None:
                    d = dict(attrs)
                if kind == "id" and d.get("id") == val:
                    return True
                if (kind == "class"
                        and val in (d.get("class") or "").split()):
                    return True
        return False

    @staticmethod
    def _is_main_container(tag: str, attrs) -> bool:
        if tag in ("main", "article"):
            return True
        d = dict(attrs)
        return (d.get("role") == "main"
                or d.get("id") in _MainContentProbe._MAIN_IDS)

    def _active(self) -> bool:
        """当前文本是否应输出(未被跳过/排除,且在许可范围与主内容内)。"""
        if self._skip_depth is not None or self._exclude_depth is not None:
            return False
        if self._include:
            # 指定了 includeTags 时,仅匹配元素子树内可输出
            if self._include_depth is None:
                return False
            if self._depth < self._include_depth:
                return False
        if self._main_mode:
            if self._main_depth is None:
                return False  # 主内容容器之前的部分(header 等)
            return self._depth >= self._main_depth
        return True

    def _emit(self, text: str):
        if self._cell is not None:
            self._cell.append(text)
        else:
            self._parts.append(text)

    # -- 事件处理 --------------------------------------------------
    def handle_starttag(self, tag, attrs):
        self._depth += 1
        if self._skip_depth is None and (
                tag in self._SKIP_ALWAYS
                or (self._main_mode and tag in self._SKIP_MAIN_ONLY)):
            self._skip_depth = self._depth
            return
        if self._skip_depth is not None:
            return
        if (self._exclude_depth is None
                and self._match_sels(self._exclude, tag, attrs)):
            self._exclude_depth = self._depth
            return
        if self._exclude_depth is not None:
            return
        if (self._main_mode and self._main_depth is None
                and not self._main_left
                and self._is_main_container(tag, attrs)):
            self._main_depth = self._depth
        if (self._include_depth is None and self._include
                and self._match_sels(self._include, tag, attrs)):
            self._include_depth = self._depth
        if not self._active():
            return
        if self._in_pre:
            return  # pre 内的标签原样忽略,文本照收
        if tag == "pre":
            self._in_pre += 1
            self._emit("\n\n```\n")
        elif tag in self._HEADINGS:
            self._emit("\n\n" + "#" * self._HEADINGS[tag] + " ")
        elif tag == "br":
            self._emit("\n")
        elif tag == "hr":
            self._emit("\n\n---\n\n")
        elif tag == "blockquote":
            self._bq_marks.append(len(self._parts))
            self._emit("\n\n")
        elif tag in ("ul", "ol"):
            self._list_stack.append((tag, 0))
            self._emit("\n\n")
        elif tag == "li":
            marker = "-"
            if self._list_stack and self._list_stack[-1][0] == "ol":
                idx = self._list_stack[-1][1] + 1
                self._list_stack[-1] = ("ol", idx)
                marker = f"{idx}."
            indent = "  " * max(len(self._list_stack) - 1, 0)
            self._emit("\n" + indent + marker + " ")
        elif tag == "table":
            self._rows = []
        elif tag == "tr" and self._rows is not None:
            self._cells = []
        elif tag in ("td", "th") and self._cells is not None:
            self._cell = []
        elif tag == "a":
            d = dict(attrs)
            href = d.get("href") or None
            if href and href.startswith(
                    ("javascript:", "mailto:", "tel:", "data:")):
                href = None
            self._a_marks.append((len(self._parts), href))
        elif tag == "img":
            d = dict(attrs)
            src = d.get("src") or d.get("data-src") or ""
            alt = (d.get("alt") or "").strip()
            alt = alt.replace("[", "(").replace("]", ")")
            if src:
                self._emit(f"![{alt}]({src})")
        elif tag in ("strong", "b"):
            self._emit("**")
        elif tag in ("em", "i"):
            self._emit("*")
        elif tag in ("code", "kbd", "samp"):
            self._emit("`")
        elif tag in ("del", "s", "strike"):
            self._emit("~~")
        elif tag in self._BLOCKS:
            self._emit("\n\n")

    def handle_endtag(self, tag):
        if self._skip_depth is not None:
            if self._depth == self._skip_depth:
                self._skip_depth = None
            self._depth -= 1
            return
        if self._exclude_depth is not None:
            if self._depth == self._exclude_depth:
                self._exclude_depth = None
            self._depth -= 1
            return
        was_active = self._active()
        if was_active and self._in_pre:
            if tag == "pre":
                self._in_pre -= 1
                self._emit("\n```\n\n")
        elif was_active:
            if tag in self._HEADINGS:
                self._emit("\n\n")
            elif tag in ("ul", "ol"):
                if self._list_stack:
                    self._list_stack.pop()
                self._emit("\n\n")
            elif tag == "li":
                self._emit("\n")
            elif tag == "blockquote":
                if self._bq_marks:
                    mark = self._bq_marks.pop()
                    block = "".join(self._parts[mark:])
                    quoted = "\n".join(
                        ("> " + ln).rstrip()
                        for ln in block.split("\n")
                    )
                    self._parts[mark:] = [quoted]
            elif tag in ("td", "th") and self._cell is not None:
                text = "".join(self._cell).strip()
                text = text.replace("\n", " ").replace("|", "\\|")
                self._cell = None
                if self._cells is not None:
                    self._cells.append(text)
            elif tag == "tr" and self._cells is not None:
                if self._rows is not None and self._cells:
                    self._rows.append(self._cells)
                self._cells = None
            elif tag == "table" and self._rows is not None:
                self._emit(self._render_table(self._rows))
                self._rows = None
            elif tag == "a":
                if self._a_marks:
                    mark, href = self._a_marks.pop()
                    if href:
                        text = "".join(self._parts[mark:]).strip()
                        text = " ".join(text.split()) or href
                        self._parts[mark:] = [f"[{text}]({href})"]
            elif tag in ("strong", "b"):
                self._emit("**")
            elif tag in ("em", "i"):
                self._emit("*")
            elif tag in ("code", "kbd", "samp"):
                self._emit("`")
            elif tag in ("del", "s", "strike"):
                self._emit("~~")
            elif tag in self._BLOCKS:
                self._emit("\n\n")
        self._depth -= 1
        if self._main_depth is not None and self._depth < self._main_depth:
            # 离开主内容容器:其后内容(footer 等)不再输出
            self._main_left = True
            self._main_depth = None
        if (self._include_depth is not None
                and self._depth < self._include_depth):
            self._include_depth = None

    def handle_data(self, data):
        if not data:
            return
        if (self._skip_depth is not None
                or self._exclude_depth is not None or not self._active()):
            return
        if self._in_pre:
            self._emit(data)
            return
        if not data.strip():
            if self._cell is None:
                self._emit(" ")
            return
        self._emit(data)

    @staticmethod
    def _render_table(rows: list[list[str]]) -> str:
        if not rows:
            return ""
        width = max(len(r) for r in rows)
        for r in rows:
            r.extend([""] * (width - len(r)))
        lines = ["| " + " | ".join(rows[0]) + " |"]
        lines.append("|" + "|".join([" --- "] * width) + "|")
        for r in rows[1:]:
            lines.append("| " + " | ".join(r) + " |")
        return "\n\n" + "\n".join(lines) + "\n\n"

    def getvalue(self) -> str:
        text = "".join(self._parts)
        text = re.sub(r"[ \t]+\n", "\n", text)
        text = re.sub(r"[ \t]{2,}", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()


def _html_to_markdown(html: str, only_main_content: bool = True,
                      include_tags=None, exclude_tags=None) -> str:
    """将 HTML 转为 Markdown;only_main_content 且存在主容器时自动聚焦。"""
    if not html:
        return ""
    main_mode = bool(only_main_content)
    if main_mode:
        probe = _MainContentProbe()
        try:
            probe.feed(html)
            probe.close()
        except Exception:
            pass
        main_mode = probe.found
    conv = _HtmlToMarkdown(
        main_mode=main_mode,
        include_tags=include_tags,
        exclude_tags=exclude_tags,
    )
    try:
        conv.feed(html)
        conv.close()
    except Exception as exc:  # 解析异常时降级为剥标签的纯文本
        log.warning("Markdown conversion failed, falling back: %s", exc)
        text = re.sub(r"<[^>]+>", " ", html)
        return " ".join(text.split())[:20000]
    return conv.getvalue()


def _fc_parse_formats(raw) -> tuple[set[str], list[str]]:
    """解析 Firecrawl formats 参数(字符串或对象),返回 (支持集, 警告)。"""
    supported = {"markdown", "html", "rawHtml", "links", "images"}
    known_unsupported = {
        "screenshot", "json", "summary", "changeTracking", "branding",
        "product", "attributes", "rawBase64", "question", "highlights",
    }
    if raw is None:
        return {"markdown"}, []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return {"markdown"}, ["formats must be an array; using ['markdown']"]
    formats: set[str] = set()
    warnings: list[str] = []
    for item in raw:
        if isinstance(item, str):
            name = item
        elif isinstance(item, dict):
            name = item.get("type") or ""
        else:
            continue
        if name in supported:
            formats.add(name)
        elif name in known_unsupported:
            warnings.append(
                f"format '{name}' is not supported by this backend "
                f"and was ignored"
            )
        elif name:
            warnings.append(f"unknown format '{name}' ignored")
    if not formats:
        formats = {"markdown"}
    return formats, warnings


def _fc_document(result: dict, formats: set[str], only_main: bool,
                 include_tags=None, exclude_tags=None) -> dict:
    """由 _EXTRACT_PAGE_JS 的结果构造 Firecrawl scrape 文档对象。"""
    html = result.get("html") or ""
    doc: dict = {}
    if "markdown" in formats:
        doc["markdown"] = _html_to_markdown(
            html, only_main, include_tags, exclude_tags,
        )
    if "html" in formats:
        doc["html"] = html
    if "rawHtml" in formats:
        doc["rawHtml"] = html
    if "links" in formats:
        doc["links"] = result.get("links") or []
    if "images" in formats:
        doc["images"] = result.get("images") or []
    source_url = result.get("url") or ""
    doc["metadata"] = {
        "title": result.get("title") or "",
        "description": result.get("description") or "",
        "language": result.get("language") or "",
        "keywords": "",
        "sourceURL": source_url,
        "url": source_url,
        "statusCode": 200,
        "error": None,
    }
    return doc


def _clamp_int(value, lo: int, hi: int, default: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = default
    return max(lo, min(hi, n))


def _iso_utc(ts: float) -> str:
    return datetime.datetime.fromtimestamp(
        ts, tz=datetime.timezone.utc,
    ).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _registered_domain(host: str) -> str:
    parts = host.split(".")
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return host


class _CrawlJob:
    """一次 crawl/batch 异步任务(后台线程串行抓取)。"""

    __slots__ = (
        "id", "status", "queue", "seen", "results", "errors", "limit",
        "discovery", "seed_host", "seed_domain", "allow_external",
        "allow_subdomains", "include_paths", "exclude_paths",
        "regex_on_full_url", "formats", "only_main", "include_tags",
        "exclude_tags", "wait_for", "cancel", "created_at", "expires_at",
    )

    def __init__(self, seed_urls, *, discovery: bool, limit: int,
                 allow_external: bool, allow_subdomains: bool,
                 include_paths, exclude_paths, regex_on_full_url: bool,
                 formats: set[str], only_main: bool, include_tags,
                 exclude_tags, wait_for: int):
        self.id = str(uuid.uuid4())
        self.status = "scraping"
        self.queue = deque(seed_urls)
        self.seen: set[str] = set()
        self.results: list[dict] = []
        self.errors: list[dict] = []
        self.limit = limit
        self.discovery = discovery
        first_host = (urlparse(seed_urls[0]).hostname or "").lower() \
            if seed_urls else ""
        self.seed_host = first_host
        self.seed_domain = _registered_domain(first_host)
        self.allow_external = allow_external
        self.allow_subdomains = allow_subdomains
        self.include_paths = include_paths or []
        self.exclude_paths = exclude_paths or []
        self.regex_on_full_url = regex_on_full_url
        self.formats = formats
        self.only_main = only_main
        self.include_tags = include_tags
        self.exclude_tags = exclude_tags
        self.wait_for = wait_for
        self.cancel = threading.Event()
        self.created_at = time.time()
        self.expires_at = self.created_at + _FC_JOB_TTL_SECONDS


_crawl_jobs: dict[str, _CrawlJob] = {}
_crawl_jobs_lock = threading.Lock()

# 爬取时忽略的明显非页面资源后缀
_CRAWL_SKIP_EXT = (
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico", ".css",
    ".js", ".mjs", ".json", ".xml", ".zip", ".tar", ".gz", ".tgz",
    ".mp4", ".mp3", ".avi", ".mov", ".pdf", ".woff", ".woff2", ".ttf",
    ".eot", ".apk", ".exe", ".dmg",
)


def _gc_crawl_jobs():
    """清理过期与超量的历史任务(调用方需持锁)。"""
    now = time.time()
    for jid in [j for j, job in _crawl_jobs.items()
                if job.expires_at < now]:
        del _crawl_jobs[jid]
    while len(_crawl_jobs) > 100:
        oldest = min(_crawl_jobs.values(), key=lambda j: j.created_at)
        _crawl_jobs.pop(oldest.id, None)


def _crawl_link_allowed(link: str, job: _CrawlJob) -> bool:
    """判断链接是否可入爬取队列(域名范围 + 路径正则 + 资源过滤)。"""
    try:
        p = urlparse(link)
    except Exception:
        return False
    if p.scheme not in ("http", "https") or not p.hostname:
        return False
    host = p.hostname.lower()
    if host != job.seed_host:
        if (job.allow_subdomains
                and host.endswith("." + job.seed_domain)):
            pass
        elif job.allow_external:
            pass
        else:
            return False
    if p.path.lower().endswith(_CRAWL_SKIP_EXT):
        return False
    target = link if job.regex_on_full_url else (p.path or "/")
    try:
        for pat in job.include_paths:
            if not re.search(pat, target):
                return False
        for pat in job.exclude_paths:
            if re.search(pat, target):
                return False
    except re.error:
        return False
    return True


def _crawl_worker(job: _CrawlJob):
    """后台串行抓取:每页经由引擎队列(自动遵守 SEARCH_INTERVAL)。"""
    log.info("Crawl job %s started (limit=%d, discovery=%s)",
             job.id, job.limit, job.discovery)
    while not job.cancel.is_set():
        if not job.queue or len(job.results) >= job.limit:
            break
        url = job.queue.popleft()
        if url in job.seen:
            continue
        job.seen.add(url)
        req = scrape_page(url, wait_for=job.wait_for,
                          timeout=_FC_SCRAPE_TIMEOUT)
        if req.error or not req.result:
            job.errors.append(
                {"url": url, "error": req.error or "scrape failed"},
            )
            continue
        job.results.append(_fc_document(
            req.result, job.formats, job.only_main,
            job.include_tags, job.exclude_tags,
        ))
        if job.discovery:
            for link in req.result.get("links") or []:
                if len(job.seen) + len(job.queue) >= job.limit:
                    break
                if link not in job.seen and _crawl_link_allowed(link, job):
                    job.queue.append(link)
    job.status = "cancelled" if job.cancel.is_set() else "completed"
    log.info("Crawl job %s %s (%d pages, %d errors)",
             job.id, job.status, len(job.results), len(job.errors))


def _start_crawl_job(seed_urls, *, discovery: bool = True, limit: int = 10,
                     allow_external: bool = False, allow_subdomains: bool = False,
                     include_paths=None, exclude_paths=None,
                     regex_on_full_url: bool = False, formats=None,
                     only_main: bool = True, include_tags=None,
                     exclude_tags=None, wait_for: int = 0) -> _CrawlJob:
    seeds = [u.strip() for u in seed_urls if isinstance(u, str) and u.strip()]
    job = _CrawlJob(
        seeds, discovery=discovery, limit=limit,
        allow_external=allow_external, allow_subdomains=allow_subdomains,
        include_paths=include_paths, exclude_paths=exclude_paths,
        regex_on_full_url=regex_on_full_url,
        formats=formats or {"markdown"}, only_main=only_main,
        include_tags=include_tags, exclude_tags=exclude_tags,
        wait_for=wait_for,
    )
    with _crawl_jobs_lock:
        _gc_crawl_jobs()
        _crawl_jobs[job.id] = job
    threading.Thread(target=_crawl_worker, args=(job,), daemon=True).start()
    return job


def _fc_get_job(job_id: str) -> _CrawlJob | None:
    with _crawl_jobs_lock:
        return _crawl_jobs.get(job_id)


class SearchHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        log.info(fmt, *args)

    def _check_auth(self) -> bool:
        """Validate Bearer token if API_KEY is configured.

        Returns True if the request is authorized.
        When API_KEY is empty (default), all requests are allowed.
        401 响应体采用 Firecrawl 兼容格式(success/error),
        同时支持 Firecrawl v1 风格的 ?api_key= 查询参数。
        """
        if not API_KEY:
            return True
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            token = auth[7:].strip()
            if token == API_KEY:
                return True
        _, _, query = self.path.partition("?")
        if query:
            if parse_qs(query).get("api_key", [""])[0] == API_KEY:
                return True
        self._send_json(
            {"success": False, "error": "Unauthorized: Invalid token"}, 401,
        )
        return False

    def _send_json(self, data, status: int = 200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_empty(self, status: int = 204):
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_mcp_result(self, request_id, result):
        self._send_json({"jsonrpc": "2.0", "id": request_id, "result": result})

    def _send_mcp_error(self, request_id, code: int, message: str, data=None):
        error = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        self._send_json({"jsonrpc": "2.0", "id": request_id, "error": error})

    def _read_json_body(self) -> dict | None:
        length = int(self.headers.get("Content-Length", 0))
        if length == 0:
            self._send_json({"error": "empty body"}, 400)
            return None
        try:
            return json.loads(self.rfile.read(length))
        except json.JSONDecodeError:
            self._send_json({"error": "invalid JSON"}, 400)
            return None

    # ---- 第三方搜索引擎兼容格式(SearXNG / Bing Web Search API) ----

    @staticmethod
    def _qs_query_count(query: str) -> tuple[str, int]:
        """Parse ``q``/``query`` and ``count``/``limit`` from a query string."""
        qs = parse_qs(query)
        q = (qs.get("q") or qs.get("query") or [""])[0]
        c = _clamp_int(
            (qs.get("count") or qs.get("limit") or ["5"])[0], 1, 100, 5,
        )
        return q.strip(), c

    @staticmethod
    def _qs_request(query: str) -> dict:
        """Parse a full search request (query/count/type/market/safe)."""
        qs = parse_qs(query)
        q = (qs.get("q") or qs.get("query") or [""])[0].strip()
        c = _clamp_int(
            (qs.get("count") or qs.get("limit") or ["5"])[0], 1, 100, 5,
        )
        t = (qs.get("type") or qs.get("vertical")
             or qs.get("categories") or ["web"])[0]
        mkt = (qs.get("mkt") or qs.get("market") or [""])[0]
        safe = (qs.get("safe_search") or qs.get("adlt") or [""])[0]
        return {"query": q, "count": c, "type": t,
                "market": mkt, "safe": safe}

    @staticmethod
    def _to_searxng(results: list[dict], query: str,
                    stype: str = "web") -> dict:
        """Map internal results to the SearXNG web JSON schema."""
        n = len(results)
        category = {
            "images": "images", "videos": "videos", "news": "news",
        }.get(stype, "general")
        items: list[dict] = []
        for i, r in enumerate(results):
            url = r.get("link") or r.get("url") or ""
            item = {
                "title": r.get("title") or "",
                "url": url,
                "content": r.get("snippet") or "",
                "engine": "bing",
                "score": round((n - i) / n, 4) if n else 0.0,
                "category": category,
                "position": i + 1,
                "thumbnail": r.get("thumbnail") or "",
                "img_src": r.get("image") or "",
            }
            if r.get("duration"):
                item["length"] = r["duration"]
            if r.get("source"):
                item["author"] = r["source"]
            if r.get("date"):
                item["publishedDate"] = r["date"]
            items.append(item)
        return {
            "query": query,
            "number_of_results": n,
            "results": items,
            "answers": [],
            "corrections": [],
            "infoboxes": [],
            "suggestions": [],
            "unresponsive_engines": [],
        }

    @staticmethod
    def _to_bing_api(results: list[dict], query: str,
                     stype: str = "web") -> dict:
        """Map internal results to the Bing Web/Image/Video/News API v7 shape."""
        web_search_url = f"{BING_BASE_URL}/search?q={quote_plus(query)}"
        base = {
            "queryContext": {"originalQuery": query},
        }
        values: list[dict] = []
        for i, r in enumerate(results):
            url = r.get("link") or r.get("url") or ""
            values.append({
                "id": f"{web_search_url}#result{i + 1}",
                "name": r.get("title") or "",
                "url": url,
                "displayUrl": url,
                "snippet": r.get("snippet") or "",
                "position": i + 1,
            })

        if stype == "images":
            imgs = []
            for i, r in enumerate(results):
                imgs.append({
                    "name": r.get("title") or "",
                    "webSearchUrl": f"{web_search_url}#image{i + 1}",
                    "thumbnailUrl": r.get("thumbnail") or "",
                    "contentUrl": r.get("image") or "",
                    "hostPageUrl": r.get("link") or "",
                })
            base["_type"] = "Images"
            base["images"] = {
                "totalEstimatedMatches": len(results),
                "value": imgs,
            }
            return base
        if stype == "videos":
            vids = []
            for i, r in enumerate(results):
                vids.append({
                    "name": r.get("title") or "",
                    "webSearchUrl": f"{web_search_url}#video{i + 1}",
                    "thumbnailUrl": r.get("thumbnail") or "",
                    "contentUrl": r.get("link") or "",
                    "duration": r.get("duration") or "",
                    "publisher": [{"name": r.get("snippet") or ""}]
                    if r.get("snippet") else [],
                })
            base["_type"] = "Videos"
            base["videos"] = {
                "totalEstimatedMatches": len(results),
                "value": vids,
            }
            return base
        if stype == "news":
            news = []
            for i, r in enumerate(results):
                news.append({
                    "name": r.get("title") or "",
                    "url": r.get("link") or "",
                    "description": r.get("snippet") or "",
                    "provider": [{"name": r.get("source") or ""}]
                    if r.get("source") else [],
                    "datePublished": r.get("date") or "",
                    "position": i + 1,
                })
            base["_type"] = "News"
            base["news"] = {
                "totalEstimatedMatches": len(results),
                "value": news,
            }
            return base

        base["_type"] = "SearchResponse"
        base["webPages"] = {
            "webSearchUrl": web_search_url,
            "totalEstimatedMatches": len(results),
            "value": values,
        }
        return base

    def _handle_format(self, fmt: str, query: str, count: int,
                       stype: str = "web", market: str = "",
                       safe: str = "") -> None:
        """Run a Bing search and render it in the requested compatible format."""
        query = query.strip()
        if not query:
            self._send_json({"error": "query is required"}, 400)
            return
        count = _clamp_int(count, 1, 100, 5)
        stype = _norm_type(stype)
        raw = (stype or "web").lower()
        results = scrape_bing(query, count, stype, market, safe)
        log.info("Format=%s [%s] search: '%s' -> %d results",
                 fmt, raw, query, len(results))
        if fmt == "searxng":
            self._send_json(self._to_searxng(results, query, stype))
        else:
            self._send_json(self._to_bing_api(results, query, stype))

    @staticmethod
    def _mcp_tools() -> list[dict]:
        return [
            {
                "name": "search_bing",
                "description": (
                    "Search Bing across all verticals — web pages, images, videos "
                    "and news. Returns structured results (title, URL, snippet; "
                    "images also carry image/thumbnail URLs, videos carry duration "
                    "and channel, news carries source and date). When `count` "
                    "exceeds one SERP page the service automatically follows Bing's "
                    "own next-page links and aggregates deduplicated results until "
                    "`count` is met or Bing runs out of results. Use `type: \"all\"` "
                    "to query every vertical at once."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "Search query string.",
                        },
                        "count": {
                            "type": "integer",
                            "description": (
                                "Target number of results (1-100). Values above one "
                                "SERP page trigger automatic pagination. Defaults to 5."
                            ),
                            "minimum": 1,
                            "maximum": 100,
                            "default": 5,
                        },
                        "type": {
                            "type": "string",
                            "description": (
                                "Bing vertical: web (default), images, videos, news, "
                                "or all to query every vertical."
                            ),
                            "enum": ["web", "images", "videos", "news", "all"],
                            "default": "web",
                        },
                        "market": {
                            "type": "string",
                            "description": (
                                "Optional Bing market, e.g. zh-CN or en-US. "
                                "Defaults to the server's cookie/geo-derived market."
                            ),
                        },
                        "safe_search": {
                            "type": "string",
                            "description": "Adult content filter level.",
                            "enum": ["off", "moderate", "strict"],
                        },
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
                "_meta": {
                    "anthropic/maxResultSizeChars": _MCP_MAX_RESULT_CHARS,
                },
            }
        ]

    def _mcp_call_search_bing(self, params: dict) -> dict:
        name = params.get("name")
        if name != "search_bing":
            raise ValueError("unknown tool name")

        arguments = params.get("arguments", {})
        if not isinstance(arguments, dict):
            raise ValueError("arguments must be an object")

        query = arguments.get("query")
        if not isinstance(query, str):
            raise ValueError("arguments.query must be a string")
        query = query.strip()
        if not query:
            raise ValueError("arguments.query is required")

        count = arguments.get("count", 5)
        if isinstance(count, str) and count.strip().isdigit():
            count = int(count.strip())
        if not isinstance(count, int) or isinstance(count, bool):
            raise ValueError("arguments.count must be an integer")
        if count < 1 or count > 100:
            raise ValueError("arguments.count must be in range [1, 100]")

        raw_type = arguments.get("type", arguments.get("vertical", "web"))
        raw_type = str(raw_type or "web").strip().lower()
        all_mode = raw_type == "all"
        stype = _norm_type(raw_type)

        market = arguments.get("market", "")
        market = market.strip() if isinstance(market, str) else ""
        safe = arguments.get("safe_search", arguments.get("adlt", ""))
        safe = safe.strip().lower() if isinstance(safe, str) else ""
        if safe not in ("off", "moderate", "strict"):
            safe = ""

        if all_mode:
            log.info("MCP search_bing[all]: query='%s', count=%d",
                     query, count)
            groups = search_all_types(query, count, market, safe)
            sections: list[str] = []
            for t in SEARCH_TYPES:
                items = groups.get(t) or []
                sections.append(
                    f"## {t} ({len(items)})\n\n"
                    + _format_results_markdown(items, t)
                )
            text = "\n\n".join(sections)
            total = sum(len(v or []) for v in groups.values())
            return {
                "content": [{"type": "text", "text": text}],
                "structuredContent": {
                    "query": query,
                    "type": "all",
                    "count": count,
                    "total": total,
                    "groups": groups,
                },
                "isError": False,
            }

        log.info("MCP search_bing[%s]: query='%s', count=%d",
                 stype, query, count)
        results = scrape_bing(query, count, stype, market, safe)
        markdown = _format_results_markdown(results, stype)

        return {
            "content": [{"type": "text", "text": markdown}],
            "structuredContent": {
                "query": query,
                "type": stype,
                "count": count,
                "returned": len(results),
                "results": results,
            },
            "isError": False,
        }

    def _handle_mcp(self):
        length = int(self.headers.get("Content-Length", 0))
        if length == 0:
            self._send_mcp_error(None, -32600, "Invalid Request", {"reason": "empty body"})
            return

        try:
            body = json.loads(self.rfile.read(length))
        except json.JSONDecodeError:
            self._send_mcp_error(None, -32700, "Parse error")
            return

        if not isinstance(body, dict):
            self._send_mcp_error(None, -32600, "Invalid Request")
            return

        has_id = "id" in body
        request_id = body.get("id")
        method = body.get("method")
        params = body.get("params", {})

        if body.get("jsonrpc") != "2.0" or not isinstance(method, str) or not method:
            self._send_mcp_error(request_id if has_id else None, -32600, "Invalid Request")
            return

        if not isinstance(params, dict):
            if has_id:
                self._send_mcp_error(request_id, -32602, "Invalid params", {"reason": "params must be an object"})
            else:
                self._send_empty()
            return

        # Ignore JSON-RPC notifications unless explicitly needed.
        if not has_id:
            self._send_empty()
            return

        if method == "initialize":
            self._send_mcp_result(
                request_id,
                {
                    "protocolVersion": _MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {
                        "name": "guiless-bing-search",
                        "version": "0.4.0",
                    },
                },
            )
            return

        if method == "ping":
            self._send_mcp_result(request_id, {})
            return

        if method == "notifications/initialized":
            self._send_mcp_result(request_id, {})
            return

        if method == "tools/list":
            self._send_mcp_result(request_id, {"tools": self._mcp_tools()})
            return

        if method == "tools/call":
            try:
                result = self._mcp_call_search_bing(params)
            except ValueError as e:
                self._send_mcp_error(request_id, -32602, "Invalid params", {"reason": str(e)})
                return
            self._send_mcp_result(request_id, result)
            return

        self._send_mcp_error(request_id, -32601, "Method not found")

    # ── Firecrawl 兼容端点(v1 + v2 双协议) ───────────────────────

    def _fc_error(self, status: int, message: str, **extra):
        """Firecrawl 统一错误响应:{"success": false, "error": "..."}。"""
        payload = {"success": False, "error": message}
        payload.update(extra)
        self._send_json(payload, status)

    def _fc_read_body(self) -> dict | None:
        """读取 JSON 请求体,错误响应用 Firecrawl 格式。"""
        length = int(self.headers.get("Content-Length", 0))
        if length == 0:
            self._fc_error(400, "Bad Request",
                           details={"reason": "empty body"})
            return None
        try:
            data = json.loads(self.rfile.read(length))
        except json.JSONDecodeError:
            self._fc_error(400, "Bad Request",
                           details={"reason": "invalid JSON"})
            return None
        if not isinstance(data, dict):
            self._fc_error(400, "Bad Request",
                           details={"reason": "body must be a JSON object"})
            return None
        return data

    @staticmethod
    def _fc_require_url(body: dict) -> tuple[str, str | None]:
        """校验 url 字段,返回 (url, error)。error 为 None 表示通过。"""
        url = body.get("url")
        if not isinstance(url, str) or not url.strip():
            return "", "Invalid URL: the url field is required"
        target = url.strip()
        parsed = urlparse(target)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return "", "Invalid URL: an absolute http(s) URL is required"
        return target, None

    def _fc_scrape(self, version: int):
        """POST /v1|v2/scrape:单页抓取 → markdown/html/rawHtml/links/images。"""
        body = self._fc_read_body()
        if body is None:
            return
        target, err = self._fc_require_url(body)
        if err:
            return self._fc_error(400, err)
        formats, warnings = _fc_parse_formats(body.get("formats"))
        only_main = body.get("onlyMainContent", True)
        if not isinstance(only_main, bool):
            only_main = True
        wait_for = _clamp_int(body.get("waitFor", 0), 0, 5000, 0)
        timeout_ms = _clamp_int(body.get("timeout", 60000), 1000, 120000,
                                60000)
        req = scrape_page(target, wait_for=wait_for,
                          timeout=timeout_ms / 1000.0)
        if req.error:
            status = 408 if "timeout" in req.error.lower() else 502
            return self._fc_error(status, f"Scrape failed: {req.error}")
        doc = _fc_document(req.result or {}, formats, only_main,
                           body.get("includeTags") or [],
                           body.get("excludeTags") or [])
        payload = {"success": True, "data": doc}
        if warnings:
            payload["warning"] = "; ".join(warnings)
        log.info("Firecrawl v%d scrape: %s -> %d chars markdown",
                 version, target, len(doc.get("markdown") or ""))
        self._send_json(payload)

    def _fc_crawl(self, version: int):
        """POST /v1|v2/crawl:启动异步站点爬取任务。"""
        body = self._fc_read_body()
        if body is None:
            return
        target, err = self._fc_require_url(body)
        if err:
            return self._fc_error(400, err)
        raw_limit = body.get("limit", 10)
        limit = _clamp_int(raw_limit, 1, _FC_MAX_CRAWL_PAGES, 10)
        warnings = []
        if isinstance(raw_limit, int) and raw_limit > _FC_MAX_CRAWL_PAGES:
            warnings.append(
                f"limit capped at {_FC_MAX_CRAWL_PAGES} pages "
                f"on this self-hosted backend",
            )
        include_paths = [p for p in (body.get("includePaths") or [])
                         if isinstance(p, str) and p]
        exclude_paths = [p for p in (body.get("excludePaths") or [])
                         if isinstance(p, str) and p]
        for pat in include_paths + exclude_paths:
            try:
                re.compile(pat)
            except re.error:
                return self._fc_error(
                    400, f"Bad Request: invalid regex pattern: {pat}",
                )
        scrape_options = body.get("scrapeOptions") or {}
        if not isinstance(scrape_options, dict):
            scrape_options = {}
        formats, warn1 = _fc_parse_formats(scrape_options.get("formats"))
        warnings.extend(warn1)
        only_main = scrape_options.get("onlyMainContent", True)
        if not isinstance(only_main, bool):
            only_main = True
        wait_for = _clamp_int(scrape_options.get("waitFor", 0), 0, 5000, 0)
        job = _start_crawl_job(
            [target], discovery=True, limit=limit,
            allow_external=bool(body.get("allowExternalLinks", False)),
            allow_subdomains=bool(body.get("allowSubdomains", False)),
            include_paths=include_paths, exclude_paths=exclude_paths,
            regex_on_full_url=bool(body.get("regexOnFullURL", False)),
            formats=formats, only_main=only_main,
            include_tags=scrape_options.get("includeTags") or [],
            exclude_tags=scrape_options.get("excludeTags") or [],
            wait_for=wait_for,
        )
        payload = {
            "success": True,
            "id": job.id,
            "url": f"/v{version}/crawl/{job.id}",
        }
        if warnings:
            payload["warning"] = "; ".join(warnings)
        self._send_json(payload)

    def _fc_crawl_status(self, version: int, job_id: str, query: str,
                         batch: bool = False):
        """GET /v1|v2/crawl/{id} 与 /v1|v2/batch/scrape/{id}:任务状态。

        v1 客户端读 current/v2 读 completed,两者都返回(超集)。
        """
        job = _fc_get_job(job_id)
        if job is None:
            return self._fc_error(404, f"Crawl job not found: {job_id}")
        qs = parse_qs(query or "")
        skip = _clamp_int(qs.get("skip", ["0"])[0], 0, 10**6, 0)
        limit = _clamp_int(qs.get("limit", ["1000"])[0], 1, 1000, 1000)
        total = max(len(job.seen) + len(job.queue), len(job.results))
        payload = {
            "success": True,
            "status": job.status,
            "current": len(job.results),      # v1 字段
            "completed": len(job.results),    # v2 字段
            "total": total,
            "creditsUsed": len(job.results),  # 自托管无信用概念,以页数计
            "expiresAt": _iso_utc(job.expires_at),
        }
        if job.status != "scraping":
            payload["data"] = job.results[skip: skip + limit]
            if skip + limit < len(job.results):
                base = "batch/scrape" if batch else "crawl"
                payload["next"] = (
                    f"/v{version}/{base}/{job.id}?skip={skip + limit}"
                )
        self._send_json(payload)

    def _fc_crawl_cancel(self, version: int, job_id: str):
        """POST /v1|v2/crawl/{id}/cancel 与 DELETE /v1|v2/crawl/{id}。"""
        job = _fc_get_job(job_id)
        if job is None:
            return self._fc_error(404, f"Crawl job not found: {job_id}")
        job.cancel.set()
        job.status = "cancelled"
        log.info("Crawl job %s cancelled", job_id)
        self._send_json({"success": True, "status": "cancelled"})

    def _fc_crawl_errors(self, version: int, job_id: str):
        """GET /v1|v2/crawl/errors/{id}:任务内单页错误列表。"""
        job = _fc_get_job(job_id)
        if job is None:
            return self._fc_error(404, f"Crawl job not found: {job_id}")
        self._send_json({"success": True, "errors": list(job.errors)})

    def _fc_map(self, version: int):
        """POST /v1|v2/map:站点链接发现。

        带 search 参数时用 Bing `site:` 检索(Firecrawl 同款行为);
        否则抓取种子页提取同域/子域链接。
        v1 返回字符串数组,v2 返回对象数组。
        """
        body = self._fc_read_body()
        if body is None:
            return
        target, err = self._fc_require_url(body)
        if err:
            return self._fc_error(400, err)
        limit = _clamp_int(body.get("limit", 100), 1, 200, 100)
        search = body.get("search")
        include_subdomains = body.get("includeSubdomains", True)
        if not isinstance(include_subdomains, bool):
            include_subdomains = True
        host = (urlparse(target).hostname or "").lower()
        domain = _registered_domain(host)

        entries: list[dict] = []
        if isinstance(search, str) and search.strip():
            results = scrape_bing(
                f"site:{host} {search.strip()}",
                count=min(limit, 30),
            )
            for r in results:
                link = r.get("link") or ""
                if not link:
                    continue
                entries.append({
                    "url": link,
                    "title": r.get("title") or "",
                    "description": r.get("snippet") or "",
                })
        else:
            req = scrape_page(target, timeout=_FC_SCRAPE_TIMEOUT)
            if req.error:
                status = 408 if "timeout" in req.error.lower() else 502
                return self._fc_error(status,
                                      f"Map failed: {req.error}")
            seed_host = (urlparse(target).hostname or "").lower()
            for link in req.result.get("links") or []:
                if len(entries) >= limit:
                    break
                try:
                    lh = (urlparse(link).hostname or "").lower()
                except Exception:
                    continue
                if lh == seed_host or (
                        include_subdomains
                        and lh.endswith("." + domain)):
                    entries.append({"url": link})
        if version == 1:
            self._send_json({"success": True,
                             "links": [e["url"] for e in entries]})
        else:
            self._send_json({"success": True, "links": entries})

    def _fc_search(self, version: int):
        """POST /v1|v2/search:Bing Web 搜索。

        v2: data 按 sources 分组(本后端仅支持 web);
        v1: data 为对象数组(markdown/metadata)。
        带 scrapeOptions 时逐条抓取结果页(上限 _FC_SEARCH_SCRAPE_MAX)。
        """
        body = self._fc_read_body()
        if body is None:
            return
        query = body.get("query")
        if not isinstance(query, str) or not query.strip():
            return self._fc_error(
                400, "Bad Request", details={"query": "query is required"},
            )
        limit = _clamp_int(body.get("limit", _FC_DEFAULT_SEARCH_LIMIT),
                           1, 30, _FC_DEFAULT_SEARCH_LIMIT)
        warnings: list[str] = []

        sources = body.get("sources")
        if isinstance(sources, list) and sources:
            unsupported = [s for s in sources if s != "web"]
            if unsupported:
                warnings.append(
                    "sources " + str(unsupported)
                    + " are not supported; only 'web' results are returned",
                )
        if body.get("tbs"):
            warnings.append("tbs is not supported and was ignored")
        if body.get("categories"):
            warnings.append("categories are not supported and was ignored")

        # includeDomains/excludeDomains → Bing site:/-site: 语法
        include_domains = [d for d in (body.get("includeDomains") or [])
                           if isinstance(d, str) and d.strip()]
        exclude_domains = [d for d in (body.get("excludeDomains") or [])
                           if isinstance(d, str) and d.strip()]
        if include_domains and exclude_domains:
            return self._fc_error(
                400, "Bad Request",
                details={"includeDomains":
                         "includeDomains and excludeDomains are mutually "
                         "exclusive"},
            )
        q = query.strip()
        for d in include_domains[:5]:
            q += f" site:{d.strip()}"
        for d in exclude_domains[:5]:
            q += f" -site:{d.strip()}"

        # scrapeOptions(v2 顶层 / v1 searchOptions.scrapeOptions)
        scrape_options = body.get("scrapeOptions")
        if not isinstance(scrape_options, dict):
            legacy = body.get("searchOptions")
            if isinstance(legacy, dict):
                scrape_options = legacy.get("scrapeOptions")
            if not isinstance(scrape_options, dict):
                scrape_options = None

        results = scrape_bing(q, limit)
        log.info("Firecrawl v%d search: '%s' -> %d results",
                 version, q, len(results))

        if scrape_options is not None:
            formats, warn1 = _fc_parse_formats(
                scrape_options.get("formats"),
            )
            warnings.extend(warn1)
            only_main = scrape_options.get("onlyMainContent", True)
            if not isinstance(only_main, bool):
                only_main = True
            data: list[dict] = []
            scrape_budget = min(len(results), _FC_SEARCH_SCRAPE_MAX)
            if len(results) > scrape_budget:
                warnings.append(
                    f"scraped only the first {scrape_budget} results "
                    f"on this self-hosted backend",
                )
            for i, r in enumerate(results):
                item = {
                    "title": r.get("title") or "",
                    "description": r.get("snippet") or "",
                    "url": r.get("link") or "",
                }
                if i < scrape_budget and item["url"]:
                    preq = scrape_page(item["url"], timeout=_FC_SCRAPE_TIMEOUT)
                    if preq.result and not preq.error:
                        doc = _fc_document(
                            preq.result, formats, only_main,
                            scrape_options.get("includeTags") or [],
                            scrape_options.get("excludeTags") or [],
                        )
                        item.update(
                            {k: v for k, v in doc.items()
                             if k != "metadata"},
                        )
                        item["metadata"] = doc["metadata"]
                if "markdown" not in item:
                    item["markdown"] = (
                        f"[{item['title']}]({item['url']})\n\n"
                        f"{item['description']}"
                    )
                    item["metadata"] = {
                        "title": item["title"],
                        "description": item["description"],
                        "url": item["url"],
                        "sourceURL": item["url"],
                        "statusCode": 200,
                        "error": None,
                    }
                data.append(item)
            payload = {"success": True, "data": data}
        elif version >= 2:
            web = [
                {
                    "url": r.get("link") or "",
                    "title": r.get("title") or "",
                    "description": r.get("snippet") or "",
                    "position": i,
                }
                for i, r in enumerate(results, 1)
            ]
            payload = {"success": True, "data": {"web": web}}
        else:
            data = [
                {
                    "title": r.get("title") or "",
                    "description": r.get("snippet") or "",
                    "url": r.get("link") or "",
                    "markdown": (
                        f"[{r.get('title') or ''}]({r.get('link') or ''})"
                        f"\n\n{r.get('snippet') or ''}"
                    ),
                    "metadata": {
                        "title": r.get("title") or "",
                        "description": r.get("snippet") or "",
                        "url": r.get("link") or "",
                        "sourceURL": r.get("link") or "",
                        "statusCode": 200,
                        "error": None,
                    },
                }
                for r in results
            ]
            payload = {"success": True, "data": data}
        if warnings:
            payload["warning"] = "; ".join(warnings)
        self._send_json(payload)

    def _fc_batch_scrape(self, version: int):
        """POST /v1|v2/batch/scrape:批量抓取给定 URL 列表(异步 job)。"""
        body = self._fc_read_body()
        if body is None:
            return
        urls = body.get("urls")
        if not isinstance(urls, list) or not urls:
            return self._fc_error(
                400, "Bad Request: urls must be a non-empty array",
            )
        cleaned = []
        dropped = 0
        for u in urls:
            if not isinstance(u, str) or not u.strip():
                dropped += 1
                continue
            parsed = urlparse(u.strip())
            if (parsed.scheme not in ("http", "https")
                    or not parsed.hostname):
                dropped += 1
                continue
            cleaned.append(u.strip())
        if not cleaned:
            return self._fc_error(
                400, "Bad Request: no valid http(s) URLs given",
            )
        warnings = [f"{dropped} invalid URLs ignored"] if dropped else []
        if len(cleaned) > _FC_MAX_CRAWL_PAGES:
            warnings.append(
                f"urls capped at {_FC_MAX_CRAWL_PAGES} "
                f"on this self-hosted backend",
            )
            cleaned = cleaned[:_FC_MAX_CRAWL_PAGES]
        options = body.get("options")
        if not isinstance(options, dict):
            options = body
        formats, warn1 = _fc_parse_formats(options.get("formats"))
        warnings.extend(warn1)
        only_main = options.get("onlyMainContent", True)
        if not isinstance(only_main, bool):
            only_main = True
        job = _start_crawl_job(
            cleaned, discovery=False, limit=len(cleaned),
            formats=formats, only_main=only_main,
            include_tags=options.get("includeTags") or [],
            exclude_tags=options.get("excludeTags") or [],
            wait_for=_clamp_int(options.get("waitFor", 0), 0, 5000, 0),
        )
        payload = {
            "success": True,
            "id": job.id,
            "url": f"/v{version}/batch/scrape/{job.id}",
        }
        if warnings:
            payload["warning"] = "; ".join(warnings)
        self._send_json(payload)

    def do_GET(self):
        path, _, query = self.path.partition("?")
        path = path.rstrip("/") or "/"
        if path == "/health":
            self._send_json({"status": "ok"})
            return
        if not self._check_auth():
            return
        # Firecrawl 兼容:任务状态/错误查询
        m = re.fullmatch(r"/v([12])/crawl/errors/([^/]+)", path)
        if m:
            return self._fc_crawl_errors(int(m.group(1)), m.group(2))
        m = re.fullmatch(r"/v([12])/crawl/([^/]+)", path)
        if m:
            return self._fc_crawl_status(int(m.group(1)), m.group(2), query)
        m = re.fullmatch(r"/v([12])/batch/scrape/([^/]+)", path)
        if m:
            return self._fc_crawl_status(
                int(m.group(1)), m.group(2), query, batch=True,
            )
        # SearXNG / Bing API 兼容:GET 风格查询(支持 type/vertical/categories)
        if path in ("/searxng/search", "/searxng"):
            r = self._qs_request(query)
            return self._handle_format("searxng", r["query"], r["count"],
                                       r["type"], r["market"], r["safe"])
        if path in ("/bing/search", "/bing"):
            r = self._qs_request(query)
            return self._handle_format("bing", r["query"], r["count"],
                                       r["type"], r["market"], r["safe"])
        # 标准 SearXNG 客户端约定:GET /search?q=...&format=json
        # 返回 SearXNG web JSON(与 /searxng/search 同构),兼容不带路径前缀的接入。
        if path == "/search":
            r = self._qs_request(query)
            return self._handle_format("searxng", r["query"], r["count"],
                                       r["type"], r["market"], r["safe"])
        self._send_json({"error": "not found"}, 404)

    def do_DELETE(self):
        path, _, _query = self.path.partition("?")
        path = path.rstrip("/")
        if not self._check_auth():
            return
        # Firecrawl v2 风格:DELETE /v2/crawl/{id} 取消任务
        m = re.fullmatch(r"/v([12])/crawl/([^/]+)", path)
        if m:
            return self._fc_crawl_cancel(int(m.group(1)), m.group(2))
        self._send_json({"error": "not found"}, 404)

    def do_POST(self):
        path, _, _query = self.path.partition("?")
        path = path.rstrip("/") or "/"
        if not self._check_auth():
            return

        if path in ("/mcp", "/mcp/"):
            self._handle_mcp()
            return

        # Firecrawl 兼容端点(v1 + v2 双协议)
        fc_routes = {
            "/v1/scrape": (self._fc_scrape, 1),
            "/v2/scrape": (self._fc_scrape, 2),
            "/v1/crawl": (self._fc_crawl, 1),
            "/v2/crawl": (self._fc_crawl, 2),
            "/v1/map": (self._fc_map, 1),
            "/v2/map": (self._fc_map, 2),
            "/v1/search": (self._fc_search, 1),
            "/v2/search": (self._fc_search, 2),
            "/v1/batch/scrape": (self._fc_batch_scrape, 1),
            "/v2/batch/scrape": (self._fc_batch_scrape, 2),
        }
        if path in fc_routes:
            fn, ver = fc_routes[path]
            return fn(ver)
        m = re.fullmatch(r"/v([12])/crawl/([^/]+)/cancel", path)
        if m:
            return self._fc_crawl_cancel(int(m.group(1)), m.group(2))

        # SearXNG / Bing API 兼容:POST 风格查询(支持 type/vertical)
        if path in ("/searxng", "/searxng/"):
            body = self._read_json_body()
            if body is None:
                return
            q = str(body.get("query") or body.get("q") or "").strip()
            c = _clamp_int(body.get("count", body.get("limit", 5)), 1, 100, 5)
            t = body.get("type") or body.get("vertical") or "web"
            mkt = str(body.get("market") or body.get("mkt") or "")
            sf = str(body.get("safe_search") or "")
            return self._handle_format("searxng", q, c, t, mkt, sf)
        if path in ("/bing", "/bing/"):
            body = self._read_json_body()
            if body is None:
                return
            q = str(body.get("query") or body.get("q") or "").strip()
            c = _clamp_int(body.get("count", body.get("limit", 5)), 1, 100, 5)
            t = body.get("type") or body.get("vertical") or "web"
            mkt = str(body.get("market") or body.get("mkt") or "")
            sf = str(body.get("safe_search") or "")
            return self._handle_format("bing", q, c, t, mkt, sf)

        if path != "/search":
            self._send_json({"error": "not found"}, 404)
            return

        body = self._read_json_body()
        if body is None:
            return

        query = str(body.get("query") or body.get("q") or "").strip()
        count = body.get("count", body.get("limit", 5))
        if not query:
            self._send_json({"error": "query is required"}, 400)
            return
        if not isinstance(count, int) or count < 1:
            count = 5
        count = min(count, 100)
        raw_type = str(body.get("type") or body.get("vertical") or "web").lower()
        stype = _norm_type(raw_type)
        market = str(body.get("market") or body.get("mkt") or "")
        safe = str(body.get("safe_search") or "")
        log.info("Request: query='%s', count=%d, type=%s",
                 query, count, stype)
        if raw_type == "all":
            groups = search_all_types(query, count, market, safe)
            self._send_json({
                "query": query,
                "type": "all",
                "count": count,
                "total": sum(len(v or []) for v in groups.values()),
                "groups": groups,
            })
            return
        results = scrape_bing(query, count, stype, market, safe)
        self._send_json(results)


def _cookie_payload_to_dict(payload) -> dict[str, str]:
    """Convert a cookie payload to a ``{name: value}`` dict.

    Accepts either a JSON list of ``{name, value, domain, ...}`` entries (the
    usual Cookie-Editor / browser export) or a plain ``{name: value}`` dict.
    Entries whose domain does not reference ``bing`` are skipped.
    """
    out: dict[str, str] = {}
    if isinstance(payload, dict):
        for k, v in payload.items():
            if k and v is not None:
                out[str(k)] = str(v)
        return out
    if isinstance(payload, list):
        for entry in payload:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name")
            value = entry.get("value")
            domain = str(entry.get("domain", ""))
            if not name or value is None:
                continue
            if domain and "bing" not in domain:
                continue
            out[str(name)] = str(value)
    return out


def _load_exported_cookies() -> dict[str, str]:
    """Load cookies from BING_COOKIE_FILE / BING_COOKIE_JSON (array or dict)."""
    cookies: dict[str, str] = {}
    raw = ""
    if BING_COOKIE_FILE:
        try:
            with open(BING_COOKIE_FILE, "r", encoding="utf-8") as f:
                raw = f.read()
        except OSError as exc:
            log.warning("BING_COOKIE_FILE unreadable: %s", exc)
            raw = ""
    if BING_COOKIE_JSON:
        raw = BING_COOKIE_JSON
    if not raw.strip():
        return cookies
    try:
        payload = json.loads(raw)
        cookies.update(_cookie_payload_to_dict(payload))
    except json.JSONDecodeError:
        log.warning("BING_COOKIE_JSON/FILE is not valid JSON, ignored")
    return cookies


def _inject_cookies(profile: QWebEngineProfile) -> None:
    """Inject BING_U_COOKIE / BING_EXTRA_COOKIES / exported cookies."""
    cookies: dict[str, str] = {}
    # 浏览器导出的整包 Cookie(数组或字典),先并入;显式变量随后覆盖。
    cookies.update(_load_exported_cookies())
    if BING_EXTRA_COOKIES:
        try:
            extra = json.loads(BING_EXTRA_COOKIES)
            if isinstance(extra, dict):
                cookies.update(extra)
        except json.JSONDecodeError:
            log.warning("BING_EXTRA_COOKIES is not valid JSON, ignored")
    if BING_U_COOKIE:
        cookies["_U"] = BING_U_COOKIE

    store = profile.cookieStore()
    for name, value in cookies.items():
        c = QNetworkCookie(name.encode(), value.encode())
        c.setDomain(".bing.com")
        c.setPath("/")
        c.setSecure(True)
        store.setCookie(c)


def _build_profile(
    app: QApplication, profile_dir: str = "",
) -> QWebEngineProfile:
    """Create a persistent WebEngine profile with clean UA."""
    profile = QWebEngineProfile("bing-search", app)

    storage = profile_dir or _default_profile_dir()
    profile.setPersistentStoragePath(storage)
    profile.setCachePath(os.path.join(storage, "cache"))

    if USER_AGENT:
        profile.setHttpUserAgent(USER_AGENT)

    profile.setPersistentCookiesPolicy(
        QWebEngineProfile.PersistentCookiesPolicy.AllowPersistentCookies,
    )
    log.info("UA: %s", profile.httpUserAgent())
    log.info("Profile: %s", profile.persistentStoragePath())
    return profile


def main():
    parser = argparse.ArgumentParser(
        description="GUI-Less Bing Search",
    )
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    parser.add_argument(
        "--port", type=int, default=int(os.environ.get("PORT", "8765")),
    )
    parser.add_argument(
        "--u-cookie", default=None,
        help="Set _U cookie for Bing",
    )
    parser.add_argument(
        "--base-url", default=None,
        help="Bing base URL (default: https://www.bing.com)",
    )
    parser.add_argument(
        "--profile-dir", default=None,
        help="Custom profile directory (portable between machines)",
    )
    parser.add_argument(
        "--search-interval", type=float, default=None,
        help="Minimum seconds between searches (default: 1)",
    )
    parser.add_argument(
        "--api-key", default=None,
        help="API key for Bearer token authentication (optional)",
    )
    args = parser.parse_args()

    global BING_U_COOKIE, BING_BASE_URL, SEARCH_INTERVAL, API_KEY
    if args.u_cookie:
        BING_U_COOKIE = args.u_cookie
    if args.base_url:
        BING_BASE_URL = args.base_url.rstrip("/")
    if args.search_interval is not None:
        SEARCH_INTERVAL = args.search_interval
    if args.api_key is not None:
        API_KEY = args.api_key

    # Ensure XDG_DATA_HOME points to a writable directory before
    # QApplication / QWebEngineProfile constructors try to create
    # their default storage paths.  Under systemd DynamicUser=yes the
    # home is "/" and ~/.local/share is not writable.
    _storage = args.profile_dir or _default_profile_dir()
    os.makedirs(_storage, exist_ok=True)
    if "XDG_DATA_HOME" not in os.environ:
        os.environ["XDG_DATA_HOME"] = _storage

    app = QApplication(sys.argv)
    app.setApplicationName(_APP_NAME)

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: app.quit())
    _sig_timer = QTimer()
    _sig_timer.start(500)
    _sig_timer.timeout.connect(lambda: None)

    profile = _build_profile(app, _storage)
    _inject_cookies(profile)

    engine = BingEngine(profile)  # noqa: F841

    server = ThreadingHTTPServer((args.host, args.port), SearchHandler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()

    log.info("Listening on http://%s:%d", args.host, args.port)
    log.info(
        "  base: %s, ensearch: %s, interval: %.1fs, auth: %s",
        BING_BASE_URL,
        {"1": "intl", "0": "local"}.get(BING_ENSEARCH, "auto"),
        SEARCH_INTERVAL,
        "enabled" if API_KEY else "disabled",
    )
    log.info(
        "  endpoints: /search /health /mcp /searxng /bing "
        "+ Firecrawl-compatible /v1|v2/scrape crawl map search batch/scrape",
    )
    log.info(
        "  verticals: web / images / videos / news / all (auto-pagination)",
    )

    try:
        app.exec()
    finally:
        server.shutdown()
        server.server_close()
        log.info("Shutdown complete")


if __name__ == "__main__":
    main()

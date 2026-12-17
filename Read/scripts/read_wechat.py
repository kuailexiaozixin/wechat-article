# -*- coding: utf-8 -*-
"""读取微信公众号文章并输出 Markdown；同一 URL 前三层合计 6 次 HTTP，详见 Read/SKILL.md。"""
import argparse
import html as html_mod
from html.parser import HTMLParser
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

MIN_FULLTEXT_CHARS = 800          # 正文长度参考阈值（经验值，可 --min-chars 覆盖）；短文豁免见 __doc__
LAYER_TRIES = 2                   # 单层最多请求次数：1 次正常 + 1 次连接类异常补发
HTTP_MAX_PER_URL = 3 * LAYER_TRIES   # 第 1–3 层对同一个 URL 的请求上限；第 4 层走浏览器导航，不计入
HTTP_MAX_BYTES = 32 * 1024 * 1024     # 单次 HTTP 响应防御性上限；公众号页内联脚本/预加载常达数 MiB，4 MiB 会误伤
META_PREFIX_BYTES = 256 * 1024       # 超限页只读这段前缀解析 og:title 等元信息（页头足够）
CAPTCHA_MARKERS = ("wappoc_appmsgcaptcha", "环境异常", "完成验证后即可继续访问", "验证码拦截")

# UA 大版本数字刻意保留 120/124 不追稳定版（2026-12-05 调研定案）：
# 本脚本只发 User-Agent + Accept + Accept-Language 三头，不发 sec-ch-ua，
# 无「版本—头」配对对象；微信侧取证（ImChong PR #2699 2026-10-12 实测、
# skills_collection wechat-article-fetcher 2025-11-11）只认 MicroMessenger/
# 移动 UA 形态，未见「UA 大版本数字」作为拦截成败变量的证据。
# 峰窗外置浏览器 Edg/137 曾被搜狗挑战（wx-search 2026-09-12）——非本域名，
# 不在此放大。届时若实测被拦，按亲测形态换：优先 MicroMessenger UA，
# 次选纯 Chrome UA；换前先低频实测留证，不凭版本号臆测。
MOBILE_UA = ("Mozilla/5.0 (Linux; Android 13; SM-S901B) AppleWebKit/537.36 "
             "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36")
DESKTOP_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

# 换源兜底拿到的 URL 来自外部搜索结果页，属不可信输入：只放行 mp.weixin.qq.com。
# 这道门在 Read 侧独立实现，不依赖 Search/ 的内部函数——那边改版不能把本脚本的请求目标带歪。
FALLBACK_MP_HOSTS = ("mp.weixin.qq.com",)
FALLBACK_CANDIDATES = 3          # 换源最多试几个候选，避免把一次失败放大成连环请求


def safe_article_url(raw):
    """白名单校验：非 http(s)://mp.weixin.qq.com（无端口、无用户信息）一律置空。"""
    u = (raw or "").strip()
    if not u:
        return ""
    try:
        parts = urllib.parse.urlsplit(u)
        host, port = parts.hostname, parts.port
        user, password = parts.username, parts.password
    except ValueError:
        return ""
    if (parts.scheme not in ("http", "https")
            or host not in FALLBACK_MP_HOSTS
            or port is not None or user is not None or password is not None):
        return ""
    return u


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not safe_article_url(newurl):
            raise urllib.error.HTTPError(
                req.full_url, code, "重定向目标不在微信文章白名单", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _decode(raw, content_type=""):
    m = re.search(r"charset=([\w-]+)", content_type or "", re.I)
    order = ([m.group(1)] if m else []) + ["utf-8", "gbk"]
    for enc in order:
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", "replace")


def http_get(url, ua, extra=None, referer=None, timeout=25, tries=LAYER_TRIES, cookie_jar=None):
    """单层取页：连接类异常补 1 次，内容问题不在此重试。"""
    headers = {"User-Agent": ua, "Accept": "text/html,application/xhtml+xml,"
                                         "application/xml;q=0.9,*/*;q=0.8",
               "Accept-Language": "zh-CN,zh;q=0.9"}
    if referer:
        headers["Referer"] = referer
    headers.update(extra or {})
    handlers = [_SafeRedirectHandler()]
    if cookie_jar is not None:
        handlers.append(urllib.request.HTTPCookieProcessor(cookie_jar))
    opener = urllib.request.build_opener(*handlers)
    err = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with opener.open(req, timeout=timeout) as r:
                raw = r.read(HTTP_MAX_BYTES + 1)
                ct = r.headers.get("Content-Type", "")
                if len(raw) > HTTP_MAX_BYTES:
                    # 超限即判失败，但先用页头前缀取元信息（og:title 等在 <head>，256 KiB 足够）。
                    # 否则失败页贡献不了标题，--yuanbao 换源兜底的条件永远不满足。
                    prefix = _decode(raw[:META_PREFIX_BYTES], ct)
                    return {"error": "响应正文超过 %d MiB 上限（已截断，不重试）"
                            % (HTTP_MAX_BYTES // (1024 * 1024)),
                            "final_url": r.geturl(), "layer_ua": ua[:24],
                            "meta": parse_meta(prefix, url)}
                return {"html": _decode(raw, ct),
                        "final_url": r.geturl(), "layer_ua": ua[:24]}
        except urllib.error.HTTPError as e:
            return {"error": "%s: %s" % (type(e).__name__, e), "http_status": e.code}
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            err = e
            if attempt + 1 < tries:
                time.sleep(1.5)
    return {"error": "%s: %s" % (type(err).__name__, err)}


def layer1(url, timeout=25):
    return http_get(url, MOBILE_UA, timeout=timeout)


def layer2(url, timeout=25):
    import http.cookiejar
    jar = http.cookiejar.CookieJar()
    return http_get(url, DESKTOP_UA, cookie_jar=jar, timeout=timeout)      # Session 语义：cookie 随请求带


def layer3(url, timeout=25):
    return http_get(url, DESKTOP_UA, extra={
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,"
                  "image/webp,*/*;q=0.8",
        "Accept-Encoding": "identity",
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none", "Sec-Fetch-User": "?1",
        "Referer": "https://mp.weixin.qq.com/",
    }, timeout=timeout)


# ---------------- 第 4 层：CDP（按 Read/references/cdp-edge.md 固化的连接序列） ----------------

DEVTOOLS_ENV = "WX_EDGE_DEVTOOLS_PORT_FILE"


def devtools_port_candidates():
    """DevToolsActivePort 的默认位置按平台给出；win32 那条是本机实测，其余两条按
    Edge 的 profile 目录惯例给出且未跨平台实测，取不到时一律用 DEVTOOLS_ENV 指定。"""
    home = os.path.expanduser("~")
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
        return [os.path.join(local, "Microsoft", "Edge", "User Data", "DevToolsActivePort")]
    if sys.platform == "darwin":
        return [os.path.join(home, "Library", "Application Support",
                             "Microsoft Edge", "DevToolsActivePort")]
    cfg = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    return [os.path.join(cfg, "microsoft-edge", "DevToolsActivePort")]


def devtools_port_file():
    override = (os.environ.get(DEVTOOLS_ENV) or "").strip()
    if override:
        if not os.path.exists(override):
            raise RuntimeError("%s 指向的文件不存在: %s" % (DEVTOOLS_ENV, override))
        return override
    tried = devtools_port_candidates()
    for path in tried:
        if os.path.exists(path):
            return path
    raise RuntimeError("DevToolsActivePort 不存在（Edge 未运行或未开远程调试），已试: %s；"
                       "profile 不在默认位置时设 %s 指向该文件"
                       % (" | ".join(tried), DEVTOOLS_ENV))


def devtools_ws_url():
    port_file = devtools_port_file()
    with open(port_file, encoding="utf-8") as f:
        port = f.readline().strip()
        ws_path = f.readline().strip()      # 两行都要；只用端口连不上，UUID 每次重启都变
    if not port or not ws_path:
        raise RuntimeError("DevToolsActivePort 内容不完整（需两行：端口 + WebSocket 路径）")
    return "ws://127.0.0.1:%s%s" % (port, ws_path)


def cdp_get_html(url, timeout=40):
    try:
        import websocket
    except ImportError:
        raise RuntimeError("第 4 层需要 websocket-client（pip install websocket-client）")
    ws = websocket.create_connection(devtools_ws_url(), suppress_origin=True, timeout=timeout)
    tid = None
    try:
        state = {"id": 0}

        def cdp(method, params=None, session=None):
            state["id"] += 1
            mid = state["id"]
            msg = {"id": mid, "method": method, "params": params or {}}
            if session:
                msg["sessionId"] = session
            ws.send(json.dumps(msg))
            deadline = time.time() + timeout
            while time.time() < deadline:      # 关键坑：CDP 夹带事件消息，必须按 id 循环匹配
                got = json.loads(ws.recv())
                if got.get("id") == mid:
                    if got.get("error"):
                        raise RuntimeError("%s → %s" % (method, got["error"]))
                    return got.get("result", {})
            raise RuntimeError("CDP 响应超时（id=%d, method=%s）" % (mid, method))

        tid = cdp("Target.createTarget", {"url": url})["targetId"]
        cdp("Target.activateTarget", {"targetId": tid})
        sid = cdp("Target.attachToTarget", {"targetId": tid, "flatten": True})["sessionId"]

        def evaluate(expr):
            return cdp("Runtime.evaluate",
                       {"expression": expr, "returnByValue": True, "awaitPromise": True},
                       session=sid).get("result", {}).get("value")

        deadline = time.time() + timeout
        ready = ""
        while time.time() < deadline:
            ready = evaluate("document.readyState") or ""
            if ready == "complete" and _content_node_html(evaluate(
                    "document.documentElement.outerHTML") or ""):
                break
            time.sleep(1.0)
        html = evaluate("document.documentElement.outerHTML") or ""
        return {"html": html, "final_url": url, "ready_state": ready}
    finally:
        try:
            if tid:
                cdp("Target.closeTarget", {"targetId": tid})
        except Exception:
            pass  # 清理失败不能覆盖原始异常或已取到的正文。
        finally:
            try:
                ws.close()
            except Exception:
                pass  # 清理失败不能覆盖原始异常或已取到的正文。


# ---------------- 解析与质量门 ----------------

def _meta(html, prop, fallback_rx):
    m = re.search(r'<meta[^>]+property="%s"[^>]+content="([^"]*)"' % re.escape(prop), html)
    if not m:
        m = re.search(r'<meta[^>]+content="([^"]*)"[^>]+property="%s"' % re.escape(prop), html)
    if m:
        return html_mod.unescape(m.group(1)).strip()
    m = re.search(fallback_rx, html, re.S) if fallback_rx else None
    return html_mod.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else ""


def parse_meta(html, url):
    return {
        "source_url": url,
        "title": _meta(html, "og:title", r'<h1[^>]*id="activity-name"[^>]*>(.*?)</h1>'),
        "author": _meta(html, "og:article:author", r'<span[^>]*id="js_author_name"[^>]*>(.*?)</span>'),
        "account": _meta(html, "og:account_name", r'<strong[^>]*id="js_name"[^>]*>(.*?)</strong>'),
        "published": _meta(html, "article:published_time",
                           r'<em[^>]*id="js_publish_time"[^>]*>(.*?)</em>'),
        "cover": _meta(html, "og:image", ""),
        "digest": _meta(html, "og:description", ""),
    }


class _ContentNodeParser(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.html = html
        self.line_offsets = [0] + [m.end() for m in re.finditer("\n", html)]
        self.depth = 0
        self.start = None
        self.end = None

    def _offset(self):
        line, col = self.getpos()
        return self.line_offsets[line - 1] + col

    def handle_starttag(self, tag, attrs):
        if self.start is not None:
            if tag == "div":
                self.depth += 1
            return
        values = dict(attrs)
        classes = (values.get("class") or "").split()
        if tag == "div" and (values.get("id") == "js_content" or
                             "rich_media_content" in classes):
            self.start = self._offset()
            self.depth = 1

    def handle_endtag(self, tag):
        if self.start is None or tag != "div":
            return
        self.depth -= 1
        if self.depth == 0:
            close = self.html.find(">", self._offset())
            self.end = close + 1 if close >= 0 else None


def _content_node_html(html):
    parser = _ContentNodeParser(html)
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        return ""
    if parser.start is None or parser.end is None:
        return ""
    return html[parser.start:parser.end]


def extract_content(html):
    """返回 (content_html, mode)。bs4(html.parser) 优先；缺 bs4 时用标准库定位节点。"""
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        BeautifulSoup = None
    if BeautifulSoup is not None:
        soup = BeautifulSoup(html, "html.parser")
        node = soup.find(id="js_content") or soup.find(class_="rich_media_content")
        if node is None:
            return "", "bs4-no-node"
        return str(node), "bs4"
    node = _content_node_html(html)
    return (node, "regex-degraded") if node else ("", "no-node")


def clean_img_src(src):
    """去 wx_lazy 懒加载标记，保留 wx_fmt/wx_co/tp 等参数（动了会 403 或丢格式）。"""
    if not src:
        return src
    try:
        parts = urllib.parse.urlsplit(src)
        q = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query) if k != "wx_lazy"]
        return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(q)))
    except Exception:
        return src


def html_to_md(content_html):
    try:
        from bs4 import BeautifulSoup, NavigableString, Tag
    except ImportError:
        text = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", content_html, flags=re.S | re.I)
        text = re.sub(r"<[^>]+>", "\n", text)
        return html_mod.unescape(re.sub(r"\n{3,}", "\n\n", text).strip()) + "\n"
    soup = BeautifulSoup(content_html, "html.parser")

    def conv(el):
        if isinstance(el, NavigableString):
            return str(el)
        if not isinstance(el, Tag):
            return ""
        tag = el.name
        if tag in ("script", "style", "noscript", "svg", "mp-style-type"):
            return ""
        kids = "".join(conv(c) for c in el.children)
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            t = kids.strip()
            return ("\n%s %s\n" % ("#" * int(tag[1]), t)) if t else ""
        if tag in ("strong", "b"):
            return "**%s**" % kids.strip() if kids.strip() else ""
        if tag in ("em", "i"):
            return "*%s*" % kids.strip() if kids.strip() else ""
        if tag == "a":
            href, t = el.get("href", ""), kids.strip()
            return "[%s](%s)" % (t, href) if href and t else t
        if tag == "img":
            src = clean_img_src(el.get("data-src") or el.get("src") or "")
            return "\n![微信配图](%s)\n" % src if src and not src.startswith("data:") else ""
        if tag == "br":
            return "\n"
        if tag == "hr":
            return "\n---\n"
        if tag == "pre":
            code = el.get_text().strip("\n")
            return "\n```\n%s\n```\n" % code if code else ""
        if tag == "code":
            return "`%s`" % el.get_text() if el.get_text().strip() else ""
        if tag == "li":
            t = kids.strip().replace("\n", " ")
            return "- %s\n" % t if t else ""
        if tag in ("ul", "ol"):
            n = 0
            out = []
            for li in el.find_all("li", recursive=False):
                if tag == "ol":
                    n += 1
                    out.append("%d. %s" % (n, conv(li).strip().lstrip("- ")))
                else:
                    out.append(conv(li).rstrip("\n"))
            return "\n" + "\n".join(x for x in out if x.strip()) + "\n"
        if tag == "blockquote":
            inner = kids.strip()
            return "\n" + "\n".join("> " + ln for ln in inner.splitlines()) + "\n" if inner else ""
        if tag in ("p", "section", "div", "figure", "span", "td", "th", "tr", "table"):
            if tag in ("p", "section", "div", "figure"):
                t = kids.strip()
                return ("\n%s\n" % t) if t else ""
            return kids
        return kids

    md = conv(soup)
    md = re.sub(r"[ \t]+\n", "\n", md)
    md = re.sub(r"\n{3,}", "\n\n", md)
    return md.strip() + "\n"


def judge(meta, content_html, mode, min_chars):
    """质量门：返回 (ok, reason, chars)。"""
    if not content_html:
        return False, "正文节点缺失（可能命中验证墙或页面结构变更）", 0
    blob = content_html
    decoded_blob = html_mod.unescape(blob)
    hits = [k for k in CAPTCHA_MARKERS if k in blob or k in decoded_blob]
    if hits:
        return False, "命中验证墙标记：" + "、".join(hits), 0
    # 字数口径：与 html_to_md 一致，先剥离 script/style/注释再去标签，
    # 否则验证墙页把大段脚本塞进 js_content 会让字数虚高（百万级），
    # 质量门误判为合格正文，frontmatter 的 content_chars 也失去意义。
    stripped = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", blob, flags=re.S | re.I)
    stripped = re.sub(r"<!--.*?-->", "", stripped, flags=re.S)
    text = html_mod.unescape(re.sub(r"<[^>]+>", "", stripped))
    chars = len(re.sub(r"\s", "", text))
    if chars < min_chars:
        if meta["title"] and meta["published"]:
            return True, "短文豁免：%d 字 < %d，但标题/发布时间/正文节点齐备" % (
                chars, min_chars), chars
        return False, "正文仅 %d 字且缺标题或发布时间，判为未取到全文" % chars, chars
    return True, "", chars


def frontmatter(meta, layer, chars, note):
    lines = ["---"]
    for k in ("source_url", "title", "author", "account", "published", "cover", "digest"):
        lines.append("%s: %s" % (k, json.dumps(meta.get(k) or "", ensure_ascii=False)))
    lines.append('extract_layer: %s' % json.dumps(layer, ensure_ascii=False))
    lines.append('content_chars: %d' % chars)
    if note:
        lines.append('note: %s' % json.dumps(note, ensure_ascii=False))
    lines.append('fetched_at: %s' % json.dumps(time.strftime("%Y-%m-%d %H:%M:%S")))
    lines.append("---\n")
    return "\n".join(lines)


def read(url, min_chars=MIN_FULLTEXT_CHARS, use_cdp=True, max_layer=4, timeout=25,
         yuanbao_fallback=False, save_html=None):
    url = safe_article_url(url)
    if not url:
        return {"ok": False, "layer": None, "attempts": [], "markdown": "",
                "note": "文章 URL 不在白名单",
                "diag": ["[url] 已拒绝：URL 不在白名单，只允许 http(s)://mp.weixin.qq.com 文章链接，未发起请求"]}
    attempts, diag, last_meta = [], [], {}
    last_html = ""  # 供失败后 --save-html 存盘降级：最后一次拿到但没过门的 HTML
    layers = [("1-mobile-ua", layer1), ("2-desktop-session", layer2),
              ("3-full-headers", layer3)]
    for i, (name, fn) in enumerate(layers, 1):
        if i > max_layer:
            break
        resp = fn(url, timeout=timeout)
        if "error" in resp:
            # 超限页可能带前缀解析出的 meta，先累积，--yuanbao 兜底才拿得到标题。
            last_meta.update({k: v for k, v in (resp.get("meta") or {}).items() if v})
            attempts.append("%s: 网络失败 %s" % (name, resp["error"]))
            diag.append("[%s] 网络失败：%s" % (name, resp["error"]))
            continue
        attempts.append("%s: %d 字符页" % (name, len(resp["html"])))
        last_html = resp["html"]  # 记住这层 HTML，失败时可存盘离线解析
        meta = parse_meta(resp["html"], url)
        last_meta.update({k: v for k, v in meta.items() if v})
        content_html, mode = extract_content(resp["html"])
        ok, reason, chars = judge(meta, content_html, mode, min_chars)
        if ok:
            md = html_to_md(content_html)
            return {"ok": True, "meta": meta, "layer": name, "parse_mode": mode,
                    "chars": chars, "note": reason, "markdown": md,
                    "attempts": attempts, "diag": diag}
        diag.append("[%s] 未过质量门：%s" % (name, reason))
    if use_cdp and max_layer >= 4:
        try:
            resp = cdp_get_html(url, timeout=timeout)
        except Exception as e:
            # 不在这里 return：CDP 不可用是最常见的失败前提（本机没开 Edge 调试端口），
            # 提前返回会绕过下面的统一失败出口，连带把元宝换源兜底一并跳过。
            diag.append("[4-cdp] 不可用：%s" % e)
            resp = None
        if resp is not None:
            attempts.append("4-cdp: %d 字符页 (readyState=%s)" % (len(resp["html"]),
                                                                  resp.get("ready_state")))
            last_html = resp["html"]  # CDP 页也留作存盘降级候选
            meta = parse_meta(resp["html"], url)
            last_meta.update({k: v for k, v in meta.items() if v})
            content_html, mode = extract_content(resp["html"])
            ok, reason, chars = judge(meta, content_html, mode, min_chars)
            if ok:
                return {"ok": True, "meta": meta, "layer": "4-cdp", "parse_mode": mode,
                        "chars": chars, "note": reason, "markdown": html_to_md(content_html),
                        "attempts": attempts, "diag": diag}
            diag.append("[4-cdp] 未过质量门：%s" % reason)
    # 失败出口：带上已累积的元信息（供兜底判定）。
    # 离线降级：--save-html 指定时把最后一次取到的 HTML 落盘，之后可用 --fixture 离线解析；
    # 不把 HTML 放进返回结构，避免 --json 输出几 MB 原文。
    fail = {"ok": False, "layer": None, "attempts": attempts, "diag": diag,
            "markdown": "", "note": "四层均未取到合格正文", "meta": last_meta}
    if save_html and last_html:
        try:
            with open(save_html, "w", encoding="utf-8") as f:
                f.write(last_html)
            diag.append("[save-html] 已存 %d 字符页到 %s，可改用 --fixture 离线解析"
                        % (len(last_html), save_html))
        except OSError as e:
            diag.append("[save-html] 存盘失败：%s" % e)
    elif last_html:
        diag.append("[离线降级] 取页未过门但已拿到 %d 字符页；可用 --save-html 存盘后 "
                    "--fixture 离线解析（超大页走这条）" % len(last_html))
    # —— 元宝换源兜底：四层全失败且拿到标题时，去元宝搜同款文章链接再试一遍 ——
    # 仅顶层调用触发（递归调用传 yuanbao_fallback=False，避免回环）；默认关闭。
    if yuanbao_fallback and last_meta.get("title"):
        # 标题取自页面 og:title，可能带 &amp; 这类实体，搜索前还原成正常文字。
        title = html_mod.unescape(last_meta["title"]).strip()
        if not title:
            diag.append("[yuanbao] 标题还原后为空，跳过换源")
            return fail
        diag.append("[yuanbao] 四层失败，尝试用标题「%s」去元宝搜索换源" % title)
        try:
            yb_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "..", "..", "Search", "scripts")
            if yb_path not in sys.path:
                sys.path.insert(0, yb_path)
            import yuanbao_search as yb
            items, yb_notes = yb.search(title, want=FALLBACK_CANDIDATES)
            for n in (yb_notes or []):
                diag.append("[yuanbao] %s" % n)
        except Exception as e:
            diag.append("[yuanbao] 换源搜索异常：%s（回到原失败结论）" % e)
            return fail
        for rank, it in enumerate(items[:FALLBACK_CANDIDATES], 1):
            raw = it.get("resolved") or it.get("link")
            link = safe_article_url(raw)
            if not link:
                diag.append("[yuanbao] 候选 %d 链接非 mp.weixin.qq.com，已丢弃：%s"
                            % (rank, (raw or "")[:80]))
                continue
            diag.append("[yuanbao] 候选 %d：%s" % (rank, link))
            r2 = read(link, min_chars, use_cdp, max_layer, timeout,
                      yuanbao_fallback=False)
            if r2["ok"]:
                r2["note"] = (r2.get("note") or "") + \
                    "（元宝换源命中：标题「%s」，原链接 %s → %s）" % (title, url, link)
                r2["attempts"] = attempts + r2.get("attempts", [])
                r2["diag"] = diag + r2.get("diag", [])
                return r2
            diag.append("[yuanbao] 候选 %d 仍未取到正文" % rank)
        diag.append("[yuanbao] 候选均未能取到正文，回到原失败结论")
    return fail


def read_from_html(html, url, min_chars=MIN_FULLTEXT_CHARS):
    """离线解析入口（--fixture 与回归测试）：跳过网络层，只做解析 + 质量门。"""
    meta = parse_meta(html, url)
    content_html, mode = extract_content(html)
    ok, reason, chars = judge(meta, content_html, mode, min_chars)
    attempts = ["fixture: 本地页 %d 字符" % len(html)]
    if not ok:
        return {"ok": False, "layer": "fixture", "parse_mode": mode, "attempts": attempts,
                "diag": ["[fixture] 未过质量门：%s" % reason], "markdown": "", "note": reason}
    return {"ok": True, "meta": meta, "layer": "fixture", "parse_mode": mode,
            "chars": chars, "note": reason, "markdown": html_to_md(content_html),
            "attempts": attempts, "diag": []}


def main():
    ap = argparse.ArgumentParser(add_help=True, description=__doc__.splitlines()[0])
    ap.add_argument("url")
    ap.add_argument("-o", "--out", help="Markdown 输出路径（缺省打印到 stdout）")
    ap.add_argument("--json", action="store_true", help="输出结构化结果（含正文 Markdown）")
    ap.add_argument("--min-chars", type=int, default=MIN_FULLTEXT_CHARS)
    ap.add_argument("--no-cdp", action="store_true", help="跳过第 4 层 CDP")
    ap.add_argument("--layer", type=int, choices=(1, 2, 3, 4), default=4,
                    help="最多降到第几层（默认 4）")
    ap.add_argument("--timeout", type=int, default=25)
    ap.add_argument("--yuanbao", action="store_true",
                    help="四层失败时用标题去元宝搜索（so.qq.com 公众号频道）换源兜底，默认关")
    ap.add_argument("--fixture", help="离线解析本地已保存的文章页（不联网，回归测试用）")
    ap.add_argument("--save-html", help="取页失败时把最后一次拿到的 HTML 存到该路径，之后可用 --fixture 离线解析（超大页降级用）")
    args = ap.parse_args()

    if args.fixture:
        if args.yuanbao:
            print("NOTE --fixture 是离线解析，不联网，--yuanbao 已忽略", file=sys.stderr)
        try:
            with open(args.fixture, encoding="utf-8", errors="replace") as f:
                r = read_from_html(f.read(), args.url, args.min_chars)
        except OSError as e:
            print("ERR fixture 读取失败: %s: %s" % (type(e).__name__, e), file=sys.stderr)
            sys.exit(1)
    else:
        r = read(args.url, args.min_chars, not args.no_cdp, args.layer, args.timeout,
                 yuanbao_fallback=args.yuanbao, save_html=args.save_html)
    if r["ok"]:
        doc = frontmatter(r["meta"], r["layer"], r["chars"], r["note"]) + \
            "# %s\n\n%s" % (r["meta"]["title"] or "(无标题)", r["markdown"])
    else:
        doc = ""
    if args.json:
        out = dict(r)
        out["markdown"] = doc
        print(json.dumps(out, ensure_ascii=False, indent=2))
    elif args.out:
        try:
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(doc if r["ok"] else "读取失败\n" + "\n".join(r["diag"]) + "\n")
        except OSError as e:
            print("ERR 结果写入失败: %s: %s" % (type(e).__name__, e), file=sys.stderr)
            sys.exit(1)
        print("%s → %s" % ("OK" if r["ok"] else "FAIL", args.out))
    else:
        if r["ok"]:
            print(doc)
        for line in r["attempts"]:
            print("ATTEMPT", line, file=sys.stderr)
        for line in r["diag"]:
            print("DIAG", line, file=sys.stderr)
        if r["ok"]:
            if r["note"]:
                print("NOTE", r["note"], file=sys.stderr)
            print("LAYER %s · 正文 %d 字 · 解析 %s" % (r["layer"], r["chars"], r["parse_mode"]),
                  file=sys.stderr)
        else:
            print("FAIL 四层均未取到合格正文——超大页可用 --save-html <路径> 存盘后 "
                  "--fixture 离线解析；或按 Read/references/cdp-edge.md 确认 Edge 调试端口，"
                  "或加 --yuanbao 用标题去元宝换源、或改用 Search/ 换来源；勿对本 URL 继续重试。",
                  file=sys.stderr)
    sys.exit(0 if r["ok"] else 1)


if __name__ == "__main__":
    main()

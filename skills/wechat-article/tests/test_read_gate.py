# -*- coding: utf-8 -*-
"""read_wechat.py 质量门、降级判据与 Markdown 转换测试（离线，不联网）。

判定方向逐条对撞：正文缺失要 FAIL、验证墙要 FAIL、短文有标题+发布时间要放行、
短文缺发布时间要 FAIL。只测「取到了就算过」等于没测——四例里任何一例判反即报红。
"""
import importlib.util
import io
import json
import os
import sys
import types
import urllib.error
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")


def _load():
    path = os.path.join(HERE, os.pardir, "read", "scripts", "read_wechat.py")
    spec = importlib.util.spec_from_file_location("read_wechat", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _read_rel(*parts):
    """按磁盘真实名字读技能内文件（发布树把 write/read/Search 收成小写，此处两种布局都要能跑）。"""
    cur = os.path.normpath(os.path.join(HERE, os.pardir))
    for p in parts:
        hit = [n for n in os.listdir(cur) if n.lower() == p.lower()]
        if not hit:
            return ""
        cur = os.path.join(cur, hit[0])
    if not os.path.isfile(cur):
        return ""
    with io.open(cur, encoding="utf-8", errors="replace") as f:
        return f.read()


def _bs4_present():
    """探测 `html_to_md()` 会走哪条路径——它只 catch ImportError，这里也只听 ImportError，
    与脚本行为逐字对齐（装了 bs4 却 import 失败的机器会把异常抛成执行异常，不当成没装）。"""
    try:
        import bs4  # noqa: F401
        return True
    except ImportError:
        return False


def page(content_inner, title="测试标题", published="2026-04-18 09:30"):
    head = '<meta property="og:title" content="%s">' % title
    if published:
        head += '<meta property="article:published_time" content="%s">' % published
    return ('<html><head>%s</head><body><div id="js_content" style="visibility: hidden;">'
            '%s</div></body></html>' % (head, content_inner))


LONG = "<p>%s</p>" % ("排版是工程问题，不是审美问题。" * 60)     # 840 字 > 800 阈值
SHORT = "<p>只有一段话的短文。</p>"


def run():
    R = _load()
    fails = []
    url = "https://mp.weixin.qq.com/s/SAMPLE"

    # 1) 网络入口自身必须过白名单，不能只约束元宝换源候选。
    calls = []

    def fake_layer(target, timeout=25):
        calls.append(target)
        return {"error": "离线替身：不发起网络请求"}

    old_layers = (R.layer1, R.layer2, R.layer3)
    R.layer1 = R.layer2 = R.layer3 = fake_layer
    try:
        valid = R.read(url, use_cdp=False, max_layer=1)
        ck_valid = len(calls) == 1 and calls[0] == url
        if not ck_valid:
            fails.append("合法微信 URL 未进入第 1 层：%r" % (calls,))
        calls[:] = []
        for unsafe in ("https://evil.example/x", "https://mp.weixin.qq.com.evil.example/s?x=1",
                       "https://mp.weixin.qq.com:8080/s?x=1",
                       "https://user:pass@mp.weixin.qq.com/s?x=1",
                       "https://[mp.weixin.qq.com/s?x=1", "file:///etc/passwd"):
            result = R.read(unsafe, use_cdp=False, max_layer=4)
            if result["ok"] or calls or not any("白名单" in d for d in result["diag"]):
                fails.append("非白名单 URL 未在请求前拒绝：%r calls=%r diag=%r"
                             % (unsafe, calls, result.get("diag")))
        calls[:] = []
        try:
            bad_port = R.safe_article_url("https://mp.weixin.qq.com:bad/s?x=1")
        except Exception as exc:
            bad_port = "RAISED %s: %s" % (type(exc).__name__, exc)
        if bad_port != "":
            fails.append("非法端口未安全拒绝：%r" % (bad_port,))
    finally:
        R.layer1, R.layer2, R.layer3 = old_layers

    # 2) 重定向同样过白名单，且安全处理器必须接入真实 opener。
    handler_cls = getattr(R, "_SafeRedirectHandler", None)
    if handler_cls is None:
        fails.append("缺少重定向白名单处理器")
    else:
        handler = handler_cls()
        req = urllib.request.Request(url)
        redirected = handler.redirect_request(
            req, None, 302, "Found", {}, "https://mp.weixin.qq.com/s?next=1")
        if redirected is None or redirected.full_url != "https://mp.weixin.qq.com/s?next=1":
            fails.append("合法微信重定向被拦截：%r" % (redirected,))
        for target in ("https://evil.example/x", "https://mp.weixin.qq.com:8080/s"):
            try:
                handler.redirect_request(req, None, 302, "Found", {}, target)
                fails.append("非白名单重定向被放行：%s" % target)
            except urllib.error.HTTPError:
                pass

    class FakeResponse:
        headers = {"Content-Type": "text/html; charset=utf-8"}

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, size=-1):
            return b"<html></html>"

        def geturl(self):
            return url

    class FakeOpener:
        def open(self, req, timeout):
            return FakeResponse()

    handlers_seen = []

    def fake_build_opener(*handlers):
        handlers_seen.extend(handlers)
        return FakeOpener()

    with mock.patch.object(R.urllib.request, "build_opener", side_effect=fake_build_opener):
        R.http_get(url, R.MOBILE_UA)
    if handler_cls is None or not any(isinstance(h, handler_cls) for h in handlers_seen):
        fails.append("http_get 的 opener 未接入重定向白名单处理器")

    # 3) HTTP 错误不补发；连接类异常最多补一次，且最后一次失败后不再等待。
    class FailingOpener:
        def __init__(self, error):
            self.error = error
            self.calls = []

        def open(self, req, timeout):
            self.calls.append(timeout)
            raise self.error

    def run_failure(error):
        opener = FailingOpener(error)
        sleeps = []
        with mock.patch.object(R.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(R.time, "sleep", side_effect=sleeps.append):
            result = R.http_get(url, R.MOBILE_UA, timeout=7)
        return result, opener.calls, sleeps

    for status in (403, 503):
        error = urllib.error.HTTPError(url, status, "denied", {}, io.BytesIO())
        result, calls, sleeps = run_failure(error)
        if calls != [7] or sleeps or result.get("http_status") != status:
            fails.append("HTTP %d 未立即停止：calls=%r sleeps=%r result=%r"
                         % (status, calls, sleeps, result))
    for error in (urllib.error.URLError("connection reset"), TimeoutError("timed out")):
        result, calls, sleeps = run_failure(error)
        if calls != [7, 7] or sleeps != [1.5] or "error" not in result:
            fails.append("连接类异常补发纪律错误：%s calls=%r sleeps=%r result=%r"
                         % (type(error).__name__, calls, sleeps, result))

    # 4) HTTP 响应必须限量读取；超限按内容失败处理，不补发。
    body_limit = getattr(R, "HTTP_MAX_BYTES", 4 * 1024 * 1024)

    class BoundedOpener:
        def __init__(self, payload):
            self.payload = payload
            self.calls = []
            self.read_sizes = []

        def open(self, req, timeout):
            self.calls.append(timeout)
            outer = self

            class Response(FakeResponse):
                def read(self, size=-1):
                    outer.read_sizes.append(size)
                    return outer.payload if size < 0 else outer.payload[:size]

            return Response()

    for label, payload, should_fail in (
            ("恰好上限", b"a" * body_limit, False),
            ("超过上限", b"a" * (body_limit + 1), True)):
        opener = BoundedOpener(payload)
        sleeps = []
        with mock.patch.object(R.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(R.time, "sleep", side_effect=sleeps.append):
            result = R.http_get(url, R.MOBILE_UA, tries=2)
        if should_fail:
            if "error" not in result or "上限" not in result["error"]:
                fails.append("HTTP 超限响应未按失败处理：%r" % (result.get("error"),))
            if opener.calls != [25] or sleeps:
                fails.append("HTTP 超限内容被补发：calls=%r sleeps=%r" % (opener.calls, sleeps))
        elif "html" not in result or len(result["html"]) != body_limit:
            fails.append("恰好上限的 HTTP 响应被误拒：%r" % (result.get("error"),))
        if opener.read_sizes != [body_limit + 1]:
            fails.append("HTTP 未按上限 + 1 字节读取（%s）：%r" % (label, opener.read_sizes))

    # 5) --timeout 必须穿透前三层，不能只影响 CDP。
    http_timeouts = []

    def fake_http(target, ua, **kwargs):
        http_timeouts.append(kwargs.get("timeout"))
        return {"error": "离线替身"}

    old_http = R.http_get
    R.http_get = fake_http
    try:
        for layer in (R.layer1, R.layer2, R.layer3):
            try:
                layer(url, timeout=9)
            except TypeError as exc:
                fails.append("%s 不接受 timeout：%s" % (layer.__name__, exc))
    finally:
        R.http_get = old_http
    if http_timeouts != [9, 9, 9]:
        fails.append("前三层未把 timeout=9 传到 http_get：%r" % (http_timeouts,))

    layer_timeouts = []

    def timed_layer(target, timeout=25):
        layer_timeouts.append(timeout)
        return {"error": "离线替身"}

    old_layers = (R.layer1, R.layer2, R.layer3)
    R.layer1 = R.layer2 = R.layer3 = timed_layer
    try:
        R.read(url, use_cdp=False, max_layer=3, timeout=9)
    finally:
        R.layer1, R.layer2, R.layer3 = old_layers
    if layer_timeouts != [9, 9, 9]:
        fails.append("read() 未把 timeout=9 传给三层：%r" % (layer_timeouts,))

    # 6) 真实结构样本：应通过，且转成 Markdown 保留结构
    with open(os.path.join(FIX, "mp_article_sample.html"), encoding="utf-8") as f:
        sample = f.read()
    r = R.read_from_html(sample, url)
    if not r["ok"]:
        fails.append("合格样本被判失败：%s" % r["diag"])
    else:
        if r["chars"] < 800:
            fails.append("样本字数统计异常：%d" % r["chars"])
        md = r["markdown"]
        mode = r["parse_mode"]
        if _bs4_present():
            if mode != "bs4":
                fails.append("本机装了 bs4 但 parse_mode=%r，引擎选择与探测不符" % mode)
            for token, why in (("## 第一道：结构先于样式", "二级标题"),
                               ("- 每段一个论点", "无序列表"),
                               ("1. 先通读一遍", "有序列表"),
                               ("**验收标准**", "加粗"),
                               ("```\npython read/scripts", "代码块围栏"),
                               ("> 引用的官方文档", "引用块"),
                               ("![微信配图](https://mmbiz.qpic.cn/mmbiz_png/IMGSAMPLE/640?wx_fmt=png)",
                                "图片地址")):
                if token not in md:
                    fails.append("Markdown 缺少%s（未命中 %r）" % (why, token[:40]))
            print("Markdown 断言：bs4 路径（结构 7 项）")
        else:
            # 无 bs4 时 read/SKILL.md 承诺的是 regex-degraded「不产结构，只有段落文本」，
            # 那就判这条契约：既不许悄悄冒充 bs4，也不许把「没装 bs4」写成通过。
            if mode != "regex-degraded":
                fails.append("本机无 bs4 但 parse_mode=%r，未落到文档写明的降级路径" % mode)
            if "## 第一道" in md or "**验收标准**" in md:
                fails.append("regex 降级路径产出了 Markdown 结构，与 read/SKILL.md 的 "
                             "parse_mode 说明不符")
            for probe in ("第一道：结构先于样式", "每段一个论点"):
                if probe not in md:
                    fails.append("regex 降级路径连段落文本都缺：%r" % probe)
            if "![微信配图](" in md or "```" in md:
                fails.append("regex 降级路径产出了图片或代码块语法，与「只有段落文本」的说明不符")
            print("Markdown 断言：regex-degraded 路径（本机未装 bs4，结构断言不适用）")
        if "wx_lazy" in md:
            fails.append("图片地址未清掉 wx_lazy 懒加载参数")
        if "script" in md.lower() and "window." in md:
            fails.append("脚本内容混进正文")
        fm = R.frontmatter(r["meta"], r["layer"], r["chars"], r["note"])
        for k in ("source_url", "title", "author", "account", "published", "cover",
                  "digest", "extract_layer", "content_chars"):
            if ("%s:" % k) not in fm:
                fails.append("frontmatter 缺字段 %s" % k)
        if 'title: "公众号排版' not in fm:
            fails.append("frontmatter 标题取值错误：%s" % fm[:120])

    # 7) 无 bs4 时仍按真实 div 属性识别正文节点，不把相似属性或脚本字符串当正文。
    node_attrs = (
        'id="js_content"', "id='js_content'", "id=js_content",
        'class="rich_media_content"', "class='lead rich_media_content tail'",
        "class=rich_media_content")
    with mock.patch.dict(sys.modules, {"bs4": None}):
        for attrs in node_attrs:
            html = page(LONG).replace('id="js_content"', attrs)
            content, mode = R.extract_content(html)
            result = R.read_from_html(html, url, min_chars=20)
            if not content or mode != "regex-degraded" or not result["ok"]:
                fails.append("无 bs4 未识别正文属性 %s：mode=%r ok=%r diag=%r"
                             % (attrs, mode, result["ok"], result["diag"]))
        for label, attrs in (
                ("data-id 伪装", 'data-id="js_content"'),
                ("id 后缀伪装", 'id="js_content_extra"'),
                ("class 前缀伪装", 'class="not-rich_media_content"'),
                ("class 后缀伪装", 'class="rich_media_content_extra"'),
                ("非 div 节点", 'id="js_content"')):
            html = page(LONG).replace('id="js_content"', attrs)
            if label == "非 div 节点":
                html = html.replace("<div %s" % attrs, "<span %s" % attrs).replace("</div>", "</span>")
            content, mode = R.extract_content(html)
            if content:
                fails.append("无 bs4 把%s误认为正文：mode=%r content=%r"
                             % (label, mode, content[:80]))
        script_only = '<html><script>var markup = \'<div id="js_content">fake</div>\';</script></html>'
        content, mode = R.extract_content(script_only)
        if content:
            fails.append("无 bs4 把脚本字符串误认为正文：%r" % (content[:80],))
        entity_html = page("<p>甲 &amp; 乙</p>" + LONG)
        entity_result = R.read_from_html(entity_html, url, min_chars=20)
        if "甲 & 乙" not in entity_result["markdown"] or "&amp;" in entity_result["markdown"]:
            fails.append("无 bs4 正文 HTML 实体未解码：%r" % entity_result["markdown"][:80])

    # 8) 正文节点缺失 → FAIL
    r2 = R.read_from_html(page(LONG).replace('id="js_content"', 'id="other_content"'), url)
    if r2["ok"] or "正文节点缺失" not in " ".join(r2["diag"]):
        fails.append("正文节点缺失未判 FAIL：%s" % r2["diag"])

    # 9) 验证墙标记 → FAIL（即便页面很长）
    r3 = R.read_from_html(page(LONG + "<p>当前环境异常，完成验证后即可继续访问。</p>"), url)
    if r3["ok"] or "验证墙" not in " ".join(r3["diag"]):
        fails.append("验证墙标记未判 FAIL：%s" % r3["diag"])

    # 9a) 字数按解码后的可见字符计算，实体编码空白不能虚增正文长度。
    encoded_blank = '<div id="js_content">%s</div>' % ("&#32;" * 900)
    blank_ok, _, blank_chars = R.judge({"title": "", "published": ""}, encoded_blank,
                                       "bs4", R.MIN_FULLTEXT_CHARS)
    if blank_ok or blank_chars != 0:
        fails.append("实体编码空白被当成正文：ok=%r chars=%r" % (blank_ok, blank_chars))
    encoded_text = '<div id="js_content">%s</div>' % ("&#x7532;" * 900)
    text_ok, _, text_chars = R.judge({"title": "", "published": ""}, encoded_text,
                                     "bs4", R.MIN_FULLTEXT_CHARS)
    if not text_ok or text_chars != 900:
        fails.append("实体编码正文未被正确计数：ok=%r chars=%r" % (text_ok, text_chars))
    # 9b) script/style/注释不算正文：验证墙把大段脚本塞进 js_content 时，
    # 字数不得虚高（否则质量门误判、frontmatter content_chars 失真）。
    body_text = "真" * 60
    noisy = '<div id="js_content">%s<script>%s</script><style>%s</style><!--%s--></div>' % (
        body_text, "var x=1;" * 5000, "a{color:red}" * 5000, "注" * 5000)
    noisy_ok, _, noisy_chars = R.judge({"title": "t", "published": "p"}, noisy,
                                       "bs4", R.MIN_FULLTEXT_CHARS)
    if not noisy_ok or noisy_chars != 60:
        fails.append("script/style/注释虚增字数：ok=%r chars=%r（应为60）" % (
            noisy_ok, noisy_chars))
    encoded_marker = "".join("&#%d;" % ord(ch) for ch in "环境异常")
    marker_html = '<div id="js_content">%s%s</div>' % (encoded_marker, LONG)
    marker_ok, marker_reason, _ = R.judge(
        {"title": "测试标题", "published": "2026-04-18"}, marker_html, "bs4", 20)
    if marker_ok or "验证墙" not in marker_reason:
        fails.append("实体编码验证墙标记未判 FAIL：ok=%r reason=%r"
                     % (marker_ok, marker_reason))

    # 10) 短文 + 标题 + 发布时间 → 豁免放行
    r4 = R.read_from_html(page(SHORT), url)
    if not r4["ok"] or "短文豁免" not in r4["note"]:
        fails.append("短文豁免未生效：%s / %s" % (r4["ok"], r4["note"]))

    # 11) 短文 + 无发布时间 → FAIL（豁免不能变成无条件放行）
    r5 = R.read_from_html(page(SHORT, published=""), url)
    if r5["ok"]:
        fails.append("短文缺发布时间仍被判通过，豁免条件失效")

    # 12) 图片地址清洗：去 wx_lazy、留 wx_fmt/wx_co
    cleaned = R.clean_img_src("https://mmbiz.qpic.cn/a/640?wx_fmt=jpeg&wx_lazy=1&wx_co=1")
    if "wx_lazy" in cleaned or "wx_fmt=jpeg" not in cleaned or "wx_co=1" not in cleaned:
        fails.append("clean_img_src 清洗结果不符：%s" % cleaned)

    # 13) frontmatter 字符串必须可无损还原；引号、反斜杠、换行和制表符不能破坏 YAML。
    special_meta = {
        "source_url": "https://mp.weixin.qq.com/s?a=1&b=2",
        "title": '甲 "引号" & 乙', "author": "反斜杠 \\ 路径",
        "account": "第一行\n第二行", "published": "2026-11-27",
        "cover": "https://mmbiz.qpic.cn/a?wx_fmt=png&wx_co=1",
        "digest": "制表符\t保留",
    }
    special_note = '原文 "x" \\ y\n第二行'
    special_fm = R.frontmatter(special_meta, "fixture", 12, special_note)
    expected_fm = dict(special_meta, extract_layer="fixture", note=special_note)
    seen_fm = set()
    for line in special_fm.splitlines():
        if ": " not in line or line == "---":
            continue
        key, raw = line.split(": ", 1)
        if key not in expected_fm:
            continue
        seen_fm.add(key)
        try:
            value = json.loads(raw)
        except Exception as exc:
            fails.append("frontmatter %s 不是合法 JSON/YAML 字符串：%s" % (key, exc))
            continue
        if value != expected_fm[key]:
            fails.append("frontmatter %s 未无损保留：%r != %r" % (key, value, expected_fm[key]))
    if seen_fm != set(expected_fm):
        fails.append("frontmatter 特殊字符用例缺字段：%r" % (set(expected_fm) - seen_fm,))

    # 14) 阈值常量与文档一致（阈值漂移会让短文豁免悄悄改变语义）
    if R.MIN_FULLTEXT_CHARS != 800:
        fails.append("MIN_FULLTEXT_CHARS 已变为 %d，需同步脚本说明与测试"
                     % R.MIN_FULLTEXT_CHARS)

    # 15) CDP 前置检查：端口文件路径不写死单一平台，且取不到时给出明确原因
    saved = os.environ.pop(R.DEVTOOLS_ENV, None)
    try:
        # 15a) 环境变量指定路径优先于任何平台默认候选（跨平台可分发的唯一出口）
        tmp_port = os.path.join(os.environ.get("TEMP") or "/tmp",
                                "wx_test_devtools_port_%d.txt" % os.getpid())
        with io.open(tmp_port, "w", encoding="utf-8", newline="") as f:
            f.write("9222\n/devtools/browser/test-uuid\n")
        os.environ[R.DEVTOOLS_ENV] = tmp_port
        if R.devtools_port_file() != tmp_port:
            fails.append("%s 指向的文件未被优先采用" % R.DEVTOOLS_ENV)
        ws = R.devtools_ws_url()
        if ws != "ws://127.0.0.1:9222/devtools/browser/test-uuid":
            fails.append("devtools_ws_url 两行拼接结果不符：%s" % ws)
        os.remove(tmp_port)
        # 15b) 指定的文件不存在 → 报错要点名环境变量与路径，不能只报候选目录
        os.environ[R.DEVTOOLS_ENV] = tmp_port
        try:
            R.devtools_port_file()
            fails.append("指定的端口文件不存在时未报错")
        except Exception as e:
            if R.DEVTOOLS_ENV not in str(e) or tmp_port not in str(e):
                fails.append("报错未点名 %s 与路径：%s" % (R.DEVTOOLS_ENV, e))
        # 15c) 端口文件只有一行 → 必须报「内容不完整」，不能拼出一个缺路径的 ws 地址
        with io.open(tmp_port, "w", encoding="utf-8", newline="") as f:
            f.write("9222\n")
        os.environ[R.DEVTOOLS_ENV] = tmp_port
        try:
            ws = R.devtools_ws_url()
            fails.append("端口文件缺一行却返回了地址：%s" % ws)
        except Exception as e:
            if "内容不完整" not in str(e):
                fails.append("缺一行时的报错没说明是内容不完整：%s" % e)
        os.remove(tmp_port)
        # 15d) 未指定时按当前平台的候选找；候选全不存在 → 报错说明缺哪个前提
        os.environ.pop(R.DEVTOOLS_ENV)
        real_cands = R.devtools_port_candidates()
        if not any(os.path.exists(p) for p in real_cands):
            try:
                R.devtools_ws_url()
                fails.append("无端口文件时 devtools_ws_url 未报错")
            except Exception as e:
                if "Edge" not in str(e) and "DevToolsActivePort" not in str(e):
                    fails.append("报错未说明缺哪个前提：%s" % e)
        # 15e) 候选路径必须跟着当前平台走：非 win32 不得给出 AppData 那一条
        #     （按 sys.platform 现取现判，所以同一份判据在三种平台上都跑得动）
        saved_platform, R.sys.platform = R.sys.platform, "win32"
        try:
            win = R.devtools_port_candidates()
            R.sys.platform = "darwin"
            mac = R.devtools_port_candidates()
            R.sys.platform = "linux"
            lnx = R.devtools_port_candidates()
        finally:
            R.sys.platform = saved_platform
        if not any("User Data" in p for p in win):
            fails.append("win32 候选里没有 Edge 的 User Data 路径：%s" % win)
        for label, cands in (("darwin", mac), ("linux", lnx)):
            if any("AppData" in p or "User Data" in p for p in cands):
                fails.append("%s 平台给出了 Windows 路径：%s" % (label, cands))
            if not cands:
                fails.append("%s 平台没有候选路径" % label)
        # 三个平台必须给出三种形状：某一家的分支塌了（`if False`，或 win32 判据恒真）会让其中
        # 两行变相同，靠「两两不同」把它们揪出来
        if len({tuple(win), tuple(mac), tuple(lnx)}) != 3:
            fails.append("三个平台的候选路径没有两两不同，平台分支已塌：win32=%s darwin=%s linux=%s"
                         % (win, mac, lnx))
        if not any("Library" in p for p in mac):
            fails.append("darwin 候选里没有 macOS 的 Library 目录：%s" % mac)
        if not any("microsoft-edge" in p for p in lnx):
            fails.append("linux 候选里没有 Edge 的配置目录名：%s" % lnx)
    finally:
        os.environ.pop(R.DEVTOOLS_ENV, None)
        if saved is not None:
            os.environ[R.DEVTOOLS_ENV] = saved

    # 16) 重试上限三处口径同值：常量、脚本 docstring、两份文档必须写同一个数
    import inspect
    default_tries = inspect.signature(R.http_get).parameters["tries"].default
    if default_tries != R.LAYER_TRIES:
        fails.append("http_get 默认 tries=%s 与常量 LAYER_TRIES=%s 不一致，上限改了行为没跟"
                     % (default_tries, R.LAYER_TRIES))
    if R.HTTP_MAX_PER_URL != 3 * R.LAYER_TRIES:
        fails.append("HTTP_MAX_PER_URL=%s 不等于三层 × 每层 %s 次"
                     % (R.HTTP_MAX_PER_URL, R.LAYER_TRIES))
    want = "%d 次" % R.HTTP_MAX_PER_URL
    for label, text in (("read_wechat docstring", R.__doc__ or ""),
                        ("read/SKILL.md", _read_rel("read", "SKILL.md")),
                        ("read/references/cdp-edge.md", _read_rel("read", "references", "cdp-edge.md"))):
        if want not in text:
            fails.append("%s 没写出合计上限 %s（常量已改或口径漏同步）" % (label, want))

    # 17) CDP 成功与异常路径都要关闭已创建的 target，并始终关闭 WebSocket。
    def run_cdp(fail_method=None, close_error=None):
        sent = []
        state = {"closed": False}

        class FakeWS:
            def __init__(self):
                self.pending = None

            def send(self, raw):
                self.pending = json.loads(raw)
                sent.append(self.pending)

            def recv(self):
                msg = self.pending
                method = msg["method"]
                if method == fail_method:
                    return json.dumps({"id": msg["id"], "error": {"message": "模拟失败"}})
                if method == "Target.createTarget":
                    result = {"targetId": "target-1"}
                elif method == "Target.attachToTarget":
                    result = {"sessionId": "session-1"}
                elif method == "Runtime.evaluate":
                    value = "complete" if msg["params"]["expression"] == "document.readyState" else page(LONG)
                    result = {"result": {"value": value}}
                else:
                    result = {}
                return json.dumps({"id": msg["id"], "result": result})

            def close(self):
                state["closed"] = True
                if close_error:
                    raise close_error

        ws = FakeWS()
        fake = types.ModuleType("websocket")
        fake.create_connection = lambda *args, **kwargs: ws
        error = None
        result = None
        with mock.patch.dict(sys.modules, {"websocket": fake}):
            try:
                result = R.cdp_get_html(url, timeout=3)
            except Exception as exc:
                error = exc
        return result, error, sent, state["closed"]

    cdp_result, cdp_error, cdp_sent, cdp_closed = run_cdp()
    if cdp_error or not cdp_result or not cdp_closed:
        fails.append("CDP 成功路径未返回结果或未关 WebSocket：error=%r closed=%r"
                     % (cdp_error, cdp_closed))
    if not any(m.get("method") == "Target.closeTarget" for m in cdp_sent):
        fails.append("CDP 成功路径未关闭 target")
    for method in ("Target.attachToTarget", "Runtime.evaluate"):
        _, error, sent, closed = run_cdp(method)
        if not error or not closed:
            fails.append("CDP %s 异常未关闭 WebSocket：error=%r closed=%r" % (method, error, closed))
        if not any(m.get("method") == "Target.closeTarget" for m in sent):
            fails.append("CDP %s 异常未关闭已创建 target" % method)

    close_failure = RuntimeError("模拟 WebSocket 关闭失败")
    result, error, _, closed = run_cdp(close_error=close_failure)
    if error or not result or not closed:
        fails.append("WebSocket 关闭异常覆盖了已取得正文：error=%r result=%r closed=%r"
                     % (error, bool(result), closed))
    _, error, _, closed = run_cdp("Target.attachToTarget", close_error=close_failure)
    if not error or "模拟失败" not in str(error) or not closed:
        fails.append("WebSocket 关闭异常覆盖了原始 CDP 异常：error=%r closed=%r"
                     % (error, closed))

    print("read_wechat 质量门/转换测试：%d 项失败" % len(fails))
    for f in fails:
        print("   FAIL", f)
    return fails


if __name__ == "__main__":
    sys.exit(1 if run() else 0)

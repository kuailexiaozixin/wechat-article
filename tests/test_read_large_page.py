# -*- coding: utf-8 -*-
"""超大页取页与离线降级判据（离线，不联网）。

对撞方向：真实数 MiB 页要能读入（旧 4 MiB 上限会误伤）、超限页要保住 og:title
（否则 --yuanbao 条件永不满）、失败页要能 --save-html 存盘再 --fixture 读回。
四例任一判反即报红。
"""
import importlib.util
import os
import sys
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))


def _load():
    path = os.path.join(HERE, os.pardir, "Read", "scripts", "read_wechat.py")
    spec = importlib.util.spec_from_file_location("read_wechat_large", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


URL = "https://mp.weixin.qq.com/s/largepage1234"


def _opener(payload):
    class Resp:
        def __init__(self, inner):
            self.inner = inner
            self.headers = {"Content-Type": "text/html"}
        def read(self, size=-1):
            return self.inner.payload if size < 0 else self.inner.payload[:size]
        def geturl(self):
            return URL
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
    class Opener:
        def __init__(self):
            self.payload = payload
        def open(self, req, timeout):
            return Resp(self)
        def add_handler(self, h):
            pass
    return Opener()


def run():
    R = _load()
    fails = []

    def ck(cond, msg):
        if not cond:
            fails.append(msg)

    # 1) 数 MiB 的常规大页（内联脚本撑大、正文短）——必须能读入并过门。
    big = ("<html><head><meta property='og:title' content='大页标题'/>"
           "<meta property='article:published_time' content='2026-01-01'/></head>"
           "<body><div id='js_content'>" + ("正文内容。" * 500) + "</div>"
           "<script>" + "x" * (5 * 1024 * 1024) + "</script></body></html>").encode("utf-8")
    with mock.patch.object(R.urllib.request, "build_opener", return_value=_opener(big)):
        resp = R.http_get(URL, R.MOBILE_UA)
    ck("html" in resp, "数 MiB 常规大页被 http_get 拒绝：%r" % resp.get("error"))
    if "html" in resp:
        meta = R.parse_meta(resp["html"], URL)
        ch, mode = R.extract_content(resp["html"])
        ok, _, _ = R.judge(meta, ch, mode, 800)
        ck(ok, "数 MiB 常规大页未过质量门（内联脚本不应误伤正文判定）")

    # 2) 真超防御上限的页：判失败，但页头 og:title 必须被解析带回。
    over = ("<html><head><meta property=\"og:title\" content=\"超限标题XY\"/></head><body>"
            + "x" * (R.HTTP_MAX_BYTES + 50)).encode("utf-8")
    with mock.patch.object(R.urllib.request, "build_opener", return_value=_opener(over)):
        r2 = R.http_get(URL, R.MOBILE_UA)
    ck("error" in r2 and "上限" in r2["error"], "超限页未判失败")
    ck(r2.get("meta", {}).get("title") == "超限标题XY",
       "超限页未保留 og:title，--yuanbao 条件会失效：%r" % r2.get("meta"))

    # 3) read() error 分支要把超限页 meta 累积到失败结果（供兜底）。
    with mock.patch.object(R, "http_get", return_value=r2), \
         mock.patch.object(R, "cdp_get_html", side_effect=Exception("no edge")):
        r3 = R.read(URL, use_cdp=False)
    ck(r3.get("meta", {}).get("title") == "超限标题XY",
       "read() 失败结果未累积超限页标题：%r" % r3.get("meta"))

    # 4) --save-html 存盘 + --fixture 离线读回。
    save = os.path.join(HERE, "fixtures", "_tmp_saved_page.html")
    short = b"<html><head></head><body><div id='js_content'>short</div></body></html>"
    try:
        with mock.patch.object(R.urllib.request, "build_opener", return_value=_opener(short)), \
             mock.patch.object(R, "cdp_get_html", side_effect=Exception("no edge")):
            r4 = R.read(URL, use_cdp=False, save_html=save)
        ck(any("save-html" in d for d in r4.get("diag", [])), "失败诊断未提示存盘")
        ck(os.path.exists(save), "--save-html 未落盘")
        if os.path.exists(save):
            ck(open(save, encoding="utf-8").read() == short.decode("utf-8"), "存盘内容不符")
            rr = R.read_from_html(open(save, encoding="utf-8").read(), URL, min_chars=1)
            ck(rr.get("attempts", [""])[0].startswith("fixture"), "--fixture 离线路径不可用")
    finally:
        if os.path.exists(save):
            os.remove(save)

    # 5) 大幅提高后的默认值确实覆盖典型数 MiB 文章区间。
    ck(R.HTTP_MAX_BYTES >= 16 * 1024 * 1024,
       "HTTP_MAX_BYTES=%d 仍偏低，会误伤数 MiB 文章" % R.HTTP_MAX_BYTES)

    print("Read 超大页判据：%d 项失败" % len(fails))
    for f in fails:
        print("  FAIL", f)
    return fails

# -*- coding: utf-8 -*-
"""search_wechat.py 元宝兼容入口的离线契约测试（不联网）。

旧文件名只保留调用兼容：解析、页面判据、渲染与 CLI 必须委托 yuanbao_search，
不得留下第二套搜狗抓取、/link 还原或分页实现。
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, os.pardir))
SCRIPTS = os.path.join(ROOT, "search", "scripts")
FIX = os.path.join(HERE, "fixtures")
sys.path.insert(0, SCRIPTS)

import search_wechat as S  # noqa: E402
import yuanbao_search as yb  # noqa: E402

SCRIPT = os.path.join(SCRIPTS, "search_wechat.py")
FIXTURE = os.path.join(FIX, "yuanbao_weixin_article_sample.html")


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _cli(*extra):
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    p = subprocess.run(
        [sys.executable, "-X", "utf8", SCRIPT, "--fixture", FIXTURE] + list(extra),
        capture_output=True, text=True, encoding="utf-8", env=env, timeout=30)
    return p.returncode, p.stdout or "", p.stderr or ""


def _main(*extra):
    old_argv, old_search = sys.argv, yb.search
    stdout, stderr = io.StringIO(), io.StringIO()
    items, note = yb.parse_results(_read(FIXTURE))
    yb.search = lambda *args, **kwargs: (items, [note])
    sys.argv = [SCRIPT] + list(extra)
    try:
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                S.main()
            except SystemExit as exc:
                rc = exc.code
            except Exception as exc:
                rc = 1
                print("%s: %s" % (type(exc).__name__, exc), file=sys.stderr)
    finally:
        sys.argv, yb.search = old_argv, old_search
    return rc, stdout.getvalue(), stderr.getvalue()


def run():
    fails = []

    def ck(name, cond, detail=""):
        if cond:
            print("  [PASS] %s" % name)
        else:
            fails.append("%s %s" % (name, detail))
            print("  [FAIL] %s  %s" % (name, detail))

    print("---- search_wechat：元宝薄包装与 CLI 兼容 ----")

    # 1) 实现唯一性：函数对象与常量都直接来自元宝模块。
    delegated = ("parse_results", "safe_mp_link", "block_reason", "login_wall_reason",
                 "date_bound", "filter_window", "filter_account", "pages_note", "render", "main")
    for name in delegated:
        ck("%s 直接委托 yuanbao_search" % name, getattr(S, name) is getattr(yb, name))
    for name in ("HOME", "SEARCH_TPL", "TITLE_LIMIT", "MAX_BODY_BYTES"):
        ck("%s 使用元宝口径" % name, getattr(S, name) == getattr(yb, name))
    src = _read(SCRIPT)
    old_host = "weixin." + "sogou.com"
    ck("兼容入口不含搜狗请求域名", old_host not in src)
    ck("兼容入口不重复实现解析器", "def parse_results" not in src)
    ck("兼容入口不重复实现渲染器", "def render" not in src)
    for old_name in ("safe_link", "resolve_link", "MAX_PAGE"):
        ck("旧搜狗专用接口 %s 已移除" % old_name, not hasattr(S, old_name))

    # 2) 下游字段保持元宝原样：标题、账号、摘要、日期、直链与兼容字段齐全。
    page = _read(FIXTURE)
    items, note = S.parse_results(page)
    ck("真实元宝夹具解析出结果", len(items) >= 8, "实得 %d；note=%s" % (len(items), note))
    required = ("title", "account", "summary", "published", "timestamp",
                "link", "resolved", "resolve_via", "resolved_at")
    ck("每条结果保留既有下游字段",
       bool(items) and all(all(k in it for k in required) for it in items))
    linked = [it for it in items if it.get("link")]
    ck("结果直接交付 mp.weixin 直链", len(linked) >= 8,
       "有效直链 %d / 共 %d" % (len(linked), len(items)))
    ck("link 与 resolved 相同且免 -r 还原",
       bool(linked) and all(it["link"] == it["resolved"] and
                            it["resolve_via"] == "yuanbao-permanent" for it in linked))
    ck("标题与公众号名非空", all(it["title"] and it["account"] for it in items))
    ck("有效直链不含端口且主机精确匹配",
       all(yb.safe_mp_link(it["link"]) == it["link"] for it in linked))
    ck("safe_mp_link 拒绝外域与伪装子域",
       S.safe_mp_link("https://evil.example/x") == "" and
       S.safe_mp_link("https://mp.weixin.qq.com.evil.example/s?x=1") == "")

    # 3) 旧 search() 调用形状只多传一个 pages；其余参数原样委托。
    sample = [{"title": "delegated", "link": "https://mp.weixin.qq.com/s?x"}]
    calls = []

    def fake_search(keyword, want=10, resolve=False, sleep=1.5, log=print,
                    window=None, account=None, dump_dir=None):
        calls.append({"keyword": keyword, "want": want, "resolve": resolve,
                      "sleep": sleep, "log": log, "window": window,
                      "account": account, "dump_dir": dump_dir})
        return sample, ["元宝解析备注"]

    logger = lambda *args: None
    window = (123, 456)
    orig_search = yb.search
    yb.search = fake_search
    try:
        got, notes = S.search("税务", want=3, pages=4, resolve=True, sleep=0.25,
                              log=logger, window=window, account="样例公众号",
                              dump_dir="pages")
    finally:
        yb.search = orig_search
    ck("search() 原样交回元宝条目", got is sample)
    ck("search() 只委托一次", len(calls) == 1, repr(calls))
    if calls:
        call = calls[0]
        ck("search() 转发关键词与条数", call["keyword"] == "税务" and call["want"] == 3)
        ck("search() 转发兼容参数及筛选条件",
           call["resolve"] is True and call["sleep"] == 0.25 and call["log"] is logger and
           call["window"] == window and call["account"] == "样例公众号" and
           call["dump_dir"] == "pages")
    ck("pages 只追加忽略说明，不改元宝备注",
       notes == ["元宝解析备注"] + yb.pages_note(4), repr(notes))

    # 4) 真实 search() 路径只请求元宝公众号频道一页；-r 不触发跳转还原。
    urls = []

    def fake_fetch(opener, url, referer=None, tries=2):
        urls.append(url)
        return {"html": page, "final_url": url}

    orig_fetch = yb.fetch
    yb.fetch = fake_fetch
    try:
        got4, notes4 = S.search("公众号排版", want=3, pages=5, resolve=True,
                                sleep=0, log=lambda *args: None)
        hi = int(time.time()) + 10 * 365 * 86400
        got_filtered, notes_filtered = S.search(
            "公众号排版", want=1, pages=1, window=(0, hi),
            account=items[0]["account"], log=lambda *args: None)
        got_none, notes_none = S.search(
            "公众号排版", want=3, pages=1, account="不存在的公众号名",
            log=lambda *args: None)
    finally:
        yb.fetch = orig_fetch
    ck("三次搜索各只请求一页", len(urls) == 3, repr(urls))
    ck("请求只指向元宝公众号频道",
       bool(urls) and all(u.startswith("https://so.qq.com/isearch?tab=weixin_article&query=")
                          for u in urls))
    ck("-r 与 --pages 不产生 /link 或额外翻页请求",
       all("/link?" not in u and "page=" not in u for u in urls))
    ck("搜索交付前 3 条且带 pages 忽略说明",
       len(got4) == 3 and any("--pages 5 已忽略" in n for n in notes4), repr(notes4))
    ck("日期与公众号筛选经元宝实现生效",
       len(got_filtered) == 1 and got_filtered[0]["account"] == items[0]["account"] and
       any("时间窗口过滤" in n for n in notes_filtered) and
       any("按公众号筛选" in n for n in notes_filtered))
    ck("账号筛到 0 条时给出计数而不是静默空表",
       got_none == [] and any("命中 0 条" in n for n in notes_none), repr(notes_none))

    # 5) 日期边界与 render 三形态沿用元宝判据。
    lo = S.date_bound("2026-10-17")
    hi = S.date_bound("2026-10-17", end_of_day=True)
    ck("日期边界包含当天首末秒",
       time.strftime("%H:%M:%S", time.localtime(lo)) == "00:00:00" and
       time.strftime("%H:%M:%S", time.localtime(hi)) == "23:59:59")

    def art(ts):
        return {"title": "t", "account": "a", "summary": "s", "published": "",
                "timestamp": ts, "link": "", "resolved": ""}

    kept, no_ts, outside = S.filter_window([art(lo), art(hi), art(None), art(lo - 1)], lo, hi)
    ck("时间窗闭区间与无时间戳计数正确",
       len(kept) == 2 and no_ts == 1 and outside == 1)
    for fmt in ("text", "json", "md"):
        ck("render(%s) 产出非空文本" % fmt, bool(S.render(items[:2], fmt, "税务", ["备注"]).strip()))
    data = json.loads(S.render(items[:2], "json", "税务", ["备注"]))
    ck("JSON 保留 keyword/count/notes/items",
       data.get("keyword") == "税务" and data.get("count") == 2 and
       data.get("notes") == ["备注"] and len(data.get("items", [])) == 2)
    ck("Markdown 标题标明元宝通道",
       S.render(items[:1], "md", "税务").startswith("# 元宝搜索"))

    # 6) 兼容 CLI 与默认入口同形：fixture、json notes、筛选、退出码。
    rc, help_out, _ = _cli("--help")
    ck("--help 退出 0 且描述元宝入口", rc == 0 and "元宝搜索" in help_out, repr(help_out[:120]))
    rc, so, se = _cli("-n", "2", "--pages", "3", "-r", "--format", "json")
    ck("fixture JSON CLI 退出 0", rc == 0, "rc=%d stderr=%s" % (rc, se[:160]))
    if rc == 0:
        d = json.loads(so)
        ck("CLI JSON count/items 一致", d.get("count") == 2 and len(d.get("items", [])) == 2)
        ck("CLI JSON 带 --pages 忽略说明", any("--pages 3 已忽略" in n for n in d.get("notes", [])))
        stderr_notes = [line[len("NOTE "):] for line in se.splitlines() if line.startswith("NOTE ")]
        ck("CLI JSON notes 与 stderr NOTE 同源", stderr_notes == d.get("notes"),
           "stderr=%r json=%r" % (stderr_notes, d.get("notes")))
        ck("CLI 结果字段仍是元宝直链",
           all(it["link"] == it["resolved"] for it in d.get("items", [])))
    rc, so, se = _cli("--account", items[0]["account"], "-n", "1")
    ck("CLI --account 命中并退 0", rc == 0 and items[0]["account"] in so,
       "rc=%d out=%s err=%s" % (rc, so[:120], se[:120]))
    rc, so, se = _cli("--account", "不存在的公众号名")
    ck("CLI 账号筛空退 1 且 NOTE 写明命中 0", rc == 1 and "命中 0 条" in se,
       "rc=%d err=%s" % (rc, se[:160]))
    rc, so, se = _cli("--account", "   ")
    ck("CLI 空白账号退 2", rc == 2, "rc=%d err=%s" % (rc, se[:120]))
    for value in ("0", "-1"):
        rc, so, se = _cli("-n", value)
        ck("CLI -n %s 作为参数错误退 2" % value,
           rc == 2 and "-n" in se and "Traceback" not in se,
           "rc=%d err=%s" % (rc, se[:160]))
    rc, so, se = _cli("税务", "--fixture", os.path.join(FIX, "__missing_yuanbao__.html"))
    ck("CLI 缺失 fixture 退 1", rc == 1 and "fixture 文件不存在" in se,
       "rc=%d err=%s" % (rc, se[:120]))
    with tempfile.TemporaryDirectory() as tmp:
        rc, so, se = _cli("--fixture", tmp)
        ck("CLI fixture 指向目录时受控退 1",
           rc == 1 and "fixture" in se and "Traceback" not in se,
           "rc=%d err=%s" % (rc, se[:160]))
        rc, so, se = _main("税务", "-o", tmp, "--format", "json")
        ck("CLI 输出路径不可写时受控退 1",
           rc == 1 and "写入失败" in se and "Traceback" not in se,
           "rc=%d err=%s" % (rc, se[:160]))
        out_path = os.path.join(tmp, "result.json")
        rc, so, se = _main("税务", "-o", out_path, "--format", "json")
        ck("CLI 输出文件正常时仍写入并退 0",
           rc == 0 and os.path.isfile(out_path) and
           json.loads(_read(out_path)).get("count") == len(items),
           "rc=%d err=%s" % (rc, se[:160]))
        bad = os.path.join(tmp, "invalid-links.html")
        with open(bad, "w", encoding="utf-8", newline="\n") as f:
            f.write('<div class="js-results">'
                    '<a data-x="linkid&quot;:&quot;source&quot;"><span>测试号</span></a>'
                    '<a href="https://evil.example/x" '
                    'data-x="linkid&quot;:&quot;title&quot;">无效链接结果</a>'
                    '<div class="sa-text">摘要</div></div>')
        rc, so, se = _cli("--fixture", bad, "--format", "json")
        payload = json.loads(so) if so.strip().startswith("{") else {}
        ck("CLI 全部结果无有效链接时退 1", rc == 1,
           "rc=%d err=%s" % (rc, se[:160]))
        ck("CLI 无有效链接时仍保留 link_error 诊断",
           payload.get("items", [{}])[0].get("link_error"),
           "out=%s" % so[:200])

        mixed = os.path.join(tmp, "mixed-links.html")
        with open(mixed, "w", encoding="utf-8", newline="\n") as f:
            f.write('<div class="js-results">'
                    '<a data-x="linkid&quot;:&quot;source&quot;"><span>甲</span></a>'
                    '<a href="https://evil.example/x" '
                    'data-x="linkid&quot;:&quot;title&quot;">无效外链</a>'
                    '<a data-x="linkid&quot;:&quot;source&quot;"><span>乙</span></a>'
                    '<a href="https://mp.weixin.qq.com/s?k=2" '
                    'data-x="linkid&quot;:&quot;title&quot;">有效文章</a></div>')
        rc, so, se = _cli("--fixture", mixed, "-n", "1", "--format", "json")
        payload = json.loads(so) if so.strip().startswith("{") else {}
        ck("fixture CLI 的 -n 优先保留有效直链",
           rc == 0 and payload.get("count") == 1 and
           payload.get("items", [{}])[0].get("title") == "有效文章",
           "rc=%d out=%s err=%s" % (rc, so[:200], se[:160]))

    print("\nsearch_wechat 元宝兼容入口测试：%d 项失败" % len(fails))
    for f in fails:
        print("   FAIL", f)
    return fails


if __name__ == "__main__":
    sys.exit(1 if run() else 0)

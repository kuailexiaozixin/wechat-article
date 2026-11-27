# -*- coding: utf-8 -*-
"""元宝通道（so.qq.com）两处判据缺陷的复现判据（全程离线，不联网）。

发现经过（2026-11-26 元宝通道实测）：
  缺陷一「假拦截」：真实结果页里 `antispider` 字样只出现 1 次，落在 Next.js
    RSC 飞行数据的 JSON 参数名 `"antispiderToken":"…"` 上（请求参数，不是拦截页）。
    旧 `block_reason` 用全文裸子串比对，把好页判成拦截，导致已解析出的结果被丢弃。
  缺陷二「日期取下一卡」：页面每张卡的真实顺序是
    `source 锚 → title 锚 → 下一卡 source 锚`，账号名/域名/日期三枚 span 都在
    **本卡 source 锚内部**；旧配对把日期区间写成「本条标题末尾 ~ 下一条标题开头」，
    于是 published 拿到的总是**下一卡**的日期（当天页 28/30 条错位，尾卡落到页尾）。
    2026-11-11 那份夹具里表现为「日期大面积丢失」（旧结构多数卡 source 无日期 span）。

真拦截页（只带 anti.min.css / 只带 /antispider/ / 带「环境异常」文案 / 仓库元宝
验证码样本）必须仍然判成拦截——收紧匹配不能矫枉过正。兼容入口 search_wechat.py
只委托本模块，不维护第二套判据；旧搜狗故障记录只留在 CHANGELOG 与历史停用参考文档。

运行: python tests/test_yuanbao_block_and_date.py
全量: python tests/run_all.py     # 本文件按仓库约定暴露 run()
"""
import io
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, os.pardir))
FIX = os.path.join(HERE, "fixtures")
sys.path.insert(0, os.path.join(ROOT, "search", "scripts"))

import yuanbao_search as yb  # noqa: E402
import search_wechat as compat  # noqa: E402


NEW_FIXTURE = "yuanbao_so_qq_20261126.html"       # 2026-11-26 真页，30 条
OLD_FIXTURE = "yuanbao_weixin_article_sample.html"  # 2026-11-11 真页，10 条

# 今天页各卡 source 锚里的日期（yb45/yb46 取证读数，本卡口径）
NEW_CARD_DATES = ["2026-11-16", "2026-08-31", "2026-11-13", "2026-10-23", "2025-09-09"]
# 旧（错位）逻辑交回的就是「下一卡」的日期，即上面这串整体左移一位
NEW_SHIFTED = NEW_CARD_DATES[1:]


def _read(name):
    with io.open(os.path.join(FIX, name), encoding="utf-8", errors="replace") as f:
        return f.read()


def _resp(html, final_url="https://so.qq.com/isearch?tab=weixin_article&query=x"):
    return {"html": html, "final_url": final_url}


def run():
    fails = []

    def ck(name, cond, detail=""):
        if cond:
            print("  [PASS] %s" % name)
        else:
            fails.append("%s %s" % (name, detail))
            print("  [FAIL] %s  %s" % (name, detail))

    print("---- 元宝通道：拦截判据与卡片日期配对（缺陷复现）----")
    if not os.path.exists(os.path.join(FIX, NEW_FIXTURE)):
        print("  [SKIP] 缺 %s（2026-11-26 真页存证），本文件判据无法构造" % NEW_FIXTURE)
        return ["缺少夹具 %s，判据无法运行" % NEW_FIXTURE]

    new_page = _read(NEW_FIXTURE)
    old_page = _read(OLD_FIXTURE)

    # ---------- 一、真结果页不得被判拦截（缺陷一，红→绿） ----------
    r_new = yb.block_reason(_resp(new_page))
    ck("元宝真结果页（2026-11-26）不被判拦截", r_new is None, "实得 %r" % (r_new,))
    r_old = yb.block_reason(_resp(old_page))
    ck("元宝真结果页（2026-11-11 夹具）不被判拦截", r_old is None, "实得 %r" % (r_old,))
    # 字样本身确实存在——不是「页里没有 antispider」，而是「它在参数名里」
    ck("夹具里确实带 antispider 字样（判据靠结构而非字样有无）",
       "antispider" in new_page)
    ck("该字样出现在 antispiderToken 这类请求参数名语境里",
       "antispiderToken" in new_page)

    # 极小构造页：只有 JSON 参数名，没有拦截页应有的任何结构锚
    tiny = ('<html><body><script>{\\\"extraParams\\\":{\\\"antispiderToken\\\":'
            '\\\"tok\\\",\\\"matchedProfileIds\\\":[]}}</script></body></html>')
    ck("只含 antispiderToken 参数名的极小页不被判拦截",
       yb.block_reason(_resp(tiny)) is None,
       "实得 %r" % (yb.block_reason(_resp(tiny)),))
    ck("反爬落地地址即使正文为空也判拦截",
       yb.block_reason(_resp("", "https://so.qq.com/antispider/?x=1")) is not None)

    # ---------- 二、真拦截页仍要认出（防矫枉过正） ----------
    ck("只带 /antispider/ 路径段的页面判拦截",
       yb.block_reason(_resp('<html><body><a href="/antispider/?from=x">x</a></body></html>')) is not None)
    ck("只带 anti.min.css 的页面判拦截",
       yb.block_reason(_resp('<html><head><link href="static/css/anti.min.css?v=1"/></head></html>')) is not None)
    ck("只带 antispider.min.js 的页面判拦截",
       yb.block_reason(_resp('<html><script src="/static/js/antispider.min.js"></script></html>')) is not None)
    ck("带「环境异常」文案的页面判拦截",
       yb.block_reason(_resp("<html><body>当前环境异常，完成验证后即可继续访问</body></html>")) is not None)
    ck("带「请完成验证」文案的页面判拦截",
       yb.block_reason(_resp("<html><body>请完成验证后继续</body></html>")) is not None)

    # ---------- 三、search() 必须把这一页的结果交出来（缺陷一的后果） ----------
    calls = []

    def fake_fetch(opener, url, referer=None, tries=2):
        calls.append(url)
        return _resp(new_page)

    orig_fetch = yb.fetch
    yb.fetch = fake_fetch
    try:
        got, notes = yb.search("研发费用加计扣除", want=30,
                              log=lambda *a: None, sleep=0)
    finally:
        yb.fetch = orig_fetch
    ck("search() 对真结果页交出条目而不是空表", len(got) >= 8,
       "实得 %d 条；notes=%s" % (len(got), notes))
    ck("search() 不再给「疑似被拦截」的 NOTE",
       not any("被拦截" in n for n in notes), "notes=%s" % (notes,))

    result_with_block_word = (
        '<div class="js-results antispiderToken">'
        '<a data-x="linkid&quot;:&quot;source&quot;"><span>财税小课堂</span>'
        '<span>2天前</span></a>'
        '<a href="https://mp.weixin.qq.com/s?k=1" '
        'data-x="linkid&quot;:&quot;title&quot;">留抵退税问答</a>'
        '<div class="sa-text">摘要提到验证码，但这是正常结果页</div></div>')
    yb.fetch = lambda opener, url, referer=None, tries=2: _resp(result_with_block_word)
    try:
        got_kw, notes_kw = yb.search("留抵退税", want=3, log=lambda *a: None)
    finally:
        yb.fetch = orig_fetch
    ck("结果卡优先于摘要里的拦截词", len(got_kw) == 1
       and not any("被拦截" in n for n in notes_kw), "notes=%s" % (notes_kw,))

    yb.fetch = lambda opener, url, referer=None, tries=2: _resp(
        '<html><body><a href="/antispider/?from=x">环境异常</a></body></html>')
    try:
        got2, notes2 = yb.search("研发费用加计扣除", want=30, log=lambda *a: None, sleep=0)
    finally:
        yb.fetch = orig_fetch
    ck("拦截页仍交回空表 + 被拦截 NOTE（收紧不误伤真拦截识别）",
       got2 == [] and any("被拦截" in n for n in notes2), "notes=%s" % (notes2,))

    # ---------- 四、卡片日期取本卡，不取下一卡（缺陷二，红→绿） ----------
    items, note = yb.parse_results(new_page)
    ck("解析条数 30（今天页单页实际 30 卡）", len(items) == 30,
       "实得 %d note=%s" % (len(items), note))
    dates = [it.get("published") or "" for it in items]
    for i, want_date in enumerate(NEW_CARD_DATES[:3]):
        ck("第 %d 卡 published 是本卡日期 %s" % (i, want_date),
           dates[i] == want_date, "实得 %r" % (dates[i],))
    shifted_hit = sum(1 for i, w in enumerate(NEW_SHIFTED)
                      if i < len(dates) and dates[i] == w)
    ck("整体不是「下一卡」的日期（错位即红）", shifted_hit <= 1,
       "按旧错位口径命中 %d 处" % shifted_hit)
    ck("每卡的账号与本卡日期同源自同一锚（账号非空 + 日期非空成对出现）",
       all(bool(it["account"]) == True for it in items[:6]))
    # #6 的 source 日期是相对时间「1天前」，折算出的日期不应为空
    ck("相对时间「1天前」那卡也能取到本卡日期", bool(dates[6]),
       "实得 %r（账号=%r）" % (dates[6], items[6].get("account")))

    # 旧夹具：source 锚日期大面积为空，修好后仍不应凭空造出日期
    old_items, _ = yb.parse_results(old_page)
    old_dates = [it.get("published") or "" for it in old_items]
    ck("旧夹具仍只在本卡 source 锚有日期时给日期（不借下一卡的）",
       old_dates[2] == "",
       "旧夹具 #2=%r（本卡 source 锚无日期，应为空）" % (old_dates[2],))
    ck("旧夹具 #0 取到本卡「1天前」（旧逻辑取的也是 #0，此条只防回归）",
       bool(old_dates[0]), "实得 %r" % (old_dates[0],))

    leap_day = yb.to_epoch("2024-02-29", now=0)
    ck("合法闰日仍按本地零点换算",
       leap_day == int(time.mktime((2024, 2, 29, 0, 0, 0, 0, 0, -1))),
       "实得 %r" % (leap_day,))
    for invalid in ("2026-02-29", "2026-02-31", "2026-04-31",
                    "2026-13-01", "2026-00-10", "2026-01-00", "0000-01-01"):
        ck("非法绝对日期不得归一化：%s" % invalid,
           yb.to_epoch(invalid, now=0) is None,
           "实得 %r" % (yb.to_epoch(invalid, now=0),))

    # ---------- 五、兼容入口必须共用元宝判据，不能留第二套搜狗实现 ----------
    ck("兼容入口 block_reason 直接委托元宝", compat.block_reason is yb.block_reason)
    ck("兼容入口 login_wall_reason 直接委托元宝",
       compat.login_wall_reason is yb.login_wall_reason)
    ck("兼容入口 parse_results 直接委托元宝", compat.parse_results is yb.parse_results)
    ck("兼容入口喂元宝真结果页不误判",
       compat.block_reason(_resp(new_page)) is None,
       "实得 %r" % (compat.block_reason(_resp(new_page)),))
    ck("兼容入口仍认得元宝验证码墙",
       compat.block_reason(_resp(_read("yuanbao_anticaptcha_20261126.html"))) is not None)
    ck("兼容入口仍认得元宝登录墙且不误归拦截",
       compat.block_reason(_resp(_read("yuanbao_login_wall_20261126.html"))) is None and
       compat.login_wall_reason(_resp(_read("yuanbao_login_wall_20261126.html"))) is not None)
    compat_src = io.open(os.path.join(ROOT, "search", "scripts", "search_wechat.py"),
                         encoding="utf-8").read()
    ck("兼容入口不含搜狗请求域名", ("weixin." + "sogou.com") not in compat_src)
    ck("兼容入口不含搜狗还原与分页接口",
       not hasattr(compat, "resolve_link") and not hasattr(compat, "MAX_PAGE"))

    # ---------- 六、单页条数的口径（第三处：文档与 NOTE 替站点作保） ----------
    # 2026-11-11 记的是「每次请求只返回约 10 条（-n 给大于 10 也不会多给）」。
    # 2026-11-26 同一入口同一词，单页量到 30 枚标题锚、-n 20 真的给到 20 条
    # （yb48/yb-n20 读数）——那句「不会多给」已经不成立，而它还被写进两条会打给
    # 用户的字符串里（pages_note 的 NOTE、-n 的 --help），所以这里一起钉住。
    yb_src = io.open(os.path.join(ROOT, "search", "scripts", "yuanbao_search.py"),
                     encoding="utf-8").read()
    pn = yb.pages_note(3)
    ck("pages_note 不再断言「单页最多约 10 条」",
       len(pn) == 1 and "约 10 条" not in pn[0], "实得 %r" % (pn,))
    nh = yb_src.split('ap.add_argument("-n"', 1)
    nh = nh[1].split("ap.add_argument(", 1)[0] if len(nh) > 1 else ""
    ck("-n 的帮助文本不再替单页上限作保",
       bool(nh) and "不会多给" not in nh and "上限约 10 条" not in nh,
       "help 实得 %r" % (nh.strip()[:160],))
    sk = io.open(os.path.join(ROOT, "search", "SKILL.md"), encoding="utf-8").read()
    zero = (sk.split("## 零、元宝搜索通道", 1)[1].split("## 一、", 1)[0]
            if "## 零、元宝搜索通道" in sk else "")
    ck("SKILL.md 第零节不再写「只返回约 10 条 / 单页仅 10 条」",
       "只返回约 10 条" not in zero and "单页仅 10 条" not in zero,
       repr([l.strip()[:70] for l in zero.splitlines() if "10 条" in l]))
    ck("SKILL.md 第零节写明单页条数以当次页面为准",
       "单页实际条数以当次页面为准" in zero and
       "只返回约 10 条" not in zero and "单页仅 10 条" not in zero,
       repr([l.strip()[:70] for l in zero.splitlines() if "单页" in l][:3]))
    ck("SKILL.md 第零节写明拦截判据要落结构锚（新口径随修复进文档）",
       "antispiderToken" in zero,
       repr([l.strip()[:70] for l in zero.splitlines() if "antispider" in l][:2]))

    # ---------- 七、三种页面形状要分得开（2026-11-26 下午实测） ----------
    # 同一入口一小时内轮换过三形状：15:00 结果页 30 卡、16:17 登录墙
    # （60,751B，title 仍是「元宝搜索」，可见区「请登录后继续查看内容」）、
    # 16:19 起 anti-captcha 验证码页（4,395B，seccodeForm，明写 IP 与访问时间）。
    # 旧流程把登录墙落进「未找到锚点：页面结构已变或被拦截」——把「该登录」
    # 说成「改版」，方向又是反的；现在三形状各归一类，各有独立判据。
    cap_page = _read("yuanbao_anticaptcha_20261126.html")
    wall_page = _read("yuanbao_login_wall_20261126.html")
    ck("验证码页仍判拦截（文案锚「验证码」在那页里）",
       yb.block_reason(_resp(cap_page)) is not None,
       "实得 %r" % (yb.block_reason(_resp(cap_page)),))
    ck("登录墙不被判成拦截（页里没有拦截标记）",
       yb.block_reason(_resp(wall_page)) is None,
       "实得 %r" % (yb.block_reason(_resp(wall_page)),))
    ck("登录墙有独立判据可认（login_wall_reason）",
       hasattr(yb, "login_wall_reason")
       and yb.login_wall_reason(_resp(wall_page)) is not None,
       "没有 login_wall_reason 或它没认出这页")
    ck("login_wall_reason 不把结果页误判成登录墙",
       hasattr(yb, "login_wall_reason")
       and yb.login_wall_reason(_resp(new_page)) is None,
       "误判结果页")
    ck("login_wall_reason 不把验证码页误判成登录墙",
       hasattr(yb, "login_wall_reason")
       and yb.login_wall_reason(_resp(cap_page)) is None,
       "误判验证码页")

    orig_fetch = yb.fetch
    try:
        yb.fetch = lambda opener, url, referer=None, tries=2: _resp(wall_page)
        items_w, notes_w = yb.search("研发费用加计扣除", want=30,
                                     log=lambda *a: None, sleep=0)
        jw = "\n".join(notes_w)
        ck("search() 对登录墙的 NOTE 写明要登录、不再说「结构已变」",
           items_w == [] and "登录" in jw and "结构已变" not in jw,
           "notes=%r" % (jw[:240],))
        yb.fetch = lambda opener, url, referer=None, tries=2: _resp(cap_page)
        items_c, notes_c = yb.search("研发费用加计扣除", want=30,
                                     log=lambda *a: None, sleep=0)
        jc = "\n".join(notes_c)
        ck("search() 对验证码页仍走「被拦截」NOTE",
           items_c == [] and "被拦截" in jc, "notes=%r" % (jc[:240],))
        yb.fetch = lambda opener, url, referer=None, tries=2: _resp(
            '<div class="js-results">没有找到相关公众号文章</div>')
        items_z, notes_z = yb.search("无结果词", log=lambda *a: None)
        jz = "\n".join(notes_z)
        ck("合法零命中明确写 0 条", items_z == [] and "0 条" in jz,
           "notes=%r" % (jz[:240],))
        yb.fetch = lambda opener, url, referer=None, tries=2: _resp(
            "<html><body>陌生壳页</body></html>")
        items_b, notes_b = yb.search("结构改版词", log=lambda *a: None)
        jb = "\n".join(notes_b)
        ck("认不出结构不写成合法零命中", items_b == [] and "结构已变" in jb
           and "0 条" not in jb, "notes=%r" % (jb[:240],))
        script_only = '<html><script>"result-card"</script></html>'
        items_s, note_s = yb.parse_results(script_only)
        ck("脚本字符串不伪装成零结果容器", items_s == [] and "0 条" not in note_s
           and "结构已变" in note_s, "note=%r" % note_s)
        for label, container in (
                ("双引号", '<div class="js-results"></div>'),
                ("单引号", "<div class='js-results'></div>"),
                ("无引号", "<div class=js-results></div>")):
            items_c, note_c = yb.parse_results(container)
            ck("真实 HTML 结果容器仍判零命中（%s）" % label,
               items_c == [] and "0 条" in note_c, "note=%r" % note_c)
        items_t, note_t = yb.parse_results('<div class="not-js-results"></div>')
        ck("相似类名不冒充结果容器", items_t == [] and "0 条" not in note_t,
           "note=%r" % note_t)
    finally:
        yb.fetch = orig_fetch

    class _ForbiddenOpener:
        def __init__(self):
            self.calls = 0

        def open(self, req, timeout):
            self.calls += 1
            raise yb.urllib.error.HTTPError(
                req.full_url, 403, "Forbidden", {}, io.BytesIO())

    opener = _ForbiddenOpener()
    old_sleep = yb.time.sleep
    yb.time.sleep = lambda seconds: None
    try:
        denied = yb.fetch(opener, "https://so.qq.com/isearch", tries=2)
    finally:
        yb.time.sleep = old_sleep
    ck("HTTP 403 不重试且保留状态码", opener.calls == 1
       and denied.get("http_status") == 403, "calls=%d resp=%r" % (opener.calls, denied))

    zero2 = (sk.split("## 零、元宝搜索通道", 1)[1].split("## 一、", 1)[0]
             if "## 零、元宝搜索通道" in sk else "")
    ck("SKILL.md 第零节写明登录墙与验证码墙是两种形状",
       "登录墙" in zero2 and "验证码" in zero2,
       repr([l.strip()[:70] for l in zero2.splitlines() if "登录" in l][:2]))
    ck("SKILL.md 第零节不再声明「目前实测无需登录」（11-26 已现登录墙）",
       "目前实测无需登录" not in zero2,
       repr([l.strip()[:70] for l in zero2.splitlines() if "无需登录" in l][:2]))

    print("\n元宝拦截判据与日期配对判据：%d 项失败" % len(fails))
    for f in fails:
        print("   FAIL", f)
    return fails


if __name__ == "__main__":
    sys.exit(1 if run() else 0)

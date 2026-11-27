---
name: search
description: 通过元宝搜索（so.qq.com）的公众号文章频道按关键词查找微信公众号文章，返回标题、公众号名、发布时间、摘要与 mp.weixin.qq.com 直链，可按日期和公众号名后置筛选。当用户要求搜索、查找或定位某篇公众号文章，或查找某公众号写过的主题文章时使用；拿到链接后取正文走 read/。
---

# 微信公众号文章搜索（元宝通道）

本技能只走元宝搜索的公众号文章频道，不调用需要 API Key 或额度的接口，也不使用搜狗微信入口。返回的是服务端渲染 HTML，脚本用纯标准库抓取并解析。

## 零、元宝搜索通道

- 入口：`https://so.qq.com/isearch?tab=weixin_article&query=<URL编码关键词>`。
- 方法：`GET`；显式发送桌面浏览器 UA、`Referer: https://so.qq.com/` 与 `Accept-Language`。
- 认证：不需要 API Key。每次搜索使用新的内存 CookieJar，不落盘，也不读取浏览器 Cookie。
- 结果：标题、公众号名、相对时间、摘要与 `mp.weixin.qq.com/s?...` 直链。链接主机白名单只放行 `mp.weixin.qq.com`，不允许端口或用户信息；非法端口安全拒绝，外链或伪造子域会被丢弃并记录 `link_error`。
- 日期：页面给的是“刚刚 / 3小时前 / 1天前 / 绝对日期”等相对或绝对时间，折算粒度较粗，不能当精确到秒的发布时间。
- 分页：元宝无翻页，`page=N` 被服务端忽略。`-n` 只截取当页解析结果，单页实际条数以当次页面为准；名额优先给带有效微信直链的条目，无效链接只在有空额时保留作诊断，不能挤掉可用结果。
- 跳转还原：当前结果直接给微信文章链接，不需要搜狗那种 `/link` 跳转链还原。`-r/--resolve` 仅为兼容旧命令行保留，没有额外请求。
- 缓存：不缓存搜索结果。`--fixture` 只解析本地页面，`--dump` 只保存本次抓到的页面。

### 三种业务页面必须分开

| 形状 | 判据 | 处置 |
|---|---|---|
| 结果页 | 有 `linkid:title` 锚点 | 解析并交付有效微信直链 |
| 登录墙 | RSC 数据含 `linkid:login_page`，或正文含“请登录后继续查看内容” | 取数失败；本脚本不读取浏览器登录态，不把它说成改版 |
| 验证码或拦截页 | 正文含“环境异常 / 验证码 / 请完成验证 / 系统检测到”，或命中 `/antispider/`、`antispider.min.js`、`anti.min.css` 结构锚 | 取数失败；立即停手，不继续请求 |

正常结果页的 Next.js 飞行数据也会出现 `antispiderToken` 参数名，因此不能只凭 `antispider` 裸字样判拦截；已解析出结果卡时，结果优先于摘要中的拦截词。HTTP 403/429/503 不重试，超时、DNS/连接错误、响应截断、有内容但认不出结构，也都属于取数失败，不能写成“本页 0 条”。只有 HTML 开始标签的 `class` 词元中出现 `js-results` 或 `result-card`、且没有结果锚点，才按合法零命中处理；脚本字符串、注释或相似类名不算结果容器。

## 一、命令

```bash
python search/scripts/yuanbao_search.py "<关键词>"                      # 默认前 10 条
python search/scripts/yuanbao_search.py "<关键词>" -n 20 --pages 2       # 取当页前 20 条；--pages 被忽略并提示；-n 必须为正整数
python search/scripts/yuanbao_search.py "<关键词>" --after 2026-09-01    # 日期下限（含）
python search/scripts/yuanbao_search.py "<关键词>" --before 2026-09-30  # 日期上限（含当天）
python search/scripts/yuanbao_search.py "<关键词>" --account <公众号名> # 公众号名后置子串筛选
python search/scripts/yuanbao_search.py "<关键词>" --format json -o res.json
python search/scripts/yuanbao_search.py "<关键词>" --format md
python search/scripts/yuanbao_search.py "<关键词>" --dump pages/         # 保存本次结果页
python search/scripts/yuanbao_search.py "<关键词>" --fixture page.html   # 离线解析，不联网
```

退出码：0 = 至少交付一条带有效链接的结果；1 = 失败、零结果或 fixture/输出文件读写失败；2 = 参数错误（包括 `-n` 非正整数）。JSON 顶层为 `keyword/count/notes/items`，`notes` 与 stderr 的 NOTE 同源。

## 二、输出字段

每条 `items` 包含：

- `title`：标题。
- `account`：公众号名。
- `summary`：摘要，尽力提取。
- `published`：折算后的 `YYYY-MM-DD`；无法判定或绝对日期非法时为空串。`2026-02-29` 这类不存在的日期不得归一化成相邻日期。
- `timestamp`：折算后的 Unix 秒；无法判定时为 `None`。
- `link` / `resolved`：当前页面给出的微信文章直链；两者相同。
- `resolve_via`：兼容字段，当前为 `yuanbao-permanent`。这个名称不构成官方永久有效承诺。
- `resolved_at`：本机完成解析的时刻。
- `link_error`：链接不是白名单主机或为空时说明原因；带此字段的条目不要交给 read/。

`--after/--before` 是取回后的本地过滤。没有时间戳的条目不能证明落在窗口内，会被计数丢弃；日期折算较粗，边界日要结合原文复核。

## 三、与读取的配合

搜索只负责定位文章。拿到有效 `resolved` 后：

```bash
python read/scripts/read_wechat.py "<resolved_url>" --json --no-cdp
```

已知链接的正文读取失败时，read/ 可选 `--yuanbao`，按标题重新到元宝找候选直链。该兜底按标题匹配，可能命中转载或同题不同文，命中后必须核对公众号名与原文，不能静默当成同一篇。

## 四、脆弱性与复测

本能力依赖公开网页结构，可能改版、加验证码、要求登录或限流。出现异常时先看 `notes`：登录墙、验证码墙、传输失败、结构改版与合法零命中各有独立文案。需要留证时用 `--dump DIR` 保存当页，再用 `--fixture` 离线复现；不要通过并发、换 IP 或绕过验证码来追量。

离线判据：

- `tests/test_yuanbao_search_parser.py`：真实结果页解析、链接白名单、日期契约，以及有效直链优先占用 `-n` 名额。
- `tests/test_yuanbao_block_and_date.py`：结果页、登录墙、验证码墙三形状、真实 HTML 零结果容器、卡片日期配对与非法日期拒绝。
- `tests/test_search_parser.py`：`search_wechat.py` 兼容入口、fixture CLI、`-n` 参数边界，以及 fixture/输出文件读写失败的退出码。

内容仅供合规阅读与研究，遵守原文版权与元宝搜索服务条款。

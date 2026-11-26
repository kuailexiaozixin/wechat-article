# -*- coding: utf-8 -*-
"""元宝公众号文章搜索兼容入口（实际实现委托 yuanbao_search.py）。

保留既有命令名与 CLI 形状，避免下游调用在搜索通道切换后断开：
    python search_wechat.py <关键词> [-n 10] [--pages N] [-r]
                            [--after YYYY-MM-DD] [--before YYYY-MM-DD]
                            [--account 公众号名] [--format text|json|md]
                            [-o out.txt] [--fixture saved.html] [--sleep 1.5]
                            [--dump DIR]

本入口不实现第二套抓取或解析逻辑：默认路径、请求、页面判据和输出字段均由
``yuanbao_search`` 提供。``--pages`` 只保留参数兼容并说明元宝无翻页；
``-r/--resolve`` 也只保留参数兼容，因为结果已是微信文章直链。
"""
import os
import sys

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import yuanbao_search as _yuanbao  # noqa: E402

# 兼容下游对模块常量与纯函数的读取；值只来自元宝实现。
HOME = _yuanbao.HOME
SEARCH_TPL = _yuanbao.SEARCH_TPL
TITLE_LIMIT = _yuanbao.TITLE_LIMIT
MAX_BODY_BYTES = _yuanbao.MAX_BODY_BYTES

parse_results = _yuanbao.parse_results
safe_mp_link = _yuanbao.safe_mp_link
block_reason = _yuanbao.block_reason
login_wall_reason = _yuanbao.login_wall_reason
date_bound = _yuanbao.date_bound
filter_window = _yuanbao.filter_window
filter_account = _yuanbao.filter_account
pages_note = _yuanbao.pages_note
render = _yuanbao.render


def search(keyword, want=TITLE_LIMIT, pages=1, resolve=False, sleep=1.5, log=print,
           window=None, account=None, dump_dir=None):
    """按旧调用形状委托元宝搜索；pages/resolve 仅作兼容，不产生额外请求。"""
    items, notes = _yuanbao.search(
        keyword, want=want, resolve=resolve, sleep=sleep, log=log,
        window=window, account=account, dump_dir=dump_dir)
    return items, notes + _yuanbao.pages_note(pages)


# CLI 也整体委托，确保 --help、fixture、退出码和输出字段与默认入口一致。
main = _yuanbao.main


if __name__ == "__main__":
    main()

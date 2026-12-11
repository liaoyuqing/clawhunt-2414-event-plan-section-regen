'''签名路径规范化：协议层的单一实现，服务端与客户端都从这里导入。

只做两件事：去掉 query/fragment，再按 URL 规则做 percent-decoding。
它不是某个路由或某个 SDK 的私有逻辑，而是签名协议的一部分。
'''
from __future__ import annotations

from urllib.parse import unquote


def canonical_path(path: str) -> str:
    raw = path.split('?', 1)[0].split('#', 1)[0]
    return unquote(raw)

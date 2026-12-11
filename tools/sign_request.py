# 签名 CLI：按生产算法为一次请求算好三个头，便于用 curl 手工联调。
# 密钥只从环境变量 APP_OPERATOR_SECRETS（JSON 对象）读，命令行不接受明文密钥。
#
# 用法：
#   python tools/sign_request.py --operator ops_demo --method POST \
#       --path /api/ops/event-plans/<draft_id>/sections/agenda/regenerate \
#       --body '{"instruction":"议程压缩到 2 小时"}'
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _s in (sys.stdout, sys.stderr):
    if hasattr(_s, 'reconfigure'):
        _s.reconfigure(encoding='utf-8')

from app.api.deps import sign_request  # noqa: E402
from app.core.canonical import canonical_path  # noqa: E402
from app.core.config import SECRET_RE  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='计算 X-Operator-Signature / Timestamp')
    parser.add_argument('--operator', required=True, help='操作人 id（须已在 operators 表登记）')
    parser.add_argument('--method', default='POST')
    parser.add_argument('--path', required=True, help='URL path（不含 scheme/host，含前导 /）')
    parser.add_argument('--body', default='', help='请求体原始文本', )
    parser.add_argument('--timestamp', type=int, default=None, help='默认取当前时间')
    parser.add_argument('--json', action='store_true', help='以 JSON 输出三个头')
    args = parser.parse_args(argv)

    try:
        secrets = json.loads(os.environ.get('APP_OPERATOR_SECRETS', '') or '{}')
    except json.JSONDecodeError:
        print('APP_OPERATOR_SECRETS 不是合法 JSON 对象', file=sys.stderr)
        return 2
    secret = secrets.get(args.operator, '') if isinstance(secrets, dict) else ''
    if not isinstance(secret, str) or not SECRET_RE.fullmatch(secret):
        print('APP_OPERATOR_SECRETS 中缺少 ' + args.operator + ' 的密钥或密钥不是 32–128 位十六进制', file=sys.stderr)
        return 2

    timestamp = str(args.timestamp if args.timestamp is not None else int(time.time()))
    body = args.body.encode('utf-8')
    signature = sign_request(secret, args.operator, timestamp, args.method, canonical_path(args.path), body)
    headers = {
        'X-Operator-Id': args.operator,
        'X-Operator-Timestamp': timestamp,
        'X-Operator-Signature': signature,
    }
    if args.json:
        print(json.dumps(headers, ensure_ascii=False))
    else:
        for key, value in headers.items():
            print(key + ': ' + value)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

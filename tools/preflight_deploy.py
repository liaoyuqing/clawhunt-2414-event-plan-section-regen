'''strict 启动自检：配置不可用时打印 ConfigError 并以退出码 2 结束。

不在仓库内写死任何密钥：检测的是当前进程环境变量。
'''
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def main() -> int:
    try:
        from app.core.config import get_settings

        get_settings()
    except Exception as exc:  # noqa: BLE001 - 任何配置错误都必须阻止启动
        print(type(exc).__name__ + ': ' + str(exc), file=sys.stderr)
        return 2
    print('config_ok')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

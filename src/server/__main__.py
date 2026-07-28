"""Agent Loom 后端服务入口。

启动方式：
    python -m src.server
    python -m src.server --host 0.0.0.0 --port 8765

命令行参数：
    --host   监听地址（默认：localhost）
    --port   监听端口（默认：8765）
    --reload 开发模式热重载
"""

from __future__ import annotations

import argparse
import sys
from typing import Sequence

from src.server.app import DEFAULT_HOST, DEFAULT_PORT, run_server


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """解析命令行参数。

    Args:
        argv: 命令行参数列表，None 时使用 sys.argv。

    Returns:
        解析后的 Namespace。
    """
    parser = argparse.ArgumentParser(
        prog="loom-server",
        description="Agent Loom 后端服务：供 IDE 插件接入",
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"监听地址（默认：{DEFAULT_HOST}）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"监听端口（默认：{DEFAULT_PORT}）",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="开发模式：代码变更时自动重载",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """主入口函数。

    Args:
        argv: 命令行参数，None 时使用 sys.argv。

    Returns:
        进程退出码。
    """
    args = parse_args(argv)
    try:
        run_server(host=args.host, port=args.port)
    except KeyboardInterrupt:
        print("\n[Agent Loom Server] 已停止")
        return 0
    except ImportError as e:
        print(
            f"[启动失败] 缺少依赖：{e}\n"
            "请安装服务端依赖：pip install fastapi uvicorn",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

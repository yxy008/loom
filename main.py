"""项目入口（兼容旧版）：直接 python main.py 启动。

实际入口逻辑在 src/cli/__main__.py，这里只做转发，
保证 `python main.py` 与 `harness` 命令行为一致。

使用方式：
    python main.py                  # 启动交互式 REPL
    python main.py --once "任务"    # 单次执行
"""

import sys

from src.cli.__main__ import main

if __name__ == "__main__":
    sys.exit(main())

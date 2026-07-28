"""支持 python -m harness 启动（要求项目根目录可被识别为命名空间）。

实际使用建议直接运行 python main.py。
"""

import sys

from main import main

if __name__ == "__main__":
    sys.exit(main())

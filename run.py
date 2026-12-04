"""寒淋笔记启动入口（双击 exe / 命令行 python run.py）。"""
import sys

from timodesk.activation import forward_plain_launch


if __name__ == "__main__":
    if forward_plain_launch():
        sys.exit(0)
    from timodesk.app import run

    sys.exit(run())

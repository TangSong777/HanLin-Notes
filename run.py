"""寒淋笔记启动入口（双击 exe / 命令行 python run.py）。"""
import sys
import traceback
from pathlib import Path


def _write_startup_error(exc: BaseException) -> None:
    """启动阶段就崩掉时也要留下痕迹。

    app.py 里的 excepthook 要等 Qt 起来之后才装得上，发生在「导入模块」阶段的
    异常（缺 DLL、打包漏文件）会让程序静默退出，用户只看到双击没反应。
    这里在导入 timodesk 之前就把入口包起来，出错时写 Data/startup-error.log。
    """
    try:
        if getattr(sys, "frozen", False):
            base = Path(sys.executable).parent
        else:
            base = Path(__file__).resolve().parent
        target = base / "Data"
        target.mkdir(parents=True, exist_ok=True)
        (target / "startup-error.log").write_text(
            "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
            encoding="utf-8",
            errors="replace",
        )
    except Exception:  # noqa: BLE001 - 日志失败不能再抛，否则就真没痕迹了
        pass


def main() -> int:
    try:
        from timodesk.activation import forward_plain_launch

        if forward_plain_launch():
            return 0
        from timodesk.app import run

        return run()
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001 - 兜住启动期所有异常
        _write_startup_error(exc)
        raise


if __name__ == "__main__":
    sys.exit(main())

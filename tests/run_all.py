"""跑 tests/ 下全部 test_*.py。

用法（在仓库根目录）：
    python tests/run_all.py
    python tests/run_all.py --portable <独立的便携构建目录>

每个脚本都是独立进程，工作目录固定为仓库根，并把仓库根放进 PYTHONPATH，
这样测试里 `import timodesk` 才能找到包。
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# 字体布局和安装后的窗口可见性需要使用真实平台。
REAL_PLATFORM_TESTS = {"test_pdf.py", "test_portable.py", "test_ui.py"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--portable", type=Path, help="包含 HanLin-Notes.exe 且无现有 Data 的目录")
    args = parser.parse_args()
    files = sorted(ROOT.glob("tests/test_*.py"))
    if args.portable is None:
        files = [file for file in files if file.name != "test_portable.py"]
    if not files:
        print("没找到测试脚本")
        return 1
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    # 测试会连着建几十个主窗口，走离屏平台就不再往屏幕上闪。
    # 需要真实渲染的（PDF 尺寸断言依赖字体）单独退回真实平台。
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    bad: list[str] = []
    for f in files:
        command = [sys.executable, str(f)]
        if f.name == "test_portable.py":
            command.append(str(args.portable.resolve()))
        run_env = dict(env)
        if f.name in REAL_PLATFORM_TESTS:
            run_env.pop("QT_QPA_PLATFORM", None)
        try:
            r = subprocess.run(
                command,
                cwd=str(ROOT),
                env=run_env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=600,
            )
            rc = r.returncode
            out = (r.stderr if rc != 0 else "") or r.stdout or ""
        except subprocess.TimeoutExpired:
            rc, out = 99, "超时"
        tail = [line.strip() for line in out.strip().splitlines() if line.strip()]
        last = tail[-1] if tail else "（无输出）"
        # 只有「非零失败数」才算失败：「0 FAIL」「PASS」都不算
        failed_mark = re.search(r"[1-9]\d*\s*(FAIL|failed|项失败)", last)
        ok = rc == 0 and not failed_mark
        if not ok:
            # 有些用例依赖真实按键与焦点（如 test_undo 的 QShortcut），连着建几十
            # 个窗口偶尔会漏一次；重跑一遍仍失败才算真失败，避免噪音掩盖回归。
            try:
                retry = subprocess.run(
                    command,
                    cwd=str(ROOT),
                    env=run_env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=600,
                )
            except subprocess.TimeoutExpired:
                retry = None
            if retry is not None:
                r_tail = [line.strip() for line in (retry.stdout or "").strip().splitlines() if line.strip()]
                r_last = r_tail[-1] if r_tail else "（无输出）"
                r_fail = re.search(r"[1-9]\d*\s*(FAIL|failed|项失败)", r_last)
                if retry.returncode == 0 and not r_fail:
                    ok = True
                    last = f"{r_last}（首次失败，重跑通过）"
        print(f"{'OK ' if ok else 'BAD'} {f.name:<26} {last}")
        if not ok:
            bad.append(f.name)
    print(f"\n{len(files) - len(bad)}/{len(files)} 通过" + (f"；失败：{', '.join(bad)}" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())

"""构建独立程序和安装包。默认只构建，显式 --sync 或 --desktop 才部署。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ICON = ROOT / "assets" / "hanlin-notes.ico"

EXCLUDES = [
    "tkinter",
    "matplotlib",
    "numpy",
    "pandas",
    "flask",
    "scipy",
    "IPython",
    "pytest",
]

# 裁掉用不到的 Qt 运行库：Qt 的 QML/Quick/PDF/虚拟键盘/WebSockets/DBus/Network 我们都没用，
# ANGLE（libEGL + libGLESv2）在桌面 OpenGL 可用的机器上也不会走。
# 这些文件删掉后主程序、导入导出、图库、PDF 导出都实测正常（Qt 仍然保留 icudt/opengl32sw，
# 前者缺了中文会起不来，后者是给没有显卡驱动（远程桌面/虚拟机）的机器兜底的）。
PRUNE = [
    "Qt5Qml_conda.dll",
    "Qt5QmlModels_conda.dll",
    "Qt5Quick_conda.dll",
    "Qt5Pdf_conda.dll",
    "Qt5VirtualKeyboard_conda.dll",
    "Qt5WebSockets_conda.dll",
    "Qt5DBus_conda.dll",
    "libGLESv2.dll",
    "libEGL.dll",
]


def version() -> str:
    ns: dict = {}
    exec((ROOT / "timodesk" / "__init__.py").read_text(encoding="utf-8"), ns)  # noqa: S102
    return ns.get("__version__", "0.0.0")


def pyinstaller(work: Path, *args: str) -> None:
    env = dict(os.environ)
    env["PYINSTALLER_CONFIG_DIR"] = str(work / "cache")
    # PyInstaller also searches PATH for transitive DLLs. Keep other tools'
    # bundled image codecs out of this interpreter's Qt dependency graph.
    if sys.platform == "win32":
        windows = Path(os.environ["SystemRoot"])
        search = []
        for root in dict.fromkeys((Path(sys.prefix), Path(sys.base_prefix))):
            search.extend((root, root / "DLLs", root / "Library" / "bin", root / "Scripts"))
        search.extend((windows / "System32", windows))
        env["PATH"] = os.pathsep.join(str(path) for path in search if path.is_dir())
    env["PYTHONIOENCODING"] = "utf-8"
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", *args]
    print("  $", " ".join(cmd))
    subprocess.run(cmd, cwd=ROOT, env=env, check=True)


def build_main(dist: Path, work: Path, app_dir: Path) -> None:
    print("[1/2] 打包主程序…")
    if app_dir.exists():
        # PyInstaller replaces the named output directory.
        if app_dir.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or any(
            item.name not in {"HanLin-Notes.exe", "_internal", "LICENSE.txt"} for item in app_dir.iterdir()
        ):
            raise SystemExit(f"输出目录含已有数据，请用 --dist 指定独立的构建目录：{app_dir}")
    args = [
        "--distpath", str(dist), "--workpath", str(work), "--specpath", str(work),
        "--windowed",
        "--name",
        "HanLin-Notes",
        "--icon",
        str(ICON),
        "--add-data",
        f"{ICON};assets",
    ]
    for m in EXCLUDES:
        args += ["--exclude-module", m]
    args.append(str(ROOT / "run.py"))
    pyinstaller(work, *args)
    if not (app_dir / "HanLin-Notes.exe").is_file():
        raise SystemExit("主程序没有打出来：" + str(app_dir))
    prune(app_dir)
    shutil.copy2(ROOT / "LICENSE", app_dir / "LICENSE.txt")


def prune(app_dir: Path) -> None:
    """删掉确定用不到的 Qt 运行库，减掉约 22 MB。"""
    internal = app_dir / "_internal"
    saved = 0
    removed = []
    for name in PRUNE:
        p = internal / name
        if p.exists():
            saved += p.stat().st_size
            p.unlink()
            removed.append(name)
    if removed:
        print(f"      裁剪 {len(removed)} 个 Qt 库，省 {saved / 1024 / 1024:.1f} MB")


def find_iscc() -> Path:
    on_path = shutil.which("ISCC.exe")
    if on_path:
        return Path(on_path)
    for base in (Path(os.environ["LOCALAPPDATA"]) / "Programs",
                 Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")),
                 Path(os.environ["ProgramFiles"])):
        candidate = base / "Inno Setup 6" / "ISCC.exe"
        if candidate.is_file():
            return candidate
    raise SystemExit("找不到 ISCC.exe，请使用 Inno Setup 6.6 或更新版本。")


def build_setup(dist: Path, app_dir: Path, iscc: Path) -> None:
    print("[2/2] 编译 HanLin 安装向导…")
    package_version = version()
    subprocess.run(
        [str(iscc), f"/DPayloadDir={app_dir}", f"/DMyAppVersion={package_version}",
         f"/O{dist}", str(ROOT / "installer" / "HanLin-Notes.iss")],
        cwd=ROOT, check=True,
    )
    exe = dist / f"HanLin-Notes-Setup-{package_version}.exe"
    if not exe.is_file() or not exe.stat().st_size:
        raise SystemExit(f"安装器没有打出来：{exe}")
    mb = exe.stat().st_size / 1024 / 1024
    print(f"\n完成：{exe}  ({mb:.1f} MB)   版本 {version()}")


def desktop_dir() -> Path:
    """当前用户的桌面目录（可能被重定向到别的盘）。"""
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders",
            ) as key:
                value, _ = winreg.QueryValueEx(key, "Desktop")
                if value:
                    path = Path(os.path.expandvars(value))
                    if path.is_dir():
                        return path
        except OSError:
            pass
    for name in ("Desktop", "桌面"):
        path = Path.home() / name
        if path.is_dir():
            return path
    return Path.home() / "Desktop"


PARTS = ("HanLin-Notes.exe", "_internal", "LICENSE.txt")


def file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def hashes(root: Path, paths) -> dict[str, str]:
    result = {}
    for item in paths:
        if item.is_symlink() or item.is_junction():
            raise ValueError(f"程序目录含链接：{item}")
        if item.is_file():
            result[item.relative_to(root).as_posix()] = file_hash(item)
    return result


def program_files(root: Path) -> dict[str, str]:
    paths = [root / part for part in PARTS]
    if not paths[0].is_file() or not paths[1].is_dir() or not paths[2].is_file():
        raise ValueError("程序目录不完整")
    result = hashes(root, paths + list(paths[1].rglob("*")))
    if len(result) <= 2:
        raise ValueError("缺少运行依赖")
    return result


def source_files() -> dict[str, str]:
    paths = [ROOT / "run.py", ROOT / "LICENSE", ICON, Path(__file__).resolve()]
    paths.append(ROOT / "installer" / "HanLin-Notes.iss")
    paths.extend((ROOT / "installer" / "Brand").rglob("*"))
    inputs = hashes(ROOT, paths + list((ROOT / "timodesk").rglob("*.py")))
    inputs["python"] = sys.version
    inputs["interpreter"] = file_hash(Path(sys.executable))
    from importlib.metadata import version as distribution_version
    for package in ("pyinstaller", "pyinstaller-hooks-contrib", "PyQt5"):
        inputs[package] = distribution_version(package)
    return inputs


def sync_install(src: Path, dst: Path, expected: dict[str, str]) -> None:
    """Only swap known program components. Never stage Data into the target."""
    if dst == src or src in dst.parents or dst in src.parents:
        raise ValueError("部署位置与构建位置重叠")
    dst.mkdir(parents=True, exist_ok=True)
    if any((dst / part).is_symlink() or (dst / part).is_junction() for part in PARTS):
        raise ValueError("目标组件含链接")
    stage = Path(tempfile.mkdtemp(prefix=".update-", dir=dst))
    previous = stage / "previous"
    previous.mkdir()
    installed = []
    saved = []
    try:
        for part in PARTS:
            source = src / part
            if source.is_dir():
                shutil.copytree(source, stage / part)
            else:
                shutil.copy2(source, stage / part)
        if program_files(stage) != expected:
            raise OSError("暂存校验失败")
        for part in PARTS:
            current = dst / part
            if current.exists():
                current.rename(previous / part)
                saved.append(part)
            (stage / part).rename(current)
            installed.append(part)
        if program_files(dst) != expected:
            raise OSError("部署校验失败")
    except BaseException:
        for part in reversed(installed):
            (dst / part).rename(stage / part)
        for part in reversed(saved):
            (previous / part).rename(dst / part)
        shutil.rmtree(stage)
        raise
    shutil.rmtree(stage)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-main", action="store_true")
    staging = Path(tempfile.gettempdir()) / "HanLin-build" / "Notes"
    parser.add_argument("--dist", type=Path)
    parser.add_argument("--work", type=Path, default=staging / "build")
    parser.add_argument("--iscc", type=Path)
    parser.add_argument("--desktop", type=Path, help="覆盖日常使用目录（默认读注册表里的桌面）")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--sync", action="store_true", help="更新桌面程序")
    mode.add_argument("--no-sync", action="store_true", help="仅打包（默认）")
    args = parser.parse_args()
    if args.no_sync and args.desktop:
        parser.error("--no-sync 与 --desktop 不能同时使用")
    dist = (args.dist or ROOT / "dist").resolve()
    work = args.work.resolve()
    portable = dist if args.dist else staging / "dist"
    app_dir = portable / "HanLin-Notes"
    iscc = args.iscc.resolve() if args.iscc else find_iscc()
    manifest = portable / "program-files.json"
    sources = portable / "build-sources.json"
    before = source_files()
    if args.skip_main:
        if json.loads(sources.read_text("utf-8")) != before:
            raise SystemExit("上次构建与当前源码不一致")
        expected = json.loads(manifest.read_text("utf-8"))
        if program_files(app_dir) != expected:
            raise SystemExit("复用载荷校验失败")
    else:
        work.mkdir(parents=True, exist_ok=True)
        build_main(portable, work, app_dir)
        if before != source_files():
            raise SystemExit("构建期间源码发生变化")
        expected = program_files(app_dir)
        manifest.write_text(json.dumps(expected, sort_keys=True), encoding="utf-8")
        sources.write_text(json.dumps(before, sort_keys=True), encoding="utf-8")
    dist.mkdir(parents=True, exist_ok=True)
    build_setup(dist, app_dir, iscc)
    if program_files(app_dir) != expected or before != source_files():
        raise SystemExit("打包期间载荷或来源发生变化")
    setup = dist / f"HanLin-Notes-Setup-{version()}.exe"
    setup.with_suffix(".json").write_text(
        json.dumps({"sha256": file_hash(setup), "sources": before, "files": expected}, sort_keys=True),
        encoding="utf-8",
    )
    if args.sync or args.desktop:
        target = (args.desktop or (desktop_dir() / "HanLin-Notes")).resolve()
        updater = ROOT.parent / "Update-HanLin.ps1"
        canonical = ROOT.parent.parent / "HanLin-Notes"
        if updater.is_file() and target == canonical.resolve():
            subprocess.run(
                ["pwsh", "-NoProfile", "-File", str(updater), "-App", "Notes", "-BuiltPath", str(app_dir),
                 "-ExpectedManifest", str(manifest)],
                check=True,
            )
        else:
            sync_install(app_dir, target, expected)
            print(f"已校验 {len(expected)} 个程序文件：{target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

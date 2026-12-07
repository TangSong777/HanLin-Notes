"""整库加密（DataVault）的往返测试。"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from timodesk.store import Library  # noqa: E402
from timodesk.vault import Vault, VaultError, looks_sealed  # noqa: E402

ROOT = Path(__file__).resolve().parent / "worklib_vault"
PASSWORD = "vault-pass-2026"
failures = []


def check(name: str, ok: object) -> None:
    print(f"  {'PASS' if ok else 'FAIL'} {name}")
    if not ok:
        failures.append(name)


def expect_error(name: str, fn) -> None:
    try:
        fn()
        check(name, False)
    except VaultError:
        check(name, True)


shutil.rmtree(ROOT, ignore_errors=True)

# ---------- 建一个明文库 ----------
lib = Library(ROOT)
topic = lib.add_topic("加密测试")
note = lib.add_note(topic.id, content="第一行\n第二行里有秘密")
lib.save()

vault = Vault(ROOT)
check("初始未启用", not vault.enabled())
check("初始未解锁", not vault.unlocked)
check("明文库里没有密文", not looks_sealed((ROOT / "library.json").read_bytes()))

# ---------- 开启加密 ----------
count = vault.init(PASSWORD)
check("加密了若干文件", count >= 2)
check("启用后 enabled", vault.enabled())
check("索引变成密文", looks_sealed((ROOT / "library.json").read_bytes()))
check("正文变成密文", looks_sealed((ROOT / "notes" / f"{note.id}.md").read_bytes()))

# 附件目录不加密
att = ROOT / "attachments"
att.mkdir(parents=True, exist_ok=True)
img = att / "a.png"
img.write_bytes(b"\x89PNG\r\n\x1a\nfake")
vault.seal_tree()
check("附件保持明文", img.read_bytes().startswith(b"\x89PNG"))

# ---------- 未解锁就读取 ----------
# 解锁状态在进程内共享，先锁定再测
vault.lock()
other = Vault(ROOT)
expect_error("未解锁读索引报错", lambda: other.read_bytes(ROOT / "library.json"))
expect_error("未解锁写文件报错", lambda: other.write_text(ROOT / "notes" / "x.md", "x"))
check("未解锁读附件正常", other.read_bytes(img) == b"\x89PNG\r\n\x1a\nfake")

# ---------- 解锁 ----------
expect_error("错口令解锁失败", lambda: other.unlock("wrong-pass-2026"))
other.unlock(PASSWORD)
check("对口令解锁成功", other.unlocked)
check("解锁后能读回索引", '"topics"' in other.read_text(ROOT / "library.json"))
check("解锁后能读回正文", "秘密" in other.read_text(ROOT / "notes" / f"{note.id}.md"))

# ---------- 库层往返 ----------
lib2 = Library(ROOT)
lib2.load()
check("库加载成功", lib2.load_error is None)
check("笔记条数对", len(lib2.notes) == 1)
check("正文能读回", lib2.content(note.id) == "第一行\n第二行里有秘密")

lib2.set_content(note.id, "改过的内容")
lib2.save()
check("改完仍是密文", looks_sealed((ROOT / "notes" / f"{note.id}.md").read_bytes()))
lib3 = Library(ROOT)
lib3.load()
check("重开读回改动", lib3.content(note.id) == "改过的内容")

# ---------- AAD 绑定路径 ----------
blob = (ROOT / "notes" / f"{note.id}.md").read_bytes()
moved = ROOT / "notes" / "moved.md"
moved.write_bytes(blob)
expect_error("换个文件名解不开", lambda: other.read_bytes(moved))
moved.unlink()

# ---------- 篡改检测 ----------
tampered = bytearray(blob)
tampered[-1] ^= 0xFF
bad = ROOT / "notes" / f"{note.id}.md"
bad.write_bytes(bytes(tampered))
expect_error("改一个字节解不开", lambda: other.read_bytes(bad))
bad.write_bytes(blob)

# ---------- 关闭加密 ----------
other.forget()
check("关闭后不再启用", not Vault(ROOT).enabled())
check("索引回到明文", not looks_sealed((ROOT / "library.json").read_bytes()))
check("正文回到明文", "改过的内容" in (ROOT / "notes" / f"{note.id}.md").read_text(encoding="utf-8"))

# 短口令
expect_error("口令太短被拒", lambda: Vault(ROOT).init("short"))

print("\n== 重复开启加密要被拒 ==")
AGAIN = Path("worklib_vault_again")

# ---------- 运行中开启整库加密：库对象与历史版本要跟着走 ----------
LIVE = Path("worklib_vault_live")
shutil.rmtree(LIVE, ignore_errors=True)
live = Library(LIVE).load()
live_topic = live.add_topic("运行中加密")
live_note = live.add_note(live_topic.id, content="加密前的正文", title="一条笔记")
live.save()

ui_vault = Vault(LIVE)
ui_vault.init(PASSWORD)
check("运行中开启后正文已加密", looks_sealed((LIVE / "notes" / (live_note.id + ".md")).read_bytes()))
check("运行中开启后库对象仍读到明文", live.content(live_note.id) == "加密前的正文")

live.set_content(live_note.id, "加密之后又改一次")
live.save()
check("后续保存写成密文", looks_sealed((LIVE / "notes" / (live_note.id + ".md")).read_bytes()))
check("后续保存内容没丢", live.content(live_note.id) == "加密之后又改一次")

hist_files = sorted((LIVE / "history").rglob("*.json"))
check("加密期间改过正文会留历史版本", len(hist_files) >= 1)
check("历史版本也是密文", bool(hist_files) and looks_sealed(hist_files[0].read_bytes()))

# 解锁状态在进程内是共享的（Library 与界面里的 DataVault 共用同一把钥匙），
# 所以「没解锁」只能在新进程里验证——这才是用户重启程序时的真实处境。
probe = subprocess.run(
    [
        sys.executable,
        "-c",
        (
            "import sys; sys.path.insert(0, r'%s');"
            "from timodesk.store import Library;"
            "lib = Library(r'%s').load();"
            "print(len(lib.notes), bool(lib.load_error))"
        )
        % (Path(__file__).resolve().parent.parent, LIVE.resolve()),
    ],
    capture_output=True,
    text=True,
    encoding="utf-8",
    env={**os.environ, "PYTHONIOENCODING": "utf-8"},
)
check("新进程未解锁时读到空库并记下原因", probe.stdout.strip() == "0 True")
locked = Library(LIVE)
locked.vault.unlock(PASSWORD)
locked.load()
check("解锁后正文读得回来", locked.content(live_note.id) == "加密之后又改一次")
check("解锁后历史版本可读", locked.history.count(live_note.id) >= 1)

shutil.rmtree(AGAIN, ignore_errors=True)
AGAIN.mkdir()
seed = Library(AGAIN).load()
seed.add_note(seed.add_topic("x").id, "note", "正文")
seed.save()
v_again = Vault(AGAIN)
v_again.init("first-pass-2026")
before = (AGAIN / "library.json").read_bytes()
try:
    Vault(AGAIN).init("second-pass-2027")
    check("二次 init 被拒", False)
except VaultError as exc:
    check("二次 init 被拒", "已经加密" in str(exc))
check("被拒后密文没被二次加密", (AGAIN / "library.json").read_bytes() == before)
v_again.lock()
v_again.unlock("first-pass-2026")
check("原口令仍能打开", "notes" in v_again.read_text(AGAIN / "library.json"))
shutil.rmtree(AGAIN, ignore_errors=True)

shutil.rmtree(ROOT, ignore_errors=True)
print()
print(f"{len(failures)} 项失败" if failures else "全部通过")
sys.exit(1 if failures else 0)

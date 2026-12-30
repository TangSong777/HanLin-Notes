"""账号密码「查看 / 隐藏 / 修改 / 复制」的交互测试：真实 MainWindow + 真实控件。"""

import os
import shutil
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtWidgets import QApplication, QDialog, QLineEdit  # noqa: E402

from timodesk.secrets import SecretError, SecretVault, current_vault, use_vault  # noqa: E402
from timodesk.settings import Settings  # noqa: E402
from timodesk.store import Library  # noqa: E402
from timodesk.ui.main_window import MainWindow  # noqa: E402

app = QApplication([])

work = Path("worklib_pwui")
shutil.rmtree(work, ignore_errors=True)
work.mkdir()

lib = Library(work).load()
topic = lib.add_topic("测试")
vault = SecretVault(Settings(work))
vault.set_password("pw-check-2026")
use_vault(vault)

a1 = lib.add_note(topic.id, "account", "", title="某站账号")
a1.account = "user@example.com"
a1.remark = "工作用"
a1.password = vault.seal("MyS3cret!", a1.id)
a1.password_plain = "MyS3cret!"
a2 = lib.add_note(topic.id, "account", "", title="没密码的账号")
a2.account = "nopass@example.com"
plain = lib.add_note(topic.id, "note", "普通便签")
lib.save()

window = MainWindow(lib)
window.show()
app.processEvents()
ed = window.editor

PASSED = 0
TOTAL = 0
FAILS = []


def check(name, ok, detail=""):
    global PASSED, TOTAL
    TOTAL += 1
    if ok:
        PASSED += 1
        print(f"  OK   {name}")
    else:
        print(f"  FAIL {name}  {detail}")
        FAILS.append(name)


def dump(tag):
    e = ed.password_edit
    print(
        f"[{tag}] state={ed._pw_state:6} echo={'Normal' if e.echoMode() == QLineEdit.Normal else 'Password':8} "
        f"text={e.text()!r:14} view={ed.btn_pw_view.text()} edit={ed.btn_pw_edit.text()} "
        f"enabled={ed.btn_pw_view.isEnabled()} ph={e.placeholderText()!r}"
    )


print("\n== 1. 初始态（set_note 之后）==")
ed.set_note(a1)
app.processEvents()
dump("masked")
check("初始状态是 masked", ed._pw_state == "masked")
check("输入框为空", ed.password_edit.text() == "")
check("回显是密文", ed.password_edit.echoMode() == QLineEdit.Password)
check("查看按钮可用", ed.btn_pw_view.isEnabled())
check("按钮写着查看", ed.btn_pw_view.text() == "查看")
check("修改按钮写成修改", ed.btn_pw_edit.text() == "修改")
check("占位符提示已加密", "已加密" in ed.password_edit.placeholderText())

print("\n== 2. 点「查看」==")
ed._view_password()
app.processEvents()
dump("shown")
check("状态变 shown", ed._pw_state == "shown")
check("显示的是明文", ed.password_edit.text() == "MyS3cret!")
check("回显变普通", ed.password_edit.echoMode() == QLineEdit.Normal)
check("按钮变隐藏", ed.btn_pw_view.text() == "隐藏")
check("定时器在跑", ed._pw_timer.isActive())
check("定时器 45 秒", ed._pw_timer.interval() == 45000, ed._pw_timer.interval())

print("\n== 3. 点「隐藏」==")
ed._hide_password()
app.processEvents()
dump("masked-again")
check("状态回 masked", ed._pw_state == "masked")
check("输入框清空", ed.password_edit.text() == "")
check("回显回密文", ed.password_edit.echoMode() == QLineEdit.Password)
check("按钮回查看", ed.btn_pw_view.text() == "查看")
check("定时器停了", not ed._pw_timer.isActive())

print("\n== 4. 隐藏后按 Ctrl+Z（undo 栈是否残留明文）==")
ed._view_password()
app.processEvents()
ed._hide_password()
app.processEvents()
ed.password_edit.setFocus()
ed.password_edit.undo()
app.processEvents()
leaked = ed.password_edit.text()
dump("after-undo")
check("undo 栈里没有明文", "MyS3cret!" not in leaked, f"泄露为 {leaked!r}")

print("\n== 5. 45 秒自动隐藏（把间隔改短来模拟）==")
ed._view_password()
app.processEvents()
ed._pw_timer.stop()
ed._pw_timer.start(250)
deadline = time.time() + 1.2
while time.time() < deadline:
    app.processEvents()
    time.sleep(0.03)
dump("auto-hidden")
check("超时后自动隐藏", ed._pw_state == "masked" and ed.password_edit.text() == "")

print("\n== 6. 编辑态：设新密码 → 落盘密文 ==")
ed.set_note(a1)
app.processEvents()
ed._edit_password()
app.processEvents()
dump("edit")
check("状态变 edit", ed._pw_state == "edit")
check("编辑态输入框为空", ed.password_edit.text() == "")
check("提示可清除", "留空" in ed.password_edit.placeholderText())
ed.password_edit.setText("NewPass9")
app.processEvents()
ed.flush_note()
stored = lib.notes[a1.id].password
check("落盘是密文", stored.startswith("HLP1:"), stored[:16])
check("能解回新密码", vault.unseal(stored, a1.id) == "NewPass9")
check("内存明文同步", lib.notes[a1.id].password_plain == "NewPass9")

print("\n== 7. 编辑态直接切走，未提交的内容是否残留 ==")
ed._edit_password()
app.processEvents()
ed.password_edit.setText("打字一半")
app.processEvents()
ed.set_note(a2)  # 切到另一条
app.processEvents()
dump("switched")
check("切走后状态复位", ed._pw_state == "masked")
check("切走后输入框清空", ed.password_edit.text() == "")
check("a1 的密码没被写入半截内容", vault.unseal(lib.notes[a1.id].password, a1.id) == "NewPass9")

print("\n== 8. 没有密码的账号 ==")
ed.set_note(a2)
app.processEvents()
dump("no-pass")
check("查看按钮禁用", not ed.btn_pw_view.isEnabled())
check("按钮写着设置", ed.btn_pw_edit.text() == "设置")
check("占位符写未设置", ed.password_edit.placeholderText() == "未设置")
ed._view_password()  # 点查看应转到「设置」流程
app.processEvents()
dump("view-on-empty")
check("空密码点查看进入编辑态", ed._pw_state == "edit")

print("\n== 9. 复制密码 ==")
ed.set_note(a1)
app.processEvents()
QApplication.clipboard().clear()
ed._copy_password()
app.processEvents()
copied = QApplication.clipboard().text()
check("masked 态复制到明文", copied == "NewPass9", copied)
ed._view_password()
app.processEvents()
QApplication.clipboard().clear()
ed._copy_password()
app.processEvents()
check("shown 态复制到明文", QApplication.clipboard().text() == "NewPass9")

print("\n== 10. 锁定后再查看 / 复制（应要求解锁，而不是直接给明文）==")
from timodesk.ui import editor as editor_mod  # noqa: E402

original_exec = editor_mod.VaultDialog.exec_
editor_mod.VaultDialog.exec_ = lambda self: QDialog.Rejected  # 用户点取消
ed.set_note(a1)
app.processEvents()
vault.lock()
ed._view_password()
app.processEvents()
dump("locked-view")
check("锁定态点查看不显示明文", ed._pw_state == "masked" and ed.password_edit.text() == "")
QApplication.clipboard().clear()
ed._copy_password()
app.processEvents()
check("锁定态点复制不写剪贴板", QApplication.clipboard().text() == "")
before_copy = set(lib.notes)
window._duplicate_note(a1)
check("取消解锁时不产生账号副本", set(lib.notes) == before_copy)
editor_mod.VaultDialog.exec_ = original_exec
vault.unlock("pw-check-2026")

print("\n== 11. 密码进不了 md 正文 / 不进索引明文 ==")
raw = (work / "library.json").read_text(encoding="utf-8")
check("索引里没有明文密码", "NewPass9" not in raw and "MyS3cret!" not in raw)
check("索引里没有 password_plain 字段", "password_plain" not in raw)

print("\n== 12. shown 态只读（不能顺手改明文）==")
ed.set_note(a1)
app.processEvents()
ed._view_password()
app.processEvents()
check("shown 态输入框只读", ed.password_edit.isReadOnly())
ed._hide_password()
app.processEvents()
check("隐藏后恢复可编辑", not ed.password_edit.isReadOnly())
ed._edit_password()
app.processEvents()
check("编辑态可编辑", not ed.password_edit.isReadOnly())

print("\n== 13. 窗口失焦自动隐藏 ==")
from PyQt5.QtCore import QEvent  # noqa: E402

ed._view_password()
app.processEvents()
check("显示中", ed._pw_state == "shown")
deactivate = QEvent(QEvent.WindowDeactivate)
QApplication.sendEvent(window, deactivate)
app.processEvents()
dump("after-deactivate")
check("切到别的程序后自动隐藏", ed._pw_state == "masked" and ed.password_edit.text() == "")

print("\n== 14. 复制密码到剪贴板 ==")
ed.set_note(a1)
app.processEvents()
QApplication.clipboard().clear()
ed._copy_password()
app.processEvents()
check("复制到剪贴板", QApplication.clipboard().text() == "NewPass9")
check("不再挂剪贴板清理定时器", not hasattr(ed, "_clip_timer"))
QApplication.clipboard().clear()

print("\n== 15. 批量加载期间不触发保存 ==")
ed.set_note(plain)
app.processEvents()
check("切到普通便签后密码区复位", ed._pw_state == "masked" and ed.password_edit.text() == "")
check("加载结束后 _loading 归位", ed._loading is False)

print("\n== 16. 「查看 / 隐藏」按钮真的能来回切 ==")
ed.set_note(lib.notes[a1.id])
app.processEvents()
check("起始是遮罩态", ed._pw_state == "masked")
check("按钮写着「查看」", ed.btn_pw_view.text() == "查看")
ed.btn_pw_view.click()
app.processEvents()
check("点一下显示明文", ed._pw_state == "shown" and ed.password_edit.text() == "NewPass9")
check("按钮变成「隐藏」", ed.btn_pw_view.text() == "隐藏")
ed.btn_pw_view.click()
app.processEvents()
check("再点一下收起", ed._pw_state == "masked" and ed.password_edit.text() == "")
check("按钮变回「查看」", ed.btn_pw_view.text() == "查看")
ed.btn_pw_view.click()
app.processEvents()
ed.btn_pw_view.click()
app.processEvents()
check("连点两下回到遮罩态", ed._pw_state == "masked")

window._duplicate_note(a1)
new_id, = set(lib.notes) - before_copy
saved_copy = Library(work).load().notes[new_id]
check("副本按新 ID 保护账号密码", saved_copy.password != a1.password
      and vault.unseal(saved_copy.password, new_id) == "NewPass9")
check("创建副本时不保留明文", not lib.notes[new_id].password_plain and b"NewPass9" not in lib.json_path.read_bytes())
window.undo()
check("撤销复制保留原账号", set(lib.notes) == before_copy)
window.redo()
check("重做后账号副本仍可读", vault.unseal(lib.notes[new_id].password, new_id) == "NewPass9")

print(f"\n{PASSED}/{TOTAL} PASS")
if FAILS:
    print("FAILED: " + ", ".join(FAILS))
shutil.rmtree(work, ignore_errors=True)

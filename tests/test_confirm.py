"""自绘确认框在高 DPI 下的长正文和键盘行为。"""
import os

os.environ["QT_SCALE_FACTOR"] = "2"

from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QPushButton, QTextBrowser, QWidget

from timodesk.ui import title_bar
from timodesk.ui.dialogs import MessageDialog
from timodesk.ui.theme import app_qss


app = QApplication([])
app.setStyleSheet(app_qss())
title_bar.motion_enabled = lambda: False
work = app.primaryScreen().availableGeometry()
owner = QWidget()
owner.setGeometry(work.right() - 365, work.bottom() - 265, 350, 250)
owner.show()

message = "\n".join(f"这里是需要完整显示的第 {i} 条记录。" for i in range(220))
dialog = MessageDialog(owner, "彻底删除", message, "删除", "取消", danger=True)
dialog.show()
app.processEvents()

assert work.contains(dialog.frameGeometry())
body = dialog.findChild(QTextBrowser)
assert body.toPlainText() == message
scrollbar = body.verticalScrollBar()
assert scrollbar.maximum() > 0
scrollbar.setValue(scrollbar.maximum())
assert scrollbar.value() == scrollbar.maximum()
actions = {button.text(): button for button in dialog.findChildren(QPushButton)}
assert all(work.contains(button.mapToGlobal(button.rect().center())) for button in actions.values())
QTest.keyClick(dialog, Qt.Key_Return)
assert not dialog.ok and not dialog.isVisible()

notice = MessageDialog(owner, "说明", "已完成。", "关闭")
notice.show()
app.processEvents()
QTest.keyClick(notice, Qt.Key_Return)
assert notice.ok and not notice.isVisible()
print("PASS 200% 缩放下长说明可滚动，Enter 默认取消确认或关闭单操作提示")

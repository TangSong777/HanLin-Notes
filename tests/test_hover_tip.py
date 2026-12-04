"""自绘悬浮提示在列表数据变化后必须收起。"""
from PyQt5.QtCore import QEvent, QPoint
from PyQt5.QtGui import QHelpEvent, QMoveEvent
from PyQt5.QtWidgets import QApplication, QListWidget, QListWidgetItem, QPushButton, QWidget

from timodesk.ui.hover_tip import HoverTips


app = QApplication([])
tips = HoverTips(app)
app.installEventFilter(tips)
view = QListWidget()
view.resize(280, 150)
item = QListWidgetItem("示例附件", view)
item.setToolTip("原附件名称")
for number in range(50):
    view.addItem(f"记录 {number}")
view.show()
view.activateWindow()
app.processEvents()


def show_first(name):
    point = view.visualItemRect(item).center()
    viewport = view.viewport()
    app.sendEvent(viewport, QHelpEvent(QEvent.ToolTip, point, viewport.mapToGlobal(point)))
    assert tips.bubble.isVisible()
    assert tips.bubble.document.toPlainText() == name


show_first("原附件名称")
item.setToolTip("新附件名称")
assert not tips.bubble.isVisible()
show_first("新附件名称")
view.verticalScrollBar().setValue(view.verticalScrollBar().maximum())
assert not tips.bubble.isVisible()
view.verticalScrollBar().setValue(0)
show_first("新附件名称")
view.clear()
assert not tips.bubble.isVisible()
print("PASS 悬浮提示在更名、滚动或清空列表时收起")

parent = QWidget()
parent.resize(240, 100)
button = QPushButton("设置", parent)
button.setToolTip("设置说明")
parent.show()
app.processEvents()
point = button.rect().center()
position = button.mapToGlobal(point)
app.sendEvent(button, QHelpEvent(QEvent.ToolTip, point, position))
assert tips.bubble.isVisible()
app.sendEvent(parent, QMoveEvent(QPoint(20, 20), QPoint(0, 0)))
assert not tips.bubble.isVisible()
app.sendEvent(button, QHelpEvent(QEvent.ToolTip, point, position + QPoint(500, 0)))
assert not tips.bubble.isVisible()
app.sendEvent(button, QHelpEvent(QEvent.ToolTip, point, position))
assert tips.bubble.isVisible()
parent.setEnabled(False)
assert not tips.bubble.isVisible()
parent.setEnabled(True)
button.move(parent.width(), 0)
app.sendEvent(button, QHelpEvent(QEvent.ToolTip, point, button.mapToGlobal(point)))
assert not tips.bubble.isVisible()
print("PASS 控件祖先移动或禁用时收起提示，越界请求不显示")

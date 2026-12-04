"""大图查看器：适应窗口、滚轮缩放、切换。"""
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, ".")
from PyQt5.QtCore import QPoint, QPointF, Qt
from PyQt5.QtGui import QColor, QImage, QWheelEvent
from PyQt5.QtWidgets import QApplication

from timodesk.ui.editor import ImageViewer
from timodesk.ui.theme import app_qss

app = QApplication(sys.argv)
app.setStyleSheet(app_qss())

ok = total = 0


def check(name, cond):
    global ok, total
    total += 1
    ok += 1 if cond else 0
    print(("  PASS " if cond else "  FAIL ") + name)


def wheel(dy=120, local=QPoint(10, 10), screen=QPoint(10, 10)):
    return QWheelEvent(
        QPointF(local), QPointF(screen), QPoint(0, 0), QPoint(0, dy),
        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False,
    )


v = ImageViewer(["tests/fixtures/viewer.png", "tests/fixtures/viewer.png"], 0)
v.resize(900, 640)
v.show()
app.processEvents()

check("适应窗口不放大", v.label.width() <= 192)
check("计数正确", v.counter.text().startswith("1 / 2"))

v.wheelEvent(wheel(120))
check("滚轮放大", v.zoom > 1.0)
check("放大后不再适应", v.label.width() > 192)

v.wheelEvent(wheel(-120))
check("滚轮缩小回到适应", v.zoom <= 0 or v.zoom < 1.25)

v.mouseDoubleClickEvent(wheel())
check("双击回到适应", v.zoom <= 0)
v.mouseDoubleClickEvent(wheel())
check("再双击切到 100%", abs(v.zoom - 1.0) < 1e-6)

v._step(1)
check("切到第二张", v.idx == 1)
v._step(1)
check("循环回第一张", v.idx == 0)

bad = ImageViewer(["_not_a_file.png"], 0)
bad.show()
app.processEvents()
check("坏图不崩", bad.counter.text().startswith("1 / 1"))

with TemporaryDirectory() as directory:
    path = str(Path(directory) / "large.jpg")
    large = QImage(3000, 2000, QImage.Format_RGB32)
    large.fill(QColor("#cc5544"))
    assert large.save(path, "JPEG")
    big = ImageViewer([path, "tests/fixtures/viewer.png"], 0)
    big.resize(900, 640)
    big.show()
    app.processEvents()
    original = big.label.image.cacheKey()
    base_width = big.label.width()
    viewport = big.scroll.viewport()
    center = viewport.rect().center()
    before = big.label.mapFromGlobal(viewport.mapToGlobal(center))
    app.sendEvent(viewport, wheel(120, center, viewport.mapToGlobal(center)))
    app.processEvents()
    after = big.label.mapFromGlobal(viewport.mapToGlobal(center))
    check("大图从适应比例逐级放大", abs(big.label.width() - base_width * 1.25) <= 2 and big.zoom < 1)
    check("滚轮缩放保留鼠标下的图片位置", abs(after.x() - before.x() * 1.25) < 6)
    big._step(1)
    big._step(1)
    check("来回翻图复用原图", big.label.image.cacheKey() == original)
    big.zoom = 8.0
    big._apply_zoom()
    app.processEvents()
    pixels = viewport.grab().toImage()
    color = pixels.pixelColor(pixels.width() // 2, pixels.height() // 2)
    check("800% 放大正确显示可见区", color.red() > 180 and big.label.width() == 24000)
    check("800% 仍然使用原尺寸图像绘制", big.label.image.width() == 3000)
    big.close()

print(f"\n{ok}/{total} PASS")
sys.exit(0 if ok == total else 1)

"""自绘列表控件：主题条目与笔记卡片。"""
from __future__ import annotations

import json
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

from PyQt5.QtCore import QEasingCurve, QMimeData, QPoint, QRect, QRectF, QSize, Qt, QTimer, QVariantAnimation, pyqtSignal
from PyQt5.QtGui import (
    QColor,
    QDrag,
    QFont,
    QFontMetrics,
    QPainter,
    QPen,
    QPixmap,
)
from PyQt5.QtWidgets import QApplication, QListView, QListWidget, QListWidgetItem, QScrollBar, QStyledItemDelegate, QStyle

from .hanlin_base import METRICS
from .motion import FAST, REORDER, SLOW, duration, mix

from ..store import TYPE_LABELS
from .theme import C, reading_font
from .thumbnails import file_revision, rounded_thumbnail
from .visuals import glyph, motion_enabled


def human_time(iso: str | None) -> str:
    """把 ISO 时间转成「今天 14:03 / 昨天 / 3 天前 / 2024-05-01」。"""
    if not iso:
        return ""
    try:
        txt = iso.replace("Z", "+00:00")
        dt = datetime.fromisoformat(txt).astimezone()
    except Exception:
        return iso[:10]
    now = datetime.now().astimezone()
    d = (now.date() - dt.date()).days
    if d == 0:
        return dt.strftime("今天 %H:%M")
    if d == 1:
        return dt.strftime("昨天 %H:%M")
    if d < 7:
        return f"{d} 天前"
    if dt.year == now.year:
        return dt.strftime("%m-%d")
    return dt.strftime("%Y-%m-%d")


def _wrap_lines(text: str, fm: QFontMetrics, width: int, max_lines: int) -> list[str]:
    """按像素宽度折行，返回至多 max_lines 行。"""
    text = " ".join(text.split())
    if not text:
        return []
    lines: list[str] = []
    rest = text
    while rest and len(lines) < max_lines:
        # Bracket the visible prefix before measuring it. Starting the binary
        # search at the midpoint would shape half of a long note for two lines.
        lo, hi = 0, min(32, len(rest))
        while hi < len(rest) and fm.horizontalAdvance(rest[:hi]) <= width:
            lo = hi
            hi = min(hi * 2, len(rest))
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if fm.horizontalAdvance(rest[:mid]) <= width:
                lo = mid
            else:
                hi = mid - 1
        if lo == 0:
            lo = 1
        lines.append(rest[:lo])
        rest = rest[lo:]
    if rest and lines:
        last = lines[-1]
        while last and fm.horizontalAdvance(last + "…") > width:
            last = last[:-1]
        lines[-1] = last + "…"
    return lines


class NoteCardDelegate(QStyledItemDelegate):
    """笔记列表卡片：类型 + 摘要 + 时间 + 颜色条 + 置顶。"""

    COVER_LIMIT = 256

    def __init__(self, lib, parent=None):
        super().__init__(parent)
        self.lib = lib
        self.show_topic = False
        self.show_checks = False
        self.term = ""  # 搜索词：命中处会在摘要里刷底色
        self._cover_refresh = 0
        self._covers: OrderedDict[Path, tuple[int, tuple[int, int, int, int] | None, QPixmap | None]] = OrderedDict()

    def refresh_covers(self) -> None:
        self._cover_refresh += 1

    def sizeHint(self, option, index) -> QSize:
        grid = self.parent()
        return grid.gridSize() if isinstance(grid, NoteList) and grid.gridSize().isValid() else QSize(274, 166)

    def _cover(self, note) -> QPixmap | None:
        if note.type != "gallery" or not note.images:
            return None
        path = self.lib.attachment_abspath(note.images[0])
        cached = self._covers.pop(path, None)
        if cached is not None and cached[0] == self._cover_refresh:
            self._covers[path] = cached
            return cached[2]

        # Revalidate once per list refresh; repeated paint events reuse the result.
        version = None
        cover = None
        try:
            version = file_revision(path)
            if cached is not None and cached[1] == version and cached[2] is not None:
                cover = cached[2]
            else:
                cover = rounded_thumbnail(path, 118, 16, cover=True)
        except (OSError, ValueError):
            pass
        self._covers[path] = (self._cover_refresh, version, cover)
        if len(self._covers) > self.COVER_LIMIT:
            self._covers.popitem(last=False)
        return cover

    def paint(self, painter: QPainter, option, index):
        note = self.lib.notes.get(index.data(Qt.UserRole))
        if note is None:
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        grid = self.parent()
        if isinstance(grid, NoteList):
            painter.setOpacity(grid.card_opacity)

        card = QRectF(option.rect).adjusted(5, 3, -8, -11)
        selected = bool(option.state & QStyle.State_Selected)
        focused = bool(option.state & QStyle.State_HasFocus)
        hovered = bool(option.state & QStyle.State_MouseOver)
        tracker = getattr(grid, "hover", None) if isinstance(grid, NoteList) else None
        hv = tracker.progress_for(index.row()) if tracker is not None else (1.0 if hovered else 0.0)
        painter.setPen(Qt.NoPen)
        # 悬停时卡片轻微抬起：阴影更深、偏移多 1px
        painter.setBrush(QColor(0, 0, 0, round(5 + 12 * hv)))
        painter.drawRoundedRect(card.translated(0, 2 + round(hv)), 11, 11)
        painter.setBrush(mix(C["card"], C["hover_bg"], 0.55 * hv))
        border = mix(C["card_border"], C["accent"], 0.65 * hv)
        if selected or focused:
            border = QColor(C["accent"])
        painter.setPen(QPen(border, METRICS["size.focus"] if focused else 1.2 if selected else 1))
        painter.drawRoundedRect(card, 11, 11)

        left, top = round(card.left() + 15), round(card.top() + 12)
        right = round(card.right() - 15)
        kind = note.type
        if note.color:
            color = QColor(note.color)
            if color.isValid():
                painter.setPen(Qt.NoPen)
                painter.setBrush(color)
                painter.drawRoundedRect(QRectF(card.left() + 1, top + 31, 3, 34), 1.5, 1.5)
        marker = QRect(left, top, METRICS["size.mark"], METRICS["size.mark"])
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(C["checked_bg"]) if selected else mix(C["card_soft"], C["hover_bg"], hv))
        painter.drawRoundedRect(QRectF(marker), 6, 6)
        glyph(kind, "accent_text" if selected else "muted").paint(painter, marker.adjusted(5, 5, -5, -5))

        meta = QApplication.font()
        meta.setPixelSize(12)
        painter.setFont(meta)
        painter.setPen(QColor(C["muted"]))
        painter.drawText(QRect(left + 33, top, right - left - 80, 26), Qt.AlignVCenter | Qt.AlignLeft,
                         TYPE_LABELS.get(kind, "笔记"))
        status_x = right - 16
        for show, name in ((selected and self.show_checks, "select"), (bool(note.pinned_at), "pin"), (bool(note.remind_at), "clock")):
            if show:
                glyph(name, "accent_text" if name != "clock" else "muted").paint(painter, QRect(status_x, top + 5, 16, 16))
                status_x -= 19

        content = self.lib.content(note.id)
        title = note.display_title(content)
        cover = self._cover(note)
        text_width = right - left
        if cover is not None:
            painter.drawPixmap(QRect(right - 59, top + 31, 59, 59), cover)
            text_width -= 70

        heading = reading_font(option.font, 16)
        heading.setWeight(QFont.DemiBold)
        painter.setFont(heading)
        title_font = QFontMetrics(heading)
        title_color = C["accent_text" if selected else "ink"]
        painter.setPen(QColor(title_color))
        shown = title_font.elidedText(title, Qt.ElideRight, text_width)
        _draw_line(painter, QRect(left, top + 33, text_width, 24), shown, self.term, title_font, title_color)

        body = self._summary(note, content, title).strip()
        summary_font = reading_font(option.font, 14)
        painter.setFont(summary_font)
        summary_metrics = QFontMetrics(summary_font)
        painter.setPen(QColor(C["muted"]))
        for line, text in enumerate(_wrap_lines(body or "（空白）", summary_metrics, text_width, 2)):
            _draw_line(painter, QRect(left, top + 60 + 17 * line, text_width, 17),
                       text, self.term, summary_metrics)

        footer = round(card.bottom()) - 31
        painter.setPen(QPen(QColor(C["line_soft"]), 1))
        painter.drawLine(left, footer, right, footer)
        painter.setFont(meta)
        painter.setPen(QColor(C["muted"]))
        # 卡片上显示创建日期（用户要求：日期看「什么时候写的」，不是「什么时候改的」）
        when = human_time(note.created_at or note.updated_at)
        if note.remind_at:
            when = "提醒 " + human_time(note.remind_at)
        metrics = QFontMetrics(meta)
        when_width = metrics.horizontalAdvance(when) + 4
        painter.drawText(QRect(right - when_width, footer + 4, when_width, 22), Qt.AlignRight | Qt.AlignVCenter, when)
        if self.show_topic:
            topic = self.lib.topics.get(note.topic_id)
            if topic:
                width = right - left - when_width - 7
                text = metrics.elidedText(topic.name, Qt.ElideRight, width)
                painter.drawText(QRect(left, footer + 4, width, 22), Qt.AlignLeft | Qt.AlignVCenter, text)
        painter.restore()

    @staticmethod
    def _summary(note, content: str, title: str) -> str:
        if note.type == "link":
            return "  ".join(part for part in (note.url, note.description) if part)
        if note.type == "account":
            return " · ".join(part for part in (note.account, note.remark) if part)
        if note.type == "date" and note.date:
            return _date_text(note.date)
        if note.type == "gallery":
            return f"{len(note.images)} 张图片" + (f" · {note.description}" if note.description else "")
        # 卡片只画两行。前缀里只有标题、空白或 Markdown 标记时再向后取。
        limit = 512
        while True:
            lines = content[:limit].strip().splitlines()
            if lines and lines[0].strip().lstrip("# ").strip() == title:
                lines = lines[1:]
            summary = " ".join(line.strip().lstrip("# ").strip() for line in lines)
            if limit >= len(content) or len(" ".join(summary.split())) >= 256:
                return summary
            limit *= 2


def _spans(line: str, terms: list[str]) -> list[tuple[int, int]]:
    """一行里所有命中词的位置（重叠的部分合并）。"""
    low = line.lower()
    found: list[tuple[int, int]] = []
    for t in terms:
        t = t.lower()
        if not t:
            continue
        at = 0
        while True:
            i = low.find(t, at)
            if i < 0:
                break
            found.append((i, i + len(t)))
            at = i + len(t)
    if not found:
        return []
    found.sort()
    merged = [found[0]]
    for s0, e0 in found[1:]:
        if s0 <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e0))
        else:
            merged.append((s0, e0))
    return merged


def _draw_line(painter, rect, line, term, fm, normal_color=None) -> None:
    """绘制摘要及搜索高亮，支持空格分开的多个词。"""
    terms = [w for w in (term or "").split() if w]
    spans = _spans(line, terms)
    if not spans:
        painter.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, line)
        return
    color = QColor(normal_color or C["muted"])
    x = rect.left()
    pos = 0
    for s0, e0 in spans:
        if x > rect.right():
            break
        if s0 > pos:
            seg = line[pos:s0]
            w = fm.width(seg)
            painter.setPen(color)
            painter.drawText(QRect(x, rect.top(), w + 2, rect.height()), Qt.AlignLeft | Qt.AlignVCenter, seg)
            x += w
        seg = line[s0:e0]
        w = fm.width(seg)
        painter.fillRect(
            QRect(x - 1, rect.top() + 3, w + 2, rect.height() - 6), QColor(C["hl_bg"])
        )
        painter.setPen(QColor(C["accent_text"]))
        painter.drawText(QRect(x, rect.top(), w + 2, rect.height()), Qt.AlignLeft | Qt.AlignVCenter, seg)
        x += w
        pos = e0
    if pos < len(line) and x <= rect.right():
        seg = line[pos:]
        painter.setPen(color)
        painter.drawText(
            QRect(x, rect.top(), rect.width(), rect.height()),
            Qt.AlignLeft | Qt.AlignVCenter,
            fm.elidedText(seg, Qt.ElideRight, max(0, rect.right() - x)),
        )
    painter.setPen(color)


def _date_text(d: dict) -> str:
    from ..store import date_countdown

    t = d.get("type", 0)
    lunar = "农历" if d.get("isLunar") else "公历"
    if t == 0:
        base = f"{d.get('year')}年{d.get('month')}月{d.get('dayOfMonth')}日 · {lunar}"
    elif t == 1:
        base = f"每年 {d.get('month')}月{d.get('dayOfMonth')}日 · {lunar}"
    else:
        return ""
    delta = date_countdown(d)
    return f"{base} · {delta}" if delta else base


class TopicDelegate(QStyledItemDelegate):
    """主题条目：名称 + 计数 + 选中态。"""

    def __init__(self, lib, parent=None):
        super().__init__(parent)
        self.lib = lib
        self.counts: dict[str, int] = {}

    def sizeHint(self, option, index) -> QSize:
        return QSize(120, 36)

    def paint(self, painter: QPainter, option, index, *, reordering=False, floating=False):
        topic = index.data(Qt.UserRole)
        if not topic:
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        if not reordering:
            painter.fillRect(option.rect, QColor(C["paper_alt"]))
        r = option.rect.adjusted(1, 2, -2, -2)
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)
        tracker = getattr(self.parent(), "hover", None)
        hv = 0.0 if reordering else (tracker.progress_for(index.row()) if tracker is not None else float(hovered))
        if floating:
            painter.setPen(QPen(QColor(C["accent"]), 1))
            painter.setBrush(QColor(C["card"]))
            painter.drawRoundedRect(r, 8, 8)
        elif selected:
            painter.setPen(Qt.NoPen)
            painter.setBrush(mix(C["checked_bg"], C["hover_bg"], 0.65 * hv))
            painter.drawRoundedRect(r, 8, 8)
        elif hv > 0.01:
            painter.setPen(Qt.NoPen)
            painter.setBrush(mix(C["paper_alt"], C["hover_bg"], hv))
            painter.drawRoundedRect(r, 8, 8)
        if not reordering and option.state & QStyle.State_HasFocus:
            painter.setPen(QPen(QColor(C["accent_text"]), METRICS["size.focus"]))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(r, METRICS["radius.card"], METRICS["radius.card"])
        cnt = self.counts.get(topic.id, 0)
        archived = getattr(topic, "state", "active") == "archived"
        name_font = QFont(option.font)
        name_font.setPixelSize(13)
        name_font.setWeight(QFont.DemiBold if selected else QFont.Normal)
        painter.setFont(name_font)
        name_color = C["faint"] if archived else C["ink"]
        painter.setPen(QColor(C["accent_text"] if selected else name_color))
        fm = QFontMetrics(name_font)
        sorting = getattr(self.parent(), "reordering", False)
        count_right = r.right() - (20 if sorting else 11)
        meta = QFont(option.font)
        meta.setPixelSize(10)
        count_width = QFontMetrics(meta).horizontalAdvance(str(cnt)) if cnt else 0
        name_width = max(0, count_right - count_width - r.left() - 40)
        name = fm.elidedText(topic.name, Qt.ElideRight, name_width)
        center = r.center().y()
        glyph("folder", "accent_text" if selected else "muted").paint(
            painter, QRect(r.left() + 9, center - 8, 16, 16)
        )
        painter.drawText(
            QRect(r.left() + 34, r.top(), name_width, r.height()),
            Qt.AlignLeft | Qt.AlignVCenter | Qt.TextSingleLine,
            name,
        )

        if cnt:
            painter.setFont(meta)
            painter.setPen(QColor(C["accent_text"] if selected else C["faint"]))
            count_rect = QRect(count_right - count_width, r.top(), count_width, r.height())
            painter.drawText(count_rect, Qt.AlignRight | Qt.AlignVCenter, str(cnt))
        if sorting:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(C["accent_text"] if floating else C["faint"]))
            for x in (r.right() - 12, r.right() - 8):
                for y in (center - 4, center, center + 4):
                    painter.drawEllipse(QRectF(x, y, 1.8, 1.8))
        painter.restore()


class AutoFadeScrollBar(QScrollBar):
    """静止时变淡、滚动或悬停时恢复的滚动条，让列表看起来更干净。"""

    IDLE_OPACITY = 0.45

    def __init__(self, orientation, parent=None):
        super().__init__(orientation, parent)
        from PyQt5.QtCore import QEasingCurve, QPropertyAnimation, QTimer
        from PyQt5.QtWidgets import QGraphicsOpacityEffect

        self._fx = QGraphicsOpacityEffect(self)
        self._fx.setOpacity(1.0)
        self.setGraphicsEffect(self._fx)
        self._anim = QPropertyAnimation(self._fx, b"opacity", self)
        self._anim.setDuration(duration(SLOW))
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(1400)
        self._timer.timeout.connect(lambda: self._fade_to(self.IDLE_OPACITY))
        self.valueChanged.connect(self._kick)
        self.sliderPressed.connect(self._kick)
        self._timer.start()

    def _kick(self, *args):
        self._fade_to(1.0)
        self._timer.start()

    def _fade_to(self, target: float):
        self._anim.stop()
        if not motion_enabled():
            self._fx.setOpacity(1.0)
            return
        self._anim.setStartValue(self._fx.opacity())
        self._anim.setEndValue(target)
        self._anim.start()

    def enterEvent(self, event):
        self._timer.stop()
        self._fade_to(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._timer.start()
        super().leaveEvent(event)


class ContextList(QListWidget):
    """菜单键和 Shift+F10 作用于当前项，鼠标菜单仍按命中位置操作。"""

    _keyboard_menu = False

    def keyPressEvent(self, event):  # noqa: N802
        menu_key = event.key() == Qt.Key_Menu or (
            event.key() == Qt.Key_F10 and event.modifiers() == Qt.ShiftModifier
        )
        if not menu_key:
            super().keyPressEvent(event)
            return
        event.accept()
        item = self.currentItem()
        if item is None:
            if self.count():
                return
            pos = self.viewport().rect().topLeft()
        else:
            self.scrollToItem(item)
            rect = self.visualItemRect(item).intersected(self.viewport().rect())
            if not rect.isValid():
                return
            pos = rect.center()
        self._keyboard_menu = True
        try:
            self.customContextMenuRequested.emit(pos)
        finally:
            self._keyboard_menu = False

    def exec_context_menu(self, menu, global_pos):
        if self._keyboard_menu:
            for action in menu.actions():
                if (action.isVisible() and action.isEnabled() and not action.isSeparator()
                        and not action.property("destructive")):
                    menu.setActiveAction(action)
                    break
        return menu.exec_(global_pos)


class NoteList(ContextList):
    """支持键盘、多选及跨主题拖动的自适应网格。"""

    MIME = "application/x-hanlin-note"
    deleteRequested = pyqtSignal(list)
    openRequested = pyqtSignal(QListWidgetItem)

    def __init__(self, parent=None, **kwargs):
        super().__init__(parent, **kwargs)
        self.open_on_click = True
        self._may_open = False
        self.card_opacity = 1.0
        self._reveal = QVariantAnimation(self)
        self._reveal.setDuration(FAST)
        self._reveal.setStartValue(0.55)
        self._reveal.setEndValue(1.0)
        self._reveal.setEasingCurve(QEasingCurve.OutCubic)
        self._reveal.valueChanged.connect(self._set_card_opacity)
        self.itemClicked.connect(self._activate_clicked)

    def update_grid(self):
        if self.viewMode() != QListView.IconMode:
            return
        # Use the same width with or without the automatic scrollbar. A layout
        # that changes as the bar appears can repeatedly create and remove it.
        width = self.maximumViewportSize().width() - 14
        if self.verticalScrollBarPolicy() == Qt.ScrollBarAsNeeded:
            scrollbar = self.verticalScrollBar()
            width -= scrollbar.style().pixelMetric(QStyle.PM_ScrollBarExtent, None, scrollbar)
        width = max(1, width)
        columns = max(1, width // 264)
        size = QSize(width // columns, 166)
        if size != self.gridSize():
            self.setGridSize(size)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self.update_grid()

    def reveal_cards(self):
        self._reveal.stop()
        if self.isVisible() and motion_enabled():
            self._set_card_opacity(0.55)
            self._reveal.start()
        else:
            self._set_card_opacity(1.0)

    def _set_card_opacity(self, opacity):
        self.card_opacity = float(opacity)
        self.viewport().update()

    def _activate_clicked(self, item):
        if self._may_open and self.open_on_click:
            self.openRequested.emit(item)

    def mouseReleaseEvent(self, event):  # noqa: N802
        modifiers = Qt.ControlModifier | Qt.ShiftModifier | Qt.AltModifier
        self._may_open = event.button() == Qt.LeftButton and not event.modifiers() & modifiers
        try:
            super().mouseReleaseEvent(event)
        finally:
            self._may_open = False

    def keyPressEvent(self, e):  # noqa: N802
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and self.open_on_click and self.currentItem():
            self.openRequested.emit(self.currentItem())
            return
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            ids = [i.data(Qt.UserRole) for i in self.selectedItems() if i.data(Qt.UserRole)]
            if ids:
                self.deleteRequested.emit(ids)
                return
        super().keyPressEvent(e)

    def startDrag(self, actions):  # noqa: N802
        items = self.selectedItems() or ([self.currentItem()] if self.currentItem() else [])
        ids = [i.data(Qt.UserRole) for i in items if i.data(Qt.UserRole)]
        if not ids:
            return
        it = items[0]
        mime = QMimeData()
        mime.setData(self.MIME, json.dumps(ids).encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        rect = self.visualItemRect(it)
        pm = self.viewport().grab(rect.adjusted(6, 4, -6, -6))
        if not pm.isNull():
            drag.setPixmap(pm)
            drag.setHotSpot(QPoint(pm.width() // 2, pm.height() // 2))
        drag.exec_(Qt.MoveAction)


class TopicList(ContextList):
    """接受拖来的笔记，并高亮接收该笔记的主题。"""

    notesDropped = pyqtSignal(list, str)
    topicMoved = pyqtSignal(int, int)
    reorderFinished = pyqtSignal()

    def __init__(self, parent=None, **kwargs):
        super().__init__(parent, **kwargs)
        self.setDragDropMode(QListWidget.DropOnly)
        self.setDefaultDropAction(Qt.MoveAction)
        self._drop_target = -1
        self.reordering = False
        self.setUniformItemSizes(True)
        self._press = None
        self._source_row = self._target_row = -1
        self._pointer = QPoint()
        self._grab_y = 0
        self._shift_start = {}
        self._shift_end = {}
        self._shift = QVariantAnimation(self)
        self._shift.setDuration(REORDER)
        self._shift.setStartValue(0.0)
        self._shift.setEndValue(1.0)
        self._shift.setEasingCurve(QEasingCurve.OutQuad)
        self._shift.valueChanged.connect(lambda _: self.viewport().update())
        self._scroll_drag = QTimer(self, interval=16)
        self._scroll_drag.timeout.connect(self._scroll_drag_edge)

    def set_reordering(self, enabled):
        self.cancel_reorder()
        self.reordering = enabled
        self.setAccessibleDescription(
            "Alt+上、下方向键移动主题，Esc 完成排序" if enabled else "按 Shift+F10 打开主题菜单"
        )
        self.viewport().setCursor(Qt.OpenHandCursor if enabled else Qt.ArrowCursor)
        self.viewport().update()

    def cancel_reorder(self):
        self._press = None
        self._source_row = self._target_row = -1
        self._shift.stop()
        self._shift_start.clear()
        self._shift_end.clear()
        self._scroll_drag.stop()
        if self.reordering:
            self.viewport().setCursor(Qt.OpenHandCursor)
            self.viewport().update()

    def mousePressEvent(self, event):  # noqa: N802
        if self.reordering and event.button() == Qt.LeftButton:
            index = self.indexAt(event.pos())
            if index.isValid() and self.count() > 1:
                self._press = event.pos()
                self._source_row = self._target_row = index.row()
                self._grab_y = event.pos().y() - self.visualRect(index).top()
                self.setFocus(Qt.MouseFocusReason)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._press is not None:
            self._pointer = event.pos()
            if not self._scroll_drag.isActive():
                if (self._pointer - self._press).manhattanLength() < QApplication.startDragDistance():
                    return
                self.viewport().setCursor(Qt.ClosedHandCursor)
                self._scroll_drag.start()
            self._update_reorder_target()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if self.reordering and event.button() == Qt.LeftButton:
            if self._scroll_drag.isActive() and self._near_viewport(event.pos()):
                self._pointer = event.pos()
                self._update_reorder_target()
                source, target = self._source_row, self._target_row
            else:
                source = target = -1
            self.cancel_reorder()
            if source != target:
                self.topicMoved.emit(source, target)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def focusOutEvent(self, event):  # noqa: N802
        self.cancel_reorder()
        super().focusOutEvent(event)

    def keyPressEvent(self, event):  # noqa: N802
        if (self.reordering and event.modifiers() == Qt.AltModifier
                and event.key() in (Qt.Key_Up, Qt.Key_Down)):
            source = self.currentRow()
            target = source + (1 if event.key() == Qt.Key_Down else -1)
            if self._press is None and source >= 0 and 0 <= target < self.count():
                self.topicMoved.emit(source, target)
                if self.currentItem() is not None:
                    self.scrollToItem(self.currentItem())
            event.accept()
            return
        if self.reordering and event.key() == Qt.Key_Escape:
            if self._press is not None:
                self.cancel_reorder()
            else:
                self.reorderFinished.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def _near_viewport(self, point):
        return self.viewport().rect().adjusted(-14, -14, 14, 14).contains(point)

    def _offset(self, row):
        end = self._shift_end.get(row, 0)
        if self._shift.state() != QVariantAnimation.Running:
            return end
        start = self._shift_start.get(row, 0)
        return round(start + (end - start) * self._shift.currentValue())

    def _update_reorder_target(self):
        first = self.visualItemRect(self.item(0))
        height = first.height()
        if height <= 0:
            return
        # Use the unshifted row slots for hit testing.
        center = self._pointer.y() - self._grab_y + height / 2
        target = max(0, min(self.count() - 1, int((center - first.top()) // height)))
        if target != self._target_row:
            source = self._source_row
            self._target_row = target
            step = -height if target > source else height
            offsets = {row: step for row in range(min(source, target), max(source, target) + 1) if row != source}
            self._shift_start = {row: value for row in self._shift_start.keys() | self._shift_end.keys()
                                 if (value := self._offset(row))}
            self._shift_end = offsets
            self._shift.stop()
            if motion_enabled():
                self._shift.start()
            else:
                self._shift_start.clear()
        self.viewport().update()

    def _scroll_drag_edge(self):
        point = self._pointer
        if not self._near_viewport(point):
            return
        height = self.viewport().height()
        edge = min(36, height // 3)
        distance = min(point.y(), height - point.y())
        if edge > 0 and distance < edge:
            step = min(11, 2 + (edge - distance) * 9 // edge)
            bar = self.verticalScrollBar()
            current = bar.value()
            bar.setValue(current + (-step if point.y() < edge else step))
            if bar.value() != current:
                self._update_reorder_target()

    def _paint_reorder(self):
        painter = QPainter(self.viewport())
        painter.fillRect(self.viewport().rect(), QColor(C["paper_alt"]))
        first = self.visualItemRect(self.item(0))
        height = first.height()
        if height <= 0:
            return
        start = max(0, -first.top() // height - 1)
        end = min(self.count(), (self.viewport().height() - first.top()) // height + 2)
        delegate = self.itemDelegate()
        option = self.viewOptions()
        state = option.state & ~QStyle.State_Selected

        def paint_row(row, rect, floating=False):
            option.rect = rect
            option.state = state | QStyle.State_Selected if self.item(row).isSelected() else state
            delegate.paint(painter, option, self.model().index(row, 0), reordering=True, floating=floating)

        for row in range(start, end):
            if row != self._source_row:
                rect = self.visualItemRect(self.item(row))
                rect.translate(0, self._offset(row))
                paint_row(row, rect)
        rect = QRect(first)
        rect.moveTop(max(0, min(self.viewport().height() - height, self._pointer.y() - self._grab_y)))
        paint_row(self._source_row, rect, floating=True)

    def _is_note(self, e) -> bool:
        return e.mimeData().hasFormat(NoteList.MIME)

    def dragEnterEvent(self, e):  # noqa: N802
        if self._is_note(e):
            e.acceptProposedAction()
            return
        e.ignore()

    def dragMoveEvent(self, e):  # noqa: N802
        if self._is_note(e):
            row = self.indexAt(e.pos()).row()
            self._set_drop_mark(row)
            e.acceptProposedAction()
            return
        e.ignore()

    def dragLeaveEvent(self, e):  # noqa: N802
        self._set_drop_mark(-1)
        super().dragLeaveEvent(e)

    def _set_drop_mark(self, target: int):
        if target != self._drop_target:
            self._drop_target = target
            self.viewport().update()

    def paintEvent(self, event):  # noqa: N802
        if self._scroll_drag.isActive():
            self._paint_reorder()
            return
        super().paintEvent(event)
        item = self.item(self._drop_target) if self._drop_target >= 0 else None
        if item is None:
            return
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor(C["accent_text"]), 2, Qt.SolidLine, Qt.RoundCap))
        painter.drawRoundedRect(QRectF(self.visualItemRect(item)).adjusted(3, 2, -4, -2), 7, 7)

    def dropEvent(self, e):  # noqa: N802
        self._set_drop_mark(-1)
        if not self._is_note(e):
            e.ignore()
            return
        raw = bytes(e.mimeData().data(NoteList.MIME)).decode("utf-8", "ignore")
        it = self.itemAt(e.pos())
        e.acceptProposedAction()
        if not raw or it is None:
            return
        try:
            ids = json.loads(raw)
        except ValueError:
            ids = [raw]
        if isinstance(ids, str):
            ids = [ids]
        ids = [str(i) for i in ids if i]
        topic = it.data(Qt.UserRole)
        tid = getattr(topic, "id", None)
        if ids and tid:
            self.notesDropped.emit(ids, tid)

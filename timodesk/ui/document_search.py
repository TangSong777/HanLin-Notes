"""Literal, non-overlapping matches shared by the counter and both directions."""
from array import array
from bisect import bisect_left, bisect_right
import re

from PyQt5.QtGui import QTextCursor


class DocumentSearch:
    """Cache the visible document only. Qt offsets count UTF-16 code units."""

    def __init__(self):
        self.clear()

    def clear(self):
        self.field = None
        self.revision = None
        self.text = ""
        self._surrogates = ()
        self._offsets = {}
        self._size = 0
        self._unchanged = None
        self._selection = None

    def clear_selection(self):
        """Drop a previous result only if the user has not moved the selection."""
        if self._selection is None:
            return
        field, revision, start, end = self._selection
        self._selection = None
        cursor = field.textCursor()
        if (revision == field.document().revision() and cursor.selectionStart() == start
                and cursor.selectionEnd() == end):
            cursor.clearSelection()
            field.setTextCursor(cursor)

    def edited(self, field, position, removed, added):
        """Track the untouched ends of the indexed text in Qt coordinates."""
        if self.field is not field or not (removed or added):
            return
        document = field.document()
        end = document.characterCount() - 1
        if position + added > end or (position == 0 and added == end):
            # Whole-document replacements can include Qt's final separator.
            self.clear()
            return
        prefix = position
        suffix = end - position - added
        if self._unchanged is not None:
            before, after = self._unchanged
            prefix, suffix = min(prefix, before), min(suffix, after)
        self._unchanged = prefix, suffix
        self.revision = document.revision()
        self._selection = None

    def _edited_count(self, needle):
        # Expand to whole paragraphs so an edit cannot change the phase of
        # non-overlapping matches (e.g. "aa" in "aaaaa") outside the window.
        document = self.field.document()
        prefix, suffix = self._unchanged
        end = document.characterCount() - 1
        start, stop = prefix, end - suffix
        if len(needle) > 1:
            start = document.findBlock(start).position()
            last = document.findBlock(stop)
            stop = last.position() + last.length() - 1

        positions = self._offsets[needle]
        convert = self._qt_offset if self._surrogates else None
        old_stop = len(self.text) + len(self._surrogates) - (end - stop)
        left = bisect_left(positions, start, key=convert)
        right = bisect_left(positions, old_stop, key=convert)
        cursor = QTextCursor(document)
        cursor.setPosition(start)
        cursor.setPosition(stop, QTextCursor.KeepAnchor)
        changed = cursor.selection().toPlainText()
        matches = re.finditer(re.escape(needle), changed, re.IGNORECASE)
        return left + sum(1 for _ in matches) + len(positions) - right

    def _positions(self, field, needle):
        revision = field.document().revision()
        if self.field is not field or self.revision != revision or self._unchanged is not None:
            self.clear()
            self.field = field
            self.revision = revision
            self.text = field.toPlainText()
            self._surrogates = array("I", map(re.Match.start, re.finditer(r"[\U00010000-\U0010ffff]", self.text)))

        if needle in self._offsets:
            return self._offsets[needle]

        # Match the original string so case conversions cannot shift offsets.
        hits = re.finditer(re.escape(needle), self.text, re.IGNORECASE)
        positions = array("I", map(re.Match.start, hits))

        # Keep recent queries cheap to revisit, but retain only one dense index.
        while self._offsets and (len(self._offsets) >= 16 or self._size + len(positions) > 65536):
            self._size -= len(self._offsets.pop(next(iter(self._offsets))))
        self._size += len(positions)
        self._offsets[needle] = positions
        return positions

    def _qt_offset(self, offset):
        # Convert just the offsets visited by the binary search. Emoji-heavy
        # documents can contain hundreds of thousands of matches.
        return offset + bisect_left(self._surrogates, offset)

    def find(self, field, needle, *, forward=True, restart=False, navigate=True):
        if not needle:
            return 0
        if (not navigate and self._unchanged is not None and self.field is field
                and self.revision == field.document().revision() and needle in self._offsets
                and "\n" not in needle):
            return self._edited_count(needle)
        positions = self._positions(field, needle)
        if positions and navigate:
            convert = self._qt_offset if self._surrogates else None
            cursor = field.textCursor()
            width = len(needle.encode("utf-16-le")) // 2
            if restart:
                index = 0 if forward else -1
            elif forward:
                index = bisect_left(positions, cursor.selectionEnd(), key=convert) % len(positions)
            else:
                index = bisect_right(positions, cursor.selectionStart() - width, key=convert) - 1
            start = self._qt_offset(positions[index])
            cursor.setPosition(start)
            cursor.setPosition(start + width, QTextCursor.KeepAnchor)
            field.setTextCursor(cursor)
            field.ensureCursorVisible()
            self._selection = field, self.revision, start, start + width
        return len(positions)

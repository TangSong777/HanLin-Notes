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

    def _positions(self, field, needle):
        revision = field.document().revision()
        if self.field is not field or self.revision != revision:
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

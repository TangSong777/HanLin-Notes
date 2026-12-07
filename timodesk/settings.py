"""本地设置（窗口位置、排序方式、回收站天数等），保存在数据目录的 settings.json。"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path


class Settings:
    """数据目录里的 settings.json：纯本地的小配置。

账号密码的解析密码只在这里存一个校验值（sha256(派生密钥)），不存口令本身。
"""

    def __init__(self, root: Path | str):
        self.root = Path(root)
        self.path = self.root / "settings.json"
        self.data: dict = {}
        self.load()

    def load(self) -> "Settings":
        if self.path.exists():
            try:
                values = json.loads(self.path.read_text(encoding="utf-8"))
                self.data = values if isinstance(values, dict) else {}
            except Exception:
                self.data = {}
        return self

    def save(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        text = json.dumps(self.data, ensure_ascii=False, indent=2)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.root, prefix=".settings-", suffix=".tmp", delete=False
            ) as handle:
                temporary = Path(handle.name)
                handle.write(text)
            os.replace(temporary, self.path)
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    # ---------------- 通用 ----------------
    def get(self, key: str, default=None):
        return self.data.get(key, default)

    def set(self, key: str, value) -> None:
        self.update({key: value})

    def update(self, values: dict) -> None:
        self._commit(self.data | values)

    def _commit(self, change: dict) -> None:
        if change == self.data:
            return
        original, self.data = self.data, change
        try:
            self.save()
        except (OSError, TypeError, ValueError):
            self.data = original
            raise

    def drop(self, key: str) -> None:
        if key in self.data:
            change = self.data.copy()
            del change[key]
            self._commit(change)

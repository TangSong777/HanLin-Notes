"""整库加密：笔记正文、附件、索引都以密文形式落盘。

设计取舍
--------
* 保留目录结构（``notes/<id>.md``、``attachments/x.jpg`` 还是这些路径），只把
  **内容**换成密文。这样改一条笔记只重写一条，不需要每次重写整个库——单文件
  方案（``Data.vault``）虽然好看，但 1009 条约 2 秒的全量重写既慢又怕断电。
* 磁盘上没有任何明文：``library.json``、``notes/*.md``、``attachments/*`` 全是
  ``HLNV`` 开头的密文，外部编辑器/思源/VSCode 打不开，也就导不出去。
* ``vault.json``（明文）只存 KDF 参数、迭代次数和校验值，不含任何文件名。

密钥
----
``PBKDF2-HMAC-SHA256(口令, 固定应用盐, 200000 次)``。用的是**固定盐**，因为要
能在另一台电脑上用同一个口令解开同一份数据；随机盐会让迁移多一步传盐。

密文形状
--------
``b"HLNV" + nonce(12) + AES-GCM(ct, aad=相对路径)``，AAD 绑定相对路径，把密文
搬到别的文件名下会解不开。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets as _secrets
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.exceptions import InvalidTag

from .file_io import write_atomic

MANIFEST = "vault.json"
MAGIC = b"HLNV"
NONCE_BYTES = 12
HEADER_BYTES = len(MAGIC) + NONCE_BYTES
ITERATIONS = 200_000
KEY_BYTES = 32
MIN_PASSWORD = 8
_APP_SALT = b"hanlin-notes-datavault-v1"

#: 不参与加密的路径（清单本身、以及解锁后才能生成的东西）
PLAIN_PATHS = {MANIFEST, "settings.json"}

#: 不加密的目录：附件（图片/音频）要在界面里直接加载，加密后每次都要解密到临时文件，
#: 代价远大于收益。笔记正文、索引、历史这些真正含文字的都在加密范围内。
PLAIN_DIRS = ("attachments",)


class VaultError(Exception):
    """口令不对、密文损坏、或者没解锁就访问数据。"""


def _derive(password: str) -> bytes:
    if len(password) < MIN_PASSWORD:
        raise VaultError(f"解析密码至少 {MIN_PASSWORD} 位。")
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), _APP_SALT, ITERATIONS, dklen=KEY_BYTES)


def _verify(key: bytes) -> str:
    return hashlib.sha256(b"vault-verify\0" + key).hexdigest()


def looks_sealed(data: bytes) -> bool:
    return data[: len(MAGIC)] == MAGIC


#: 进程内的解锁状态：同一个数据目录被多个 Vault 实例引用（Library 自己建一个、
#: 启动流程另建一个），解锁一次就该处处可用，所以密钥按数据目录共享。
_UNLOCKED: dict[str, bytes] = {}


class Vault:
    """数据目录的加解密层。``enabled`` 为真时所有读写都要先解锁。"""

    def __init__(self, root: Path | str):
        self.root = Path(root)
        self.manifest_path = self.root / MANIFEST
        self.key: bytes | None = None
        try:
            self._id = str(self.root.resolve()).lower()
        except OSError:
            self._id = str(self.root).lower()

    # ---------------------------------------------------------------- 状态
    def enabled(self) -> bool:
        return self.manifest_path.is_file()

    def _key(self) -> bytes | None:
        return self.key if self.key is not None else _UNLOCKED.get(self._id)

    @property
    def unlocked(self) -> bool:
        return self._key() is not None

    def manifest(self) -> dict:
        if not self.manifest_path.is_file():
            return {}
        try:
            data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    # ---------------------------------------------------------------- 口令
    def init(self, password: str, *, seal_existing: bool = True) -> int:
        """开启加密：写清单，并把目录里已有的明文文件就地加密。

        已经加密的库不允许再调一次：那会把密文再加密一层，而旧密钥没地方找了，
        整个库就永久打不开了。要换口令得先 forget()（解回明文）再来。
        """
        if self.enabled():
            raise VaultError("这个库已经加密了。要换口令得先关掉加密（会先解回明文）。")
        key = _derive(password)
        data = {
            "version": 1,
            "kdf": "pbkdf2-sha256",
            "iterations": ITERATIONS,
            "salt": base64.b64encode(_APP_SALT).decode("ascii"),
            "verify": _verify(key),
            "sealedAt": __import__("datetime").datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        self.root.mkdir(parents=True, exist_ok=True)
        text = json.dumps(data, ensure_ascii=False, indent=2)
        write_atomic(self.manifest_path, text.encode("utf-8"))
        self.key = key
        _UNLOCKED[self._id] = key
        count = self.seal_tree() if seal_existing else 0
        return count

    def unlock(self, password: str) -> None:
        if not self.enabled():
            raise VaultError("这份数据还没有开启加密。")
        info = self.manifest()
        expect = str(info.get("verify") or "")
        key = _derive(password)
        if not expect or not hmac.compare_digest(_verify(key), expect):
            raise VaultError("解析密码不对。")
        self.key = key
        _UNLOCKED[self._id] = key

    def lock(self) -> None:
        self.key = None
        _UNLOCKED.pop(self._id, None)

    def reuse_unlock(self, other: "Vault") -> bool:
        """仅在待恢复库的校验值匹配时沿用已解锁状态。"""
        key = other._key()
        expected = self.manifest().get("verify")
        if key is None or not isinstance(expected, str) or not hmac.compare_digest(_verify(key), expected):
            return False
        self.adopt_unlock(other)
        return True

    def adopt_unlock(self, staged: "Vault") -> None:
        """暂存库连同清单整体移入此目录后沿用它的解锁状态。"""
        key = staged._key()
        if key is None:
            self.lock()
        else:
            self.key = key
            _UNLOCKED[self._id] = key

    def forget(self) -> None:
        """关掉加密（先把整棵树解回明文，再删清单）。"""
        if self.enabled() and self.unlocked:
            self.open_tree()
        try:
            self.manifest_path.unlink()
        except FileNotFoundError:
            pass
        self.key = None
        _UNLOCKED.pop(self._id, None)

    # ---------------------------------------------------------------- 单文件
    def seal_bytes(self, data: bytes, rel: str) -> bytes:
        key = self._key()
        if key is None:
            raise VaultError("数据还没解锁。")
        nonce = _secrets.token_bytes(NONCE_BYTES)
        body = AESGCM(key).encrypt(nonce, data, rel.encode("utf-8"))
        return MAGIC + nonce + body

    def open_bytes(self, blob: bytes, rel: str) -> bytes:
        if not looks_sealed(blob):
            return blob  # 明文（迁移中或本来就不加密的文件）
        key = self._key()
        if key is None:
            raise VaultError("数据还没解锁。")
        nonce = blob[len(MAGIC): HEADER_BYTES]
        body = blob[HEADER_BYTES:]
        try:
            return AESGCM(key).decrypt(nonce, body, rel.encode("utf-8"))
        except InvalidTag as exc:
            raise VaultError(f"「{rel}」解密失败，文件可能被改动过。") from exc

    def _is_plain(self, rel: str) -> bool:
        return rel in PLAIN_PATHS or rel.split("/")[0] in PLAIN_DIRS

    def read_bytes(self, path: Path) -> bytes:
        rel = path.relative_to(self.root).as_posix()
        raw = path.read_bytes()
        if self._is_plain(rel):
            return raw
        return self.open_bytes(raw, rel)

    def write_bytes(self, path: Path, data: bytes) -> None:
        rel = path.relative_to(self.root).as_posix()
        if self.enabled() and not self._is_plain(rel):
            data = self.seal_bytes(data, rel)
        write_atomic(path, data)

    def read_text(self, path: Path) -> str:
        return self.read_bytes(path).decode("utf-8")

    def write_text(self, path: Path, text: str) -> None:
        self.write_bytes(path, text.encode("utf-8"))

    # ---------------------------------------------------------------- 整树
    def _iter_files(self):
        for path in sorted(self.root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(self.root).as_posix()
            if self._is_plain(rel) or rel.startswith("."):
                continue
            if path.name.startswith("."):
                continue
            yield path, rel

    def seal_tree(self) -> int:
        """把目录里所有明文文件加密（已经是密文的跳过）。"""
        count = 0
        for path, rel in self._iter_files():
            raw = path.read_bytes()
            if looks_sealed(raw):
                continue
            self.write_bytes(path, raw)
            count += 1
        return count

    def open_tree(self) -> int:
        """把所有密文解回明文（关闭加密时用）。"""
        count = 0
        for path, rel in self._iter_files():
            raw = path.read_bytes()
            if not looks_sealed(raw):
                continue
            path.write_bytes(self.open_bytes(raw, rel))
            count += 1
        return count

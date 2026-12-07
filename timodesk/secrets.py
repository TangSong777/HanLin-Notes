"""账号密码的本机加密保存。

账号笔记里的密码不写进 `library.json` 的明文，改用「解析密码」派生的密钥
加密后存 `HLP1:<base64>`；账号名、备注仍明文，可以随便看。

- 派生：PBKDF2-HMAC-SHA256，固定应用盐，20 万次。**盐必须固定**，否则换台
  电脑用同一个解析密码会解不开从云端拉下来的密文。
- 加密：AES-256-GCM，AAD 绑笔记 id，密文搬去别的笔记就解不开。
- nonce 由（密钥, 笔记 id, 明文 sha256）派生，同一份密码反复保存得到同一份
  密文：同步清单稳定，去重和增量都不会失效。
- 密钥只在内存里，程序退出即消失；`settings.json` 只存校验值
  `sha256(key)`，不存密钥也不存密码本身。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

__all__ = [
    "MIN_LENGTH",
    "PREFIX",
    "SecretVault",
    "SecretError",
    "looks_sealed",
]

#: 解析密码最短长度。太短的话离线爆破成本太低。
MIN_LENGTH = 8

#: 密文前缀，用来把它和明文区分开（迁移与扫描都要按它判断）。
PREFIX = "HLP1:"

#: 固定应用盐。改这个值等于让所有旧密文作废，别动。
_APP_SALT = b"hanlin-notes-vault-v1"

_ITERATIONS = 200_000
_NONCE_BYTES = 12


class SecretError(Exception):
    """密码无法解密、口令不对、格式不认识。"""


def looks_sealed(value: object) -> bool:
    """是不是本项目产出的密文。"""
    return isinstance(value, str) and value.startswith(PREFIX)


def _derive(password: str) -> bytes:
    if len(password) < MIN_LENGTH:
        raise SecretError(f"解析密码至少 {MIN_LENGTH} 位。")
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), _APP_SALT, _ITERATIONS, dklen=32
    )


def _verify_hash(key: bytes) -> str:
    return hashlib.sha256(b"verify\0" + key).hexdigest()


class SecretVault:
    """解析密码 + 加解密。密钥只在解锁后留在内存里。"""

    def __init__(self, settings) -> None:
        self._settings = settings
        self._key: bytes | None = None

    # ---- 口令状态 -----------------------------------------------------

    @property
    def enabled(self) -> bool:
        """是否已经设过解析密码。"""
        return bool(self._settings.get("vault_verify", ""))

    @property
    def unlocked(self) -> bool:
        return self._key is not None

    def set_password(self, password: str, *, replace: bool = False) -> None:
        """首次设置。库已经设过时必须显式 replace=True，否则会静默让旧密文失效。"""
        if self.enabled and not replace:
            raise SecretError("这个库已经设过解析密码，换密码要走「修改解析密码」。")
        key = _derive(password)
        self._key = key
        self._settings.set("vault_verify", _verify_hash(key))
        self._settings.set("vault_min_length", MIN_LENGTH)

    def change_password(self, old: str, new: str) -> None:
        if not self.verify(old):
            raise SecretError("原解析密码不对。")
        self.set_password(new, replace=True)

    def verify(self, password: str) -> bool:
        if not self.enabled:
            return False
        try:
            key = _derive(password)
        except SecretError:
            return False
        expected = str(self._settings.get("vault_verify", ""))
        return hmac.compare_digest(_verify_hash(key), expected)

    def unlock(self, password: str) -> bool:
        if not self.verify(password):
            return False
        self._key = _derive(password)
        return True

    def lock(self) -> None:
        self._key = None

    def forget(self) -> None:
        """彻底关掉密码保护（旧密文会变成解不开的字符串，调用方自己承担）。"""
        self._key = None
        self._settings.drop("vault_verify")

    # ---- 加解密 -------------------------------------------------------

    def _require_key(self) -> bytes:
        if self._key is None:
            raise SecretError("解析密码还没解锁。")
        return self._key

    def seal(self, text: str, note_id: str) -> str:
        """加密，返回 `HLP1:<base64>`；空字符串原样返回空字符串。"""
        if not text:
            return ""
        key = self._require_key()
        data = text.encode("utf-8")
        nonce = hmac.new(
            key, note_id.encode("utf-8") + b"\0" + hashlib.sha256(data).digest(), hashlib.sha256
        ).digest()[:_NONCE_BYTES]
        blob = AESGCM(key).encrypt(nonce, data, note_id.encode("utf-8"))
        # nonce 必须随密文一起存：它由明文派生，解密方拿不到明文就没法重算
        return PREFIX + base64.b64encode(nonce + blob).decode("ascii")

    def unseal(self, sealed: str, note_id: str) -> str:
        """解密；格式不对、密码不对、换了笔记都抛 :class:`SecretError`。"""
        if not sealed:
            return ""
        if not looks_sealed(sealed):
            raise SecretError("这不是加密后的密码。")
        try:
            blob = base64.b64decode(sealed[len(PREFIX):].encode("ascii"), validate=True)
        except (ValueError, binascii.Error) as exc:
            raise SecretError("密文格式坏了。") from exc
        if len(blob) <= _NONCE_BYTES:
            raise SecretError("密文长度不对。")
        key = self._require_key()
        nonce, body = blob[:_NONCE_BYTES], blob[_NONCE_BYTES:]
        try:
            return AESGCM(key).decrypt(nonce, body, note_id.encode("utf-8")).decode("utf-8")
        except InvalidTag as exc:
            raise SecretError("解析密码和这份密文对不上。") from exc
        except UnicodeDecodeError as exc:
            raise SecretError("解出来的内容不是文本。") from exc


#: 判断一段文本是否「看起来像密码字段」时用得到（迁移与安全扫描共用）。
PLAINTEXT_HINT_RE = re.compile(r"^[^\s]{1,128}$")


# ---------------------------------------------------------------------------
# 进程内单例
# ---------------------------------------------------------------------------

_vault: "SecretVault | None" = None


def use_vault(vault: "SecretVault | None") -> None:
    """由 app.run() 在启动时注入，界面各处用 current_vault() 取。"""
    global _vault
    _vault = vault


def current_vault() -> "SecretVault | None":
    return _vault

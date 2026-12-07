"""同步内容的端到端加密（可选）。

口令经 PBKDF2-HMAC-SHA256（20 万次，固定应用盐）派生 32 字节密钥，
再用 AES-256-GCM 逐个文件加密。每个文件把**相对路径**作为附加认证数据
（AAD），因此把 A 文件的密文挪到 B 文件的位置会解密失败，服务端无法用
换位的方式篡改内容。

密文格式：``b"HLN1" + nonce(12) + ciphertext || tag(16)``

服务端只按 sha256 保存字节、不解析内容，所以加密对服务端完全透明。
"""

from __future__ import annotations

import hashlib
import hmac
from pathlib import Path
from typing import Any, Iterable

MAGIC = b"HLN1"
NONCE_BYTES = 12
TAG_BYTES = 16
KEY_BYTES = 32
ITERATIONS = 200_000
# 固定盐：诺不跨设备共享盐，任何设备输同一口令即可解同一份数据。
# 攻击者要针对本应用专门建表，成本远高于通用彩虹表。
APP_SALT = b"hanlin-notes-sync-kdf-v1"
MIN_PASSWORD = 8


class CryptoError(Exception):
    """加密层错误（口令不对、密文损坏、格式不符）。"""


def derive_key(password: str, iterations: int = ITERATIONS) -> bytes:
    if not password or len(password) < MIN_PASSWORD:
        raise CryptoError(f"同步密码至少 {MIN_PASSWORD} 位")
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), APP_SALT, iterations, dklen=KEY_BYTES)


def _aead(key: bytes):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as exc:  # pragma: no cover - 仅打包缺库时触发
        raise CryptoError("缺少加密库 cryptography，无法启用端到端加密") from exc
    if len(key) != KEY_BYTES:
        raise CryptoError("密钥长度不正确")
    return AESGCM(key)


class BlobCipher:
    """按相对路径加密单个文件，并缓存「明文 sha → 密文 sha」，避免重复加密。"""

    def __init__(self, key: bytes, cache: dict[str, list[Any]] | None = None):
        self._aead = _aead(key)
        self._key = bytes(key)
        self._cache: dict[str, list[Any]] = cache if cache is not None else {}

    # -- 单文件 ---------------------------------------------------------

    def encrypt(self, rel: str, data: bytes) -> bytes:
        nonce = self._nonce(rel, data)
        return MAGIC + nonce + self._aead.encrypt(nonce, data, rel.encode("utf-8"))

    def _nonce(self, rel: str, data: bytes) -> bytes:
        """确定性 nonce：同一路径 + 同一明文得到同一份密文。

        同步必须能分辨「这个文件改没改」，靠的就是密文 sha256。若每次加密都
        换随机 nonce，同一份内容每轮都会算出新 sha，客户端会以为全库都变了、
        每轮重传，增量与去重全废。这里把 nonce 由 (密钥, 路径, 明文哈希) 派生：
        路径或内容一变 nonce 就变，因此在同一密钥下不会重复使用同一个 nonce；
        代价只是「相同内容仍相同」，而这本来就是我们想要的去重语义。
        """
        plain = hashlib.sha256(data).hexdigest()
        mac = hmac.new(
            self._key, f"{rel}\x00{plain}".encode("utf-8"), hashlib.sha256
        ).digest()
        return mac[:NONCE_BYTES]

    def decrypt(self, rel: str, blob: bytes) -> bytes:
        head = len(MAGIC) + NONCE_BYTES
        if not blob.startswith(MAGIC) or len(blob) < head + TAG_BYTES:
            raise CryptoError(f"{rel} 不是加密后的同步文件")
        nonce = blob[len(MAGIC) : head]
        try:
            return self._aead.decrypt(nonce, blob[head:], rel.encode("utf-8"))
        except Exception as exc:  # InvalidTag / 其它底层错误
            raise CryptoError(
                f"{rel} 解密失败：同步密码不对，或数据在服务端被改动过"
            ) from exc

    # -- 清单 -----------------------------------------------------------

    def manifest_entry(self, rel: str, path: Path) -> tuple[str, int]:
        """返回该文件作为「同步 blob」时的 (sha256, size)。

        先算明文的 sha256，命中缓存就直接给密文摘要；否则读一遍加密。
        """
        data = path.read_bytes()
        plain = hashlib.sha256(data).hexdigest()
        hit = self._cache.get(rel)
        if hit and hit[0] == plain and isinstance(hit[1], str) and isinstance(hit[2], int):
            return hit[1], hit[2]
        blob = self.encrypt(rel, data)
        enc = hashlib.sha256(blob).hexdigest()
        self._cache[rel] = [plain, enc, len(blob)]
        return enc, len(blob)

    def encrypted(self, rel: str, path: Path) -> tuple[bytes, str, int]:
        """返回 (密文字节, 密文 sha256, 密文长度)，供快照上传使用。"""
        data = path.read_bytes()
        plain = hashlib.sha256(data).hexdigest()
        blob = self.encrypt(rel, data)
        enc = hashlib.sha256(blob).hexdigest()
        self._cache[rel] = [plain, enc, len(blob)]
        return blob, enc, len(blob)

    # -- 整树 -----------------------------------------------------------

    def decrypt_tree(self, root: Path, rels: Iterable[str]) -> int:
        """把已下载的密文目录解密成明文（原地覆盖），返回解密文件数。"""
        count = 0
        for rel in rels:
            target = Path(root) / rel
            if not target.is_file():
                continue
            blob = target.read_bytes()
            target.write_bytes(self.decrypt(rel, blob))
            count += 1
        return count


def looks_encrypted(blob: bytes) -> bool:
    return blob.startswith(MAGIC) and len(blob) >= len(MAGIC) + NONCE_BYTES + TAG_BYTES

"""端到端加密：口令派生、AES-GCM 往返、AAD 绑定、快照加密。"""
import hashlib
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, ".")
from timodesk.crypto import (  # noqa: E402
    MAGIC,
    BlobCipher,
    CryptoError,
    derive_key,
    looks_encrypted,
)
from timodesk.store import Library  # noqa: E402
from timodesk.sync import Snapshot, SnapshotEntry, SyncClient, build_snapshot, collect_local_manifest  # noqa: E402

ok = total = 0


def check(name, cond):
    global ok, total
    total += 1
    ok += 1 if cond else 0
    print(("  PASS " if cond else "  FAIL ") + name)


def raises(fn):
    try:
        fn()
    except CryptoError:
        return True
    except Exception:
        return False
    return False


for d in ("worklib_enc", "worklib_enc2"):
    shutil.rmtree(d, ignore_errors=True)

# 1. 口令派生
k1 = derive_key("correct horse battery")
k2 = derive_key("correct horse battery")
k3 = derive_key("correct horse batterz")
check("同一口令同密钥", k1 == k2 and len(k1) == 32)
check("不同口令不同密钥", k1 != k3)
check("口令太短被拒", raises(lambda: derive_key("short")))
check("空口令被拒", raises(lambda: derive_key("")))

# 2. 单文件往返
cipher = BlobCipher(k1)
plain = "笔记正文，含中文与 emoji 🎉".encode("utf-8")
blob = cipher.encrypt("notes/a.md", plain)
check("密文带魔数", blob.startswith(MAGIC) and looks_encrypted(blob))
check("密文比明文长", len(blob) == len(plain) + 4 + 12 + 16)
check("解密还原", cipher.decrypt("notes/a.md", blob) == plain)

# 3. 错密码 / 错路径 / 篡改
bad = BlobCipher(derive_key("another password"))
check("错密码解不开", raises(lambda: bad.decrypt("notes/a.md", blob)))
check("换路径解不开", raises(lambda: cipher.decrypt("notes/b.md", blob)))
tampered = blob[:-1] + bytes([blob[-1] ^ 0xFF])
check("篡改被拒", raises(lambda: cipher.decrypt("notes/a.md", tampered)))
check("非本格式被拒", raises(lambda: cipher.decrypt("notes/a.md", b"plain text here")))

# 4. 清单缓存
lib = Library("worklib_enc").load()
t = lib.add_topic("加密")
n1 = lib.add_note(t.id, "note", content="第一条")
lib.add_note(t.id, "note", content="第二条")
lib.save()

c2 = BlobCipher(k1)
m1 = c2.manifest_entry("library.json", Path("worklib_enc/library.json"))
m2 = c2.manifest_entry("library.json", Path("worklib_enc/library.json"))
check("清单摘要稳定", m1 == m2 and len(m1[0]) == 64)
check("密文摘要不同于明文 sha", m1[0] != hashlib.sha256(Path("worklib_enc/library.json").read_bytes()).hexdigest())
check("密文大小 = 明文+32", m1[1] == Path("worklib_enc/library.json").stat().st_size + 32)

full = collect_local_manifest("worklib_enc", cipher=c2)
check("整库清单覆盖正文", f"notes/{n1.id}.md" in full)
check("整库清单口径一致", full["library.json"] == m1)

# 5. 快照加密
snap = build_snapshot("worklib_enc")
plain_sha = {e.path: e.sha256 for e in snap.entries}
lib_stage = (snap.root / "library.json").read_bytes()
helpers = SimpleNamespace(cipher=c2)
SyncClient._encrypt_snapshot(helpers, snap)
enc_sha = {e.path: e.sha256 for e in snap.entries}
check("快照文件被换成密文", looks_encrypted((snap.root / "library.json").read_bytes()))
check("摘要全部变化", all(enc_sha[p] != plain_sha[p] for p in plain_sha))
check("加密后与清单一致", collect_local_manifest("worklib_enc", cipher=c2) == {e.path: (e.sha256, e.size) for e in snap.entries})
check("加密后可解回原文", c2.decrypt("library.json", (snap.root / "library.json").read_bytes()) == lib_stage)

# 6. 整树解密
stage = Path("worklib_enc2")
stage.mkdir(parents=True, exist_ok=True)
rel = "notes/x.md"
(stage / "notes").mkdir(parents=True, exist_ok=True)
(stage / rel).write_bytes(c2.encrypt(rel, b"hello"))
c2.decrypt_tree(stage, [rel])
check("整树解密还原", (stage / rel).read_bytes() == b"hello")

# 7. 没有 cipher 时行为不变
check("无 cipher 仍可构造快照", len(build_snapshot("worklib_enc").entries) >= 3)
check("无 cipher 清单是明文 sha", collect_local_manifest("worklib_enc")["library.json"][0]
      == hashlib.sha256(Path("worklib_enc/library.json").read_bytes()).hexdigest())
check("Snapshot 结构未变", isinstance(snap, Snapshot) and isinstance(snap.entries[0], SnapshotEntry))

# 8. 确定性密文：跨进程清单一致，增量与去重才能成立
rel_a, rel_b, rel_c = "notes/a.md", "notes/b.md", "notes/c.md"
data_same = "同样的内容\n".encode("utf-8")
blob_first = c2.encrypt(rel_a, b"\xe5\xaf\x86\xe5\xaf\x86\xe5\x86\x85\xe5\xae\xb9 secret\n")
blob_again = BlobCipher(k1).encrypt(rel_a, b"\xe5\xaf\x86\xe5\xaf\x86\xe5\x86\x85\xe5\xae\xb9 secret\n")
check("同路径同内容 → 密文逐字节相同", blob_first == blob_again)
check("同内容不同路径 → 密文不同", BlobCipher(k1).encrypt(rel_b, data_same)
      != BlobCipher(k1).encrypt(rel_c, data_same))
check("内容变一字节 → 密文不同", BlobCipher(k1).encrypt(rel_a, b"a") != BlobCipher(k1).encrypt(rel_a, b"b"))
check("换口令 → 密文不同", BlobCipher(derive_key("another-pass")).encrypt(rel_a, data_same)
      != BlobCipher(k1).encrypt(rel_a, data_same))
check("确定性密文仍可解回", BlobCipher(k1).decrypt(rel_a, blob_first)
      == b"\xe5\xaf\x86\xe5\xaf\x86\xe5\x86\x85\xe5\xae\xb9 secret\n")
check("密文 nonce 不是明文前缀", not blob_first[len(MAGIC):].startswith(b"\xe5\xaf\x86"))

print(f"\n{ok}/{total} PASS")
sys.exit(0 if ok == total else 1)

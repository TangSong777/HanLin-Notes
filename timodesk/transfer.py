"""Shared handling of attachment identity in local imports and exports."""
from __future__ import annotations

import hashlib
import html
import re
import shutil
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import quote, unquote

LOCAL_ATTACHMENT_LINK = re.compile(
    r"""\]\([ \t]*(?:<(?:\.\.?/)*attachments/(?P<angle>[^<>\r\n]+)>"""
    r"""|(?:\.\.?/)*attachments/(?P<bare>(?:[^()<>\r\n]|\((?:[^()\r\n]|\([^()\r\n]*\))*\))+?))"""
    r"""(?P<title>[ \t]+(?:"[^"\r\n]*"|'[^'\r\n]*'))?[ \t]*\)"""
)
LOCAL_IMAGE_LINK = re.compile(r"!\[[^\]\r\n]*" + LOCAL_ATTACHMENT_LINK.pattern)


# 旧正文还会用 HTML、引用定义、前后留白和裸路径来指向附件。
_EXTRA_REFERENCES = re.compile(
    r"""(?:src|href)\s*=\s*(?P<q>['"])(?:\.\.?/)*attachments/(?P<html>[^<>\r\n]+?)(?P=q)"""
    r"""|<(?:\.\.?/)*attachments/(?P<angle>[^<>\r\n]+)>"""
    r"""|attachments[/\\](?P<path>[^)\]\s"'<>]+)""",
    re.I,
)


def attachment_names(text: str, available: dict[str, str]) -> set[str]:
    """识别本地引用。优先匹配原文件名，其次按 URL 解码一次。"""
    if "attachments" not in text.lower():
        return set()
    found = set()

    def add(raw):
        name = raw.strip()
        if name.casefold() not in available:
            name = unquote(html.unescape(name))
        if name and "/" not in name and "\\" not in name and name not in {".", ".."}:
            found.add(available.get(name.casefold(), name))

    def markdown_link(match):
        add(match["angle"] or match["bare"])
        return ""

    # 去掉已识别的目标，避免再把带空格的文件名截成半个缺失文件。
    remaining = LOCAL_ATTACHMENT_LINK.sub(markdown_link, text)
    for match in _EXTRA_REFERENCES.finditer(remaining):
        add(match["html"] or match["angle"] or match["path"])
    return found


def file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return stream_digest(stream)


def stream_digest(stream, *, copy_to=None) -> str:
    digest = hashlib.sha256()
    # 大部分文件是小笔记。避免每次读取都为 1 MiB 的缓冲区分配内存。
    for block in iter(lambda: stream.read(64 * 1024), b""):
        digest.update(block)
        if copy_to is not None:
            copy_to.write(block)
    return digest.hexdigest()


@dataclass
class AttachmentIndex:
    by_digest: dict[str, str] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)
    names: set[str] = field(default_factory=set)


def digest_index(folder: Path) -> AttachmentIndex:
    index = AttachmentIndex()
    if folder.is_dir():
        for path in sorted(folder.iterdir()):
            index.names.add(path.name.casefold())
            if path.is_file() and not path.is_symlink():
                index.aliases[path.name] = index.by_digest.setdefault(file_digest(path), path.name)
    return index


def copy_attachment(source: Path, target: Path, index: AttachmentIndex) -> tuple[str, bool]:
    digest = file_digest(source)
    existing = index.by_digest.get(digest)
    if existing is not None:
        return existing, False
    name, number = source.name, 2
    while name.casefold() in index.names or (target / name).exists():
        name = f"{source.stem}-{number}{source.suffix}"
        number += 1
    dest = target / name
    output = dest.open("xb")
    try:
        with output:
            with source.open("rb") as stream:
                shutil.copyfileobj(stream, output)
        if file_digest(dest) != digest:
            raise OSError(f"附件复制校验失败：{source.name}")
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    index.by_digest[digest] = name
    index.names.add(name.casefold())
    return name, True


def link_name(match: re.Match, known_names=()) -> str:
    name = match["angle"] or match["bare"]
    return name if "%" not in name or name in known_names else unquote(name)


def mapped_name(name: str, aliases: dict[str, str], *, folded: bool = False) -> str:
    """Prefer a literal filename before trying its URL-decoded spelling."""
    key = name.casefold() if folded else name
    if key in aliases:
        return aliases[key]
    decoded = unquote(name)
    target = aliases.get(decoded.casefold() if folded else decoded)
    return quote(target, safe="/") if target is not None else name


def rewrite_links(text: str, aliases: dict[str, str], prefix: str | None = "",
                  *, folded: bool = False) -> str:
    """Keep Markdown titles, angle brackets and, for sync, the original relative prefix."""
    def remap(match: re.Match) -> str:
        field = "angle" if match["angle"] else "bare"
        left, right = match.span(field)
        name = mapped_name(match[field], aliases, folded=folded)
        before = text[match.start():left]
        if prefix is not None:
            before = "](" + ("<" if match["angle"] else "") + prefix + "attachments/"
        if field == "bare" and name != match[field] and any(c.isspace() for c in name):
            name = quote(name, safe="/")
        return before + name + text[right:match.end()]

    return LOCAL_ATTACHMENT_LINK.sub(remap, text)


def rewrite_note(note, aliases: dict[str, str]):
    images = ["attachments/" + aliases.get(rel[12:], rel[12:]) if rel.startswith("attachments/") else rel
              for rel in note.images]
    return replace(
        note,
        images=list(dict.fromkeys(images)),
        description=rewrite_links(note.description or "", aliases),
    )

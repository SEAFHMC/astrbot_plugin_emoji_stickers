"""Pure, AstrBot-independent logic for emoji-driven sticker selection."""

from __future__ import annotations

import json
import random
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

MAPPING_FILENAME = "emoji_stickers.json"
STICKERS_DIRNAME = "stickers"
DEFAULT_MAX_FILE_BYTES = 5 * 1024 * 1024
ALLOWED_IMAGE_SUFFIXES = frozenset(
    {".webp", ".png", ".jpg", ".jpeg", ".gif", ".bmp"}
)

MARKER_RE = re.compile(
    r"\[\[\s*emoji_sticker\s*[:：]\s*([^\[\]\r\n]+?)\s*\]\]"
)
SKIN_TONE_RE = re.compile("[\U0001f3fb-\U0001f3ff]")

PROMPT_HEADER = "[AstrBot 表情图片协议]"


class CatalogError(Exception):
    """Raised when the sticker mapping cannot be loaded at all."""


def normalize_emoji(value: str) -> str:
    """Normalize an emoji label for stable lookup.

    Emoji sequences are kept intact (including ZWJ sequences). Only Unicode
    normalization and variation selectors are removed.
    """

    normalized = unicodedata.normalize("NFC", value.strip())
    return normalized.replace("\ufe0e", "").replace("\ufe0f", "")


def strip_markers(text: str) -> tuple[str, list[str]]:
    """Remove all sticker markers from text and return their emoji arguments.

    If no marker is found, the text is returned untouched. If a marker is
    removed, trailing whitespace left behind by the marker is trimmed.
    """

    if "emoji_sticker" not in text:
        return text, []

    found = False
    raw_emojis: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        nonlocal found
        found = True
        raw_emojis.append(match.group(1).strip())
        return ""

    cleaned = MARKER_RE.sub(_replace, text)
    if found:
        cleaned = cleaned.rstrip()
    return cleaned, raw_emojis


def _valid_label(label: str) -> bool:
    return bool(label) and not any(ch.isspace() or ch in "[]" for ch in label)


def _resolve_sticker_path(images_dir: Path, value: str) -> Path | None:
    relative = value.strip()
    if not relative:
        return None
    try:
        resolved = (images_dir / relative).resolve()
        if not resolved.is_relative_to(images_dir):
            return None
    except (OSError, ValueError):
        return None
    return resolved


@dataclass(frozen=True)
class StickerCatalog:
    """Resolved emoji -> image mapping."""

    emoji_to_files: dict[str, tuple[Path, ...]] = field(default_factory=dict)
    display_emojis: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def usable(self) -> bool:
        return bool(self.emoji_to_files and self.display_emojis)

    def lookup(self, emoji: str) -> tuple[Path, ...]:
        """Look up candidates for an emoji, including a skin-tone fallback."""

        key = normalize_emoji(emoji)
        if not key:
            return ()
        files = self.emoji_to_files.get(key)
        if files:
            return files

        base = SKIN_TONE_RE.sub("", key)
        if base != key:
            return self.emoji_to_files.get(base, ())
        return ()

    def select_from_markers(self, markers: Sequence[str]) -> str | None:
        """Return the last marker whose emoji exists in the catalog."""

        selected: str | None = None
        for marker in markers:
            if self.lookup(marker):
                selected = marker
        return selected

    def choose(
        self,
        emoji: str,
        rng: random.Random | None = None,
    ) -> Path | None:
        """Pick one currently existing file for the emoji."""

        files = self.lookup(emoji)
        available = [path for path in files if path.is_file()]
        if not available:
            return None
        picker = rng.choice if rng is not None else random.choice
        return picker(available)

    def build_prompt_suffix(self) -> str | None:
        """Build the constant protocol text injected into the system prompt."""

        if not self.usable:
            return None
        example = self.display_emojis[0]
        emoji_list = " ".join(self.display_emojis)
        return (
            f"{PROMPT_HEADER}\n"
            "在回复最后必须追加且仅追加一个标记，"
            f"格式如：[[emoji_sticker:{example}]]。\n"
            "标记中的 emoji 必须从下列列表中选出，选最接近回复语气/情绪的一个，"
            "列表足以覆盖各种语气，每轮都要选一个："
            f"{emoji_list}\n"
            "标记只用于内部选择，不要在正文中解释或提到它。"
        )


def load_catalog(
    data_dir: str | Path,
    *,
    mapping_filename: str = MAPPING_FILENAME,
    images_dirname: str = STICKERS_DIRNAME,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> StickerCatalog:
    """Load and validate the sticker mapping from the plugin data directory."""

    data_dir = Path(data_dir)
    mapping_path = data_dir / mapping_filename
    if not mapping_path.is_file():
        raise CatalogError(f"未找到映射文件：{mapping_path}")

    try:
        payload = json.loads(mapping_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CatalogError(f"无法读取映射文件 {mapping_path}：{exc}") from exc

    if not isinstance(payload, dict):
        raise CatalogError("映射文件顶层必须是 JSON 对象。")

    version = payload.get("version", 1)
    if version != 1:
        raise CatalogError(f"不支持的映射版本：{version!r}（当前只支持 1）。")

    entries = payload.get("stickers")
    if not isinstance(entries, list):
        raise CatalogError("映射文件中的 stickers 必须是数组。")

    images_dir = (data_dir / images_dirname).resolve()
    warnings: list[str] = []
    emoji_to_files: dict[str, list[Path]] = {}
    display_emojis: list[str] = []
    display_seen: set[str] = set()

    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            warnings.append(f"第 {index} 条贴纸不是对象，已跳过。")
            continue

        file_value = entry.get("file")
        if not isinstance(file_value, str) or not file_value.strip():
            warnings.append(f"第 {index} 条贴纸缺少有效的 file 字段，已跳过。")
            continue

        resolved = _resolve_sticker_path(images_dir, file_value)
        if resolved is None:
            warnings.append(
                f"第 {index} 条贴纸的路径无效（必须在 {images_dirname}/ 下）：{file_value!r}"
            )
            continue
        if not resolved.is_file():
            warnings.append(f"第 {index} 条贴纸的图片不存在：{file_value!r}")
            continue
        if resolved.suffix.lower() not in ALLOWED_IMAGE_SUFFIXES:
            warnings.append(
                f"第 {index} 条贴纸的图片扩展名不受支持：{file_value!r}"
            )
            continue

        try:
            size = resolved.stat().st_size
        except OSError:
            warnings.append(f"第 {index} 条贴纸的图片不可读取：{file_value!r}")
            continue
        if size <= 0 or size > max_file_bytes:
            warnings.append(
                f"第 {index} 条贴纸图片大小无效（必须为 1–{max_file_bytes} 字节）：{file_value!r}"
            )
            continue

        emojis_value = entry.get("emojis")
        if not isinstance(emojis_value, list) or not emojis_value:
            warnings.append(f"第 {index} 条贴纸缺少非空 emojis 列表，已跳过。")
            continue

        labels: list[str] = []
        for raw_emoji in emojis_value:
            if not isinstance(raw_emoji, str):
                warnings.append(f"第 {index} 条贴纸包含非字符串 emoji，已跳过该项。")
                continue
            key = normalize_emoji(raw_emoji)
            if not _valid_label(key):
                warnings.append(
                    f"第 {index} 条贴纸包含无效 emoji 标签 {raw_emoji!r}，已跳过该项。"
                )
                continue
            labels.append(key)

        if not labels:
            warnings.append(f"第 {index} 条贴纸没有有效 emoji，已跳过。")
            continue

        for key in labels:
            bucket = emoji_to_files.setdefault(key, [])
            if resolved not in bucket:
                bucket.append(resolved)
            if key not in display_seen:
                display_seen.add(key)
                display_emojis.append(key)

    frozen = {key: tuple(files) for key, files in emoji_to_files.items()}
    if not frozen:
        warnings.append(
            "映射文件中没有可用的贴纸条目（需要有效的图片文件和非空 emojis）。"
        )

    return StickerCatalog(
        emoji_to_files=frozen,
        display_emojis=tuple(display_emojis),
        warnings=tuple(warnings),
    )

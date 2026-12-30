from __future__ import annotations

import json
import random
import shutil
import sys
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import (  # noqa: E402
    CatalogError,
    PROMPT_HEADER,
    StickerCatalog,
    load_catalog,
    normalize_emoji,
    strip_markers,
)

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
TEST_TMP_ROOT = PLUGIN_ROOT / ".test-tmp"


class CoreTestBase(unittest.TestCase):
    def setUp(self) -> None:
        # Use Path.mkdir() defaults rather than tempfile: some Windows sandbox
        # configurations cannot access directories created with mode 0o700.
        TEST_TMP_ROOT.mkdir(parents=True, exist_ok=True)
        self.root = TEST_TMP_ROOT / f"case-{uuid.uuid4().hex}"
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.stickers = self.root / "stickers"
        self.stickers.mkdir()
        self.mapping_path = self.root / "emoji_stickers.json"

    def write_mapping(self, payload: object) -> None:
        self.mapping_path.write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )

    def make_file(self, name: str, data: bytes = b"x") -> Path:
        path = self.stickers / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def mapping(self, *entries: object, version: int = 1) -> None:
        self.write_mapping({"version": version, "stickers": list(entries)})


class LoadCatalogTests(CoreTestBase):
    def test_loads_emojis_and_multiple_files(self) -> None:
        first = self.make_file("a.webp")
        second = self.make_file("b.png")
        self.mapping(
            {"file": "a.webp", "emojis": ["😊", "🙂"]},
            {"file": "b.png", "emojis": ["😊", "🙂"]},
        )

        catalog = load_catalog(self.root)

        self.assertTrue(catalog.usable)
        self.assertEqual(catalog.display_emojis, ("😊", "🙂"))
        self.assertEqual(catalog.lookup("😊"), (first, second))
        self.assertEqual(catalog.lookup("🙂"), (first, second))
        self.assertEqual(catalog.warnings, ())
        self.assertIn("😊", catalog.build_prompt_suffix() or "")

    def test_variation_selectors_are_deduplicated(self) -> None:
        self.make_file("a.webp")
        self.mapping(
            {"file": "a.webp", "emojis": ["😊\ufe0f", "😊"]},
            {"file": "a.webp", "emojis": ["😊"]},
        )

        catalog = load_catalog(self.root)

        self.assertEqual(catalog.display_emojis, ("😊",))
        self.assertEqual(catalog.lookup("😊\ufe0f"), catalog.lookup("😊"))

    def test_prompt_suffix_is_none_without_usable_stickers(self) -> None:
        self.mapping({"file": "missing.webp", "emojis": ["😊"]})

        catalog = load_catalog(self.root)

        self.assertFalse(catalog.usable)
        self.assertIsNone(catalog.build_prompt_suffix())
        self.assertTrue(catalog.warnings)

    def test_empty_sticker_array_is_not_an_error(self) -> None:
        self.mapping()

        catalog = load_catalog(self.root)

        self.assertFalse(catalog.usable)
        self.assertTrue(any("可用的贴纸" in warning for warning in catalog.warnings))

    def test_missing_file_is_skipped_but_other_entries_still_load(self) -> None:
        valid = self.make_file("valid.webp")
        self.mapping(
            {"file": "missing.webp", "emojis": ["😭"]},
            {"file": "valid.webp", "emojis": ["😊"]},
        )

        catalog = load_catalog(self.root)

        self.assertEqual(catalog.lookup("😭"), ())
        self.assertEqual(catalog.lookup("😊"), (valid,))
        self.assertTrue(any("missing.webp" in warning for warning in catalog.warnings))

    def test_path_traversal_and_absolute_paths_are_rejected(self) -> None:
        outside = self.root / "outside.webp"
        outside.write_bytes(b"x")
        self.make_file("ok.webp")
        self.mapping(
            {"file": "../outside.webp", "emojis": ["😠"]},
            {"file": str(outside), "emojis": ["😡"]},
            {"file": "ok.webp", "emojis": ["😊"]},
        )

        catalog = load_catalog(self.root)

        self.assertEqual(catalog.lookup("😠"), ())
        self.assertEqual(catalog.lookup("😡"), ())
        self.assertEqual(catalog.display_emojis, ("😊",))
        self.assertTrue(any("路径无效" in warning for warning in catalog.warnings))

    def test_unsupported_extension_and_empty_file_are_rejected(self) -> None:
        self.make_file("bad.svg")
        self.make_file("empty.webp", b"")
        self.make_file("ok.webp")
        self.mapping(
            {"file": "bad.svg", "emojis": ["😠"]},
            {"file": "empty.webp", "emojis": ["😡"]},
            {"file": "ok.webp", "emojis": ["😊"]},
        )

        catalog = load_catalog(self.root)

        self.assertEqual(catalog.display_emojis, ("😊",))
        self.assertTrue(any("扩展名" in warning for warning in catalog.warnings))
        self.assertTrue(any("大小无效" in warning for warning in catalog.warnings))

    def test_size_limit_is_configurable(self) -> None:
        self.make_file("ok.webp", b"1234")
        self.make_file("too_large.webp", b"12345")
        self.mapping(
            {"file": "ok.webp", "emojis": ["😊"]},
            {"file": "too_large.webp", "emojis": ["😭"]},
        )

        catalog = load_catalog(self.root, max_file_bytes=4)

        self.assertEqual(catalog.lookup("😊")[0].name, "ok.webp")
        self.assertEqual(catalog.lookup("😭"), ())

    def test_invalid_entry_shapes_are_skipped(self) -> None:
        self.make_file("ok.webp")
        self.mapping(
            "not an object",
            {"file": "ok.webp"},
            {"file": "ok.webp", "emojis": "😊"},
            {"file": "ok.webp", "emojis": [123, "😊"]},
            {"file": "ok.webp", "emojis": ["😊", " "]},
        )

        catalog = load_catalog(self.root)

        self.assertEqual(catalog.display_emojis, ("😊",))
        self.assertTrue(catalog.warnings)

    def test_file_fields_accept_subdirectories_but_not_other_roots(self) -> None:
        nested = self.make_file("nested/ok.webp")
        self.mapping({"file": "nested/ok.webp", "emojis": ["😊"]})

        catalog = load_catalog(self.root)

        self.assertEqual(catalog.lookup("😊"), (nested,))

    def test_mapping_file_errors_raise_catalog_error(self) -> None:
        with self.assertRaises(CatalogError):
            load_catalog(self.root)

        self.mapping_path.write_text("{invalid json", encoding="utf-8")
        with self.assertRaises(CatalogError):
            load_catalog(self.root)

        self.mapping_path.write_text("[]", encoding="utf-8")
        with self.assertRaises(CatalogError):
            load_catalog(self.root)

        self.mapping_path.write_text('{"version": 2, "stickers": []}', encoding="utf-8")
        with self.assertRaises(CatalogError):
            load_catalog(self.root)

        self.mapping_path.write_text('{"version": 1, "stickers": {}}', encoding="utf-8")
        with self.assertRaises(CatalogError):
            load_catalog(self.root)

    def test_mapping_with_utf8_bom_loads(self) -> None:
        self.make_file("ok.webp")
        self.mapping({"file": "ok.webp", "emojis": ["😊"]})
        text = self.mapping_path.read_text(encoding="utf-8")
        self.mapping_path.write_text(text, encoding="utf-8-sig")

        catalog = load_catalog(self.root)

        self.assertEqual(catalog.display_emojis, ("😊",))

    def test_missing_images_directory_makes_all_entries_unusable(self) -> None:
        self.stickers.rmdir()
        self.mapping({"file": "ok.webp", "emojis": ["😊"]})

        catalog = load_catalog(self.root)

        self.assertFalse(catalog.usable)
        self.assertTrue(catalog.warnings)


class LookupAndSelectionTests(CoreTestBase):
    def test_lookup_removes_variation_selectors(self) -> None:
        target = self.make_file("ok.webp")
        self.mapping({"file": "ok.webp", "emojis": ["😊"]})
        catalog = load_catalog(self.root)

        self.assertEqual(catalog.lookup("😊\ufe0e"), (target,))
        self.assertEqual(catalog.lookup("😊\ufe0f"), (target,))
        self.assertEqual(normalize_emoji("😊\ufe0f"), "😊")

    def test_skin_tone_query_falls_back_to_base_emoji(self) -> None:
        target = self.make_file("ok.webp")
        self.mapping({"file": "ok.webp", "emojis": ["👍"]})
        catalog = load_catalog(self.root)

        self.assertEqual(catalog.lookup("👍🏽"), (target,))

    def test_zwj_sequences_are_not_split(self) -> None:
        target = self.make_file("family.webp")
        self.mapping({"file": "family.webp", "emojis": ["👨‍👩‍👧"]})
        catalog = load_catalog(self.root)

        self.assertEqual(catalog.lookup("👨‍👩‍👧"), (target,))
        self.assertEqual(catalog.lookup("👨"), ())

    def test_select_from_markers_uses_last_known_emoji(self) -> None:
        self.make_file("a.webp")
        self.make_file("b.webp")
        self.mapping(
            {"file": "a.webp", "emojis": ["😊"]},
            {"file": "b.webp", "emojis": ["😭"]},
        )
        catalog = load_catalog(self.root)

        self.assertEqual(
            catalog.select_from_markers(["😊", "不存在的emoji", "😭", "🙂"]),
            "😭",
        )
        self.assertIsNone(catalog.select_from_markers(["🙂", "不存在的emoji"]))

    def test_choose_skips_files_deleted_after_load(self) -> None:
        first = self.make_file("a.webp")
        second = self.make_file("b.webp")
        self.mapping(
            {"file": "a.webp", "emojis": ["😊"]},
            {"file": "b.webp", "emojis": ["😊"]},
        )
        catalog = load_catalog(self.root)

        first.unlink()
        self.assertEqual(catalog.choose("😊"), second)
        second.unlink()
        self.assertIsNone(catalog.choose("😊"))

    def test_choose_is_random_among_existing_candidates(self) -> None:
        first = self.make_file("a.webp")
        second = self.make_file("b.webp")
        self.mapping(
            {"file": "a.webp", "emojis": ["😊"]},
            {"file": "b.webp", "emojis": ["😊"]},
        )
        catalog = load_catalog(self.root)
        picks = {
            catalog.choose("😊", rng=random.Random(seed))
            for seed in range(20)
        }

        self.assertEqual(picks, {first, second})


class MarkerAndPromptTests(unittest.TestCase):
    def test_no_marker_leaves_text_untouched(self) -> None:
        text = "hello  \n"
        cleaned, markers = strip_markers(text)

        self.assertEqual(cleaned, text)
        self.assertEqual(markers, [])

    def test_marker_at_end_is_removed_and_trailing_whitespace_trimmed(self) -> None:
        cleaned, markers = strip_markers("你好。\n[[emoji_sticker:😊]]\n")

        self.assertEqual(cleaned, "你好。")
        self.assertEqual(markers, ["😊"])

    def test_multiple_markers_and_fullwidth_colon(self) -> None:
        text = "开头[[ emoji_sticker ： 😭 ]]中间[[emoji_sticker:😊]]结尾"
        cleaned, markers = strip_markers(text)

        self.assertEqual(cleaned, "开头中间结尾")
        self.assertEqual(markers, ["😭", "😊"])

    def test_marker_in_middle_does_not_remove_internal_newlines(self) -> None:
        cleaned, markers = strip_markers("前文\n[[emoji_sticker:😭]]\n后文")

        self.assertEqual(cleaned, "前文\n\n后文")
        self.assertEqual(markers, ["😭"])

    def test_marker_with_unknown_emoji_is_still_removed(self) -> None:
        cleaned, markers = strip_markers("文字[[emoji_sticker:🙂]]")

        self.assertEqual(cleaned, "文字")
        self.assertEqual(markers, ["🙂"])

    def test_word_without_marker_is_unchanged(self) -> None:
        text = "说明 emoji_sticker 这个词"
        cleaned, markers = strip_markers(text)

        self.assertEqual(cleaned, text)
        self.assertEqual(markers, [])

    def test_prompt_suffix_contains_protocol_and_emoji_list(self) -> None:
        catalog = StickerCatalog(
            emoji_to_files={"😊": (), "😭": ()},
            display_emojis=("😊", "😭"),
        )
        suffix = catalog.build_prompt_suffix()

        self.assertIsNotNone(suffix)
        assert suffix is not None
        self.assertTrue(suffix.startswith(PROMPT_HEADER))
        self.assertIn("[[emoji_sticker:😊]]", suffix)
        self.assertIn("😊 😭", suffix)
        self.assertIn("每轮都要选一个", suffix)
        self.assertNotIn("可以不添加标记", suffix)

    def test_prompt_suffix_is_none_for_unusable_catalog(self) -> None:
        catalog = StickerCatalog()

        self.assertFalse(catalog.usable)
        self.assertIsNone(catalog.build_prompt_suffix())


def tearDownModule() -> None:
    shutil.rmtree(TEST_TMP_ROOT, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

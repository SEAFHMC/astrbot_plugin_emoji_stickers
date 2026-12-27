"""Hook-level smoke tests for main.py using a minimal AstrBot stub."""

from __future__ import annotations

import json
import logging
import shutil
import sys
import types
import unittest
import uuid
from enum import Enum, auto
from pathlib import Path
from unittest.mock import patch

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
TEST_TMP_ROOT = PLUGIN_ROOT / ".test-tmp"


class _StubFilter:
    def __getattr__(self, name: str):
        if name.startswith("on_"):
            return lambda *args, **kwargs: (lambda function: function)
        raise AttributeError(name)


class _StubStar:
    def __init__(self, context=None):
        self.context = context


class _StubContext:
    def __init__(self, streaming: bool = False):
        self.streaming = streaming

    def get_config(self, umo=None):
        return {
            "provider_settings": {
                "streaming_response": self.streaming,
            }
        }


class _StubResultContentType(Enum):
    LLM_RESULT = auto()
    AGENT_RUNNER_ERROR = auto()
    GENERAL_RESULT = auto()
    STREAMING_RESULT = auto()
    STREAMING_FINISH = auto()


class _StubAstrMessageEvent:
    pass


class _StubPlain:
    def __init__(self, text: str):
        self.text = text


class _StubImage:
    def __init__(self, path: str):
        self.path = path

    @classmethod
    def fromFileSystem(cls, path: str):
        return cls(path)


class _StubLLMResponse:
    def __init__(self, text: str, is_chunk: bool = False):
        self.completion_text = text
        self.is_chunk = is_chunk


def _install_astrbot_stubs() -> None:
    stub_logger = logging.getLogger("astrbot-stub")
    stub_logger.addHandler(logging.NullHandler())
    stub_logger.propagate = False

    astrbot = types.ModuleType("astrbot")
    astrbot.__path__ = []
    api = types.ModuleType("astrbot.api")
    api.__path__ = []
    api.logger = stub_logger

    components = types.ModuleType("astrbot.api.message_components")
    components.Plain = _StubPlain
    components.Image = _StubImage

    event = types.ModuleType("astrbot.api.event")
    event.filter = _StubFilter()
    event.AstrMessageEvent = _StubAstrMessageEvent
    event.ResultContentType = _StubResultContentType

    provider = types.ModuleType("astrbot.api.provider")
    provider.LLMResponse = _StubLLMResponse

    star = types.ModuleType("astrbot.api.star")
    star.Context = object
    star.Star = _StubStar

    util = types.ModuleType("astrbot.api.util")
    util.get_astrbot_data_path = lambda: ""

    sys.modules.update(
        {
            "astrbot": astrbot,
            "astrbot.api": api,
            "astrbot.api.message_components": components,
            "astrbot.api.event": event,
            "astrbot.api.provider": provider,
            "astrbot.api.star": star,
            "astrbot.api.util": util,
        }
    )
    astrbot.api = api
    api.message_components = components
    api.event = event
    api.provider = provider
    api.star = star
    api.util = util


_install_astrbot_stubs()
sys.path.insert(0, str(PLUGIN_ROOT.parent))

import importlib  # noqa: E402

main = importlib.import_module("astrbot_plugin_emoji_stickers.main")
stub_event = sys.modules["astrbot.api.event"]
stub_components = sys.modules["astrbot.api.message_components"]
stub_util = sys.modules["astrbot.api.util"]
ResultContentType = stub_event.ResultContentType
EXTRA_SELECTED = main.EXTRA_SELECTED
PROMPT_HEADER = main.PROMPT_HEADER


class _StubProviderRequest:
    def __init__(self, system_prompt: str = ""):
        self.system_prompt = system_prompt


class _StubResult:
    def __init__(self, chain, content_type=ResultContentType.LLM_RESULT):
        self.chain = chain
        self.result_content_type = content_type


class _StubEvent:
    def __init__(self):
        self.unified_msg_origin = "stub:session"
        self.extras: dict[str, object] = {}
        self.result = None

    def set_extra(self, key: str, value):
        self.extras[key] = value

    def get_extra(self, key: str | None = None, default=None):
        if key is None:
            return self.extras
        return self.extras.get(key, default)

    def get_result(self):
        return self.result


class MainHookTestBase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        TEST_TMP_ROOT.mkdir(parents=True, exist_ok=True)
        self.root = TEST_TMP_ROOT / f"case-{uuid.uuid4().hex}"
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

        self.data_dir = (
            self.root / "plugin_data" / "astrbot_plugin_emoji_stickers"
        )
        self.stickers = self.data_dir / "stickers"
        self.stickers.mkdir(parents=True)
        self.image = self.stickers / "a.webp"
        self.image.write_bytes(b"x")
        (self.data_dir / "emoji_stickers.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "stickers": [
                        {"file": "a.webp", "emojis": ["😊"]},
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        stub_util.get_astrbot_data_path = lambda: str(self.root)
        self.context = _StubContext()
        self.plugin = main.EmojiStickerPlugin(self.context, {})
        self.event = _StubEvent()

    async def _request(self, system_prompt: str = "base prompt"):
        request = _StubProviderRequest(system_prompt)
        await self.plugin.on_llm_request(self.event, request)
        return request

    async def _respond(self, text: str):
        response = _StubLLMResponse(text)
        await self.plugin.on_llm_response(self.event, response)
        return response

    async def _decorate(self, chain, content_type=None):
        result = _StubResult(
            chain,
            content_type or ResultContentType.LLM_RESULT,
        )
        self.event.result = result
        await self.plugin.on_decorating_result(self.event)
        return result


class MainHookTests(MainHookTestBase):
    async def test_request_response_and_decoration_flow(self) -> None:
        request = await self._request()

        self.assertIn(PROMPT_HEADER, request.system_prompt)
        self.assertIn("[[emoji_sticker:😊]]", request.system_prompt)
        self.assertIn("base prompt", request.system_prompt)

        response = await self._respond("你好[[emoji_sticker:😊]]")

        self.assertEqual(response.completion_text, "你好")
        self.assertEqual(self.event.get_extra(EXTRA_SELECTED), "😊")

        result = await self._decorate([stub_components.Plain("你好")])

        self.assertEqual(len(result.chain), 2)
        self.assertIsInstance(result.chain[0], stub_components.Plain)
        self.assertEqual(result.chain[0].text, "你好")
        self.assertIsInstance(result.chain[1], stub_components.Image)
        self.assertEqual(Path(result.chain[1].path), self.image)
        self.assertIsNone(self.event.get_extra(EXTRA_SELECTED))

    async def test_system_prompt_is_not_injected_twice(self) -> None:
        first = await self._request()
        second_request = _StubProviderRequest(first.system_prompt)
        await self.plugin.on_llm_request(self.event, second_request)

        self.assertEqual(first.system_prompt, second_request.system_prompt)
        self.assertEqual(second_request.system_prompt.count(PROMPT_HEADER), 1)

    async def test_streaming_disables_prompt_injection(self) -> None:
        self.context.streaming = True
        request = await self._request("base prompt")

        self.assertNotIn(PROMPT_HEADER, request.system_prompt)
        self.assertEqual(request.system_prompt, "base prompt")

    async def test_unknown_emoji_is_removed_without_image(self) -> None:
        await self._request()
        response = await self._respond("你好[[emoji_sticker:🙂]]")
        result = await self._decorate([stub_components.Plain("你好")])

        self.assertEqual(response.completion_text, "你好")
        self.assertIsNone(self.event.get_extra(EXTRA_SELECTED))
        self.assertEqual(len(result.chain), 1)
        self.assertIsInstance(result.chain[0], stub_components.Plain)

    async def test_leftover_marker_in_result_chain_is_removed(self) -> None:
        result = await self._decorate(
            [stub_components.Plain("你好[[emoji_sticker:😊]]")]
        )

        self.assertEqual(result.chain[0].text, "你好")
        self.assertIsInstance(result.chain[1], stub_components.Image)

    async def test_zero_send_probability_skips_prompt_and_image(self) -> None:
        self.plugin = main.EmojiStickerPlugin(
            self.context, {"send_probability": 0}
        )
        request = await self._request()
        response = await self._respond("你好[[emoji_sticker:😊]]")
        result = await self._decorate([stub_components.Plain("你好")])

        self.assertEqual(request.system_prompt, "base prompt")
        self.assertEqual(response.completion_text, "你好")
        self.assertEqual(len(result.chain), 1)
        self.assertIsInstance(result.chain[0], stub_components.Plain)

    async def test_send_probability_roll_can_skip(self) -> None:
        self.plugin = main.EmojiStickerPlugin(
            self.context, {"send_probability": 0.5}
        )
        with patch.object(main.random, "random", return_value=0.75):
            request = await self._request()
        await self._respond("你好[[emoji_sticker:😊]]")
        result = await self._decorate([stub_components.Plain("你好")])

        self.assertEqual(request.system_prompt, "base prompt")
        self.assertEqual(len(result.chain), 1)
        self.assertIsInstance(result.chain[0], stub_components.Plain)

    async def test_send_probability_roll_can_send(self) -> None:
        self.plugin = main.EmojiStickerPlugin(
            self.context, {"send_probability": 0.5}
        )
        with patch.object(main.random, "random", return_value=0.25):
            request = await self._request()
        self.assertIn(PROMPT_HEADER, request.system_prompt)
        await self._respond("你好[[emoji_sticker:😊]]")
        result = await self._decorate([stub_components.Plain("你好")])

        self.assertEqual(len(result.chain), 2)
        self.assertIsInstance(result.chain[1], stub_components.Image)

    async def test_send_decision_is_rolled_once_per_event(self) -> None:
        self.plugin = main.EmojiStickerPlugin(
            self.context, {"send_probability": 0.5}
        )
        with patch.object(main.random, "random", return_value=0.25) as mocked:
            first = await self._request()
            second_request = _StubProviderRequest("base prompt")
            await self.plugin.on_llm_request(self.event, second_request)
        self.assertEqual(mocked.call_count, 1)
        self.assertIn(PROMPT_HEADER, first.system_prompt)
        self.assertIn(PROMPT_HEADER, second_request.system_prompt)

        await self._respond("你好[[emoji_sticker:😊]]")
        # 掷过之后即使随机数反转，也不重新判定
        with patch.object(main.random, "random", return_value=0.99):
            result = await self._decorate([stub_components.Plain("你好")])
        self.assertEqual(len(result.chain), 2)
        self.assertIsInstance(result.chain[1], stub_components.Image)

    async def test_cached_miss_blocks_later_image(self) -> None:
        self.plugin = main.EmojiStickerPlugin(
            self.context, {"send_probability": 0.5}
        )
        with patch.object(main.random, "random", return_value=0.75):
            await self._request()
        await self._respond("你好[[emoji_sticker:😊]]")
        with patch.object(main.random, "random", return_value=0.01):
            result = await self._decorate([stub_components.Plain("你好")])
        self.assertEqual(len(result.chain), 1)
        self.assertIsInstance(result.chain[0], stub_components.Plain)

    def test_send_probability_is_clamped_and_invalid_uses_default(self) -> None:
        cases = [
            ({}, 1.0),
            ({"send_probability": 0}, 0.0),
            ({"send_probability": 0.25}, 0.25),
            ({"send_probability": -1}, 0.0),
            ({"send_probability": 2}, 1.0),
            ({"send_probability": "bad"}, 1.0),
            ({"send_probability": float("nan")}, 1.0),
        ]
        for config, expected in cases:
            plugin = main.EmojiStickerPlugin(self.context, config)
            self.assertAlmostEqual(plugin._send_probability(), expected)

    async def test_image_deleted_after_load_is_not_added(self) -> None:
        await self._request()
        await self._respond("你好[[emoji_sticker:😊]]")
        self.image.unlink()
        result = await self._decorate([stub_components.Plain("你好")])

        self.assertEqual(len(result.chain), 1)
        self.assertIsInstance(result.chain[0], stub_components.Plain)

    async def test_missing_mapping_leaves_prompt_and_reply_alone(self) -> None:
        (self.data_dir / "emoji_stickers.json").unlink()
        plugin = main.EmojiStickerPlugin(self.context, {})
        request = _StubProviderRequest("base prompt")
        await plugin.on_llm_request(self.event, request)
        response = _StubLLMResponse("你好[[emoji_sticker:😊]]")
        await plugin.on_llm_response(self.event, response)

        self.assertEqual(request.system_prompt, "base prompt")
        self.assertEqual(response.completion_text, "你好[[emoji_sticker:😊]]")

    async def test_disabled_plugin_does_not_inject_or_select(self) -> None:
        plugin = main.EmojiStickerPlugin(self.context, {"enabled": False})
        request = _StubProviderRequest("base prompt")
        await plugin.on_llm_request(self.event, request)
        response = _StubLLMResponse("你好[[emoji_sticker:😊]]")
        await plugin.on_llm_response(self.event, response)
        result = _StubResult([stub_components.Plain("你好[[emoji_sticker:😊]]")])
        self.event.result = result
        await plugin.on_decorating_result(self.event)

        self.assertEqual(request.system_prompt, "base prompt")
        self.assertEqual(response.completion_text, "你好[[emoji_sticker:😊]]")
        self.assertEqual(len(result.chain), 1)

    async def test_streaming_result_is_not_decorated(self) -> None:
        await self._request()
        await self._respond("你好[[emoji_sticker:😊]]")
        result = await self._decorate(
            [stub_components.Plain("你好")],
            ResultContentType.STREAMING_RESULT,
        )

        self.assertEqual(len(result.chain), 1)
        self.assertIsNone(self.event.get_extra(EXTRA_SELECTED))


def tearDownModule() -> None:
    shutil.rmtree(TEST_TMP_ROOT, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

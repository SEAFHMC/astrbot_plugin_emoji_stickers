"""AstrBot plugin: pick a sticker image via an LLM-emitted hidden emoji marker."""

from __future__ import annotations

import math
import random
from pathlib import Path
from typing import Any

import astrbot.api.message_components as Comp
from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import LLMResponse
from astrbot.api.star import Context, Star

from .core import (
    CatalogError,
    PROMPT_HEADER,
    StickerCatalog,
    load_catalog,
    strip_markers,
)

PLUGIN_NAME = "astrbot_plugin_emoji_stickers"
EXTRA_SELECTED = "_astrbot_emoji_stickers_selected"
EXTRA_SEND_DECISION = "_astrbot_emoji_stickers_send_decision"
_STREAMING_TYPE_NAMES = frozenset({"STREAMING_RESULT", "STREAMING_FINISH"})


def _get_astrbot_data_path() -> Path:
    try:
        from astrbot.api.util import get_astrbot_data_path
    except ImportError:
        from astrbot.core.utils.astrbot_path import get_astrbot_data_path
    return Path(get_astrbot_data_path())


class EmojiStickerPlugin(Star):
    def __init__(self, context: Context, config: Any = None):
        super().__init__(context)
        self.config = config if config is not None else {}
        self._catalog: StickerCatalog | None = None
        self._streaming_warned = False
        self._streaming_config_warned = False

        try:
            data_dir = self._data_dir()
            self._catalog = load_catalog(data_dir)
        except CatalogError as exc:
            logger.warning(
                "[emoji_stickers] 未加载 emoji 表情映射，插件将不生效：%s", exc
            )
            return
        except Exception:
            logger.exception("[emoji_stickers] 读取数据目录失败，插件将不生效")
            return

        for warning in self._catalog.warnings:
            logger.warning("[emoji_stickers] %s", warning)

        if self._catalog.usable:
            unique_files = {
                path
                for files in self._catalog.emoji_to_files.values()
                for path in files
            }
            logger.info(
                "[emoji_stickers] 映射加载完成：%d 个 emoji，%d 张图片。",
                len(self._catalog.display_emojis),
                len(unique_files),
            )
        else:
            logger.warning(
                "[emoji_stickers] 映射中没有可用表情图片，插件不会改写提示词或回复。"
                "请检查数据目录：%s",
                self._data_dir(),
            )

    def _data_dir(self) -> Path:
        name = getattr(self, "name", None) or PLUGIN_NAME
        return _get_astrbot_data_path() / "plugin_data" / name

    def _config_bool(self, key: str, default: bool) -> bool:
        try:
            value = self.config.get(key, default)
        except Exception:
            return default
        return value if isinstance(value, bool) else default

    def _is_enabled(self) -> bool:
        return self._config_bool("enabled", True)

    def _debug_enabled(self) -> bool:
        return self._config_bool("debug_logging", False)

    def _config_float(self, key: str, default: float) -> float:
        try:
            value = self.config.get(key, default)
        except Exception:
            return default
        if isinstance(value, bool):
            return default
        try:
            number = float(value)
        except (TypeError, ValueError):
            return default
        if not math.isfinite(number):
            return default
        return max(0.0, min(1.0, number))

    def _send_probability(self) -> float:
        return self._config_float("send_probability", 1.0)

    def _should_send(self) -> bool:
        probability = self._send_probability()
        if probability <= 0.0:
            return False
        if probability >= 1.0:
            return True
        return random.random() < probability

    def _streaming_enabled(self, event: AstrMessageEvent) -> bool:
        try:
            config = self.context.get_config(event.unified_msg_origin)
            provider_settings = config.get("provider_settings", {}) or {}
            return bool(provider_settings.get("streaming_response", False))
        except Exception as exc:
            if not self._streaming_config_warned:
                logger.warning(
                    "[emoji_stickers] 无法读取会话流式配置，为避免标记泄漏将不注入：%s",
                    exc,
                )
                self._streaming_config_warned = True
            return True

    def _note_streaming_skip(self) -> None:
        if self._debug_enabled():
            logger.info(
                "[emoji_stickers] 当前会话开启了流式输出，跳过提示词注入。"
            )
        if not self._streaming_warned:
            logger.warning(
                "[emoji_stickers] 检测到流式输出已开启，插件不会注入隐藏标记。"
                "请在 AstrBot 配置中关闭流式输出（provider_settings.streaming_response）后再使用。"
            )
            self._streaming_warned = True

    @staticmethod
    def _set_selected(event: AstrMessageEvent, selected: str | None) -> None:
        try:
            event.set_extra(EXTRA_SELECTED, selected)
        except Exception:
            pass

    @staticmethod
    def _get_selected(event: AstrMessageEvent) -> str | None:
        try:
            value = event.get_extra(EXTRA_SELECTED)
        except Exception:
            return None
        return value if isinstance(value, str) else None

    def _clear_selection(self, event: AstrMessageEvent) -> None:
        self._set_selected(event, None)

    @staticmethod
    def _get_send_decision(event: AstrMessageEvent) -> bool | None:
        try:
            value = event.get_extra(EXTRA_SEND_DECISION, None)
        except TypeError:
            try:
                value = event.get_extra(EXTRA_SEND_DECISION)
            except Exception:
                return None
        except Exception:
            return None
        return value if isinstance(value, bool) else None

    def _decide_send_once(self, event: AstrMessageEvent) -> bool:
        """掷一次发送判定并缓存在 event 上，同一条消息内不再重复掷。"""
        stored = self._get_send_decision(event)
        if stored is not None:
            return stored
        decision = self._should_send()
        try:
            event.set_extra(EXTRA_SEND_DECISION, decision)
        except Exception:
            pass
        return decision

    @staticmethod
    def _strip_leftover_markers(
        chain: Any,
    ) -> tuple[bool, list[str]]:
        if not chain:
            return False, []

        found = False
        markers: list[str] = []
        for component in chain:
            if not isinstance(component, Comp.Plain):
                continue
            text = getattr(component, "text", None)
            if not isinstance(text, str) or "emoji_sticker" not in text:
                continue
            cleaned, found_markers = strip_markers(text)
            if found_markers:
                component.text = cleaned
                found = True
                markers.extend(found_markers)
        return found, markers

    @filter.on_llm_request()
    async def on_llm_request(self, event: AstrMessageEvent, req: Any) -> None:
        try:
            self._clear_selection(event)
            if not self._is_enabled():
                return
            catalog = self._catalog
            if catalog is None or not catalog.usable:
                return
            if self._streaming_enabled(event):
                self._note_streaming_skip()
                return

            if not self._decide_send_once(event):
                if self._debug_enabled():
                    logger.info(
                        "[emoji_stickers] 发送概率未命中，跳过提示词注入。"
                    )
                return

            suffix = catalog.build_prompt_suffix()
            if not suffix:
                return
            system_prompt = getattr(req, "system_prompt", "") or ""
            if PROMPT_HEADER in system_prompt:
                return
            req.system_prompt = (
                f"{system_prompt}\n\n{suffix}" if system_prompt else suffix
            )
        except Exception:
            logger.exception("[emoji_stickers] on_llm_request 处理失败")

    @filter.on_llm_response()
    async def on_llm_response(
        self, event: AstrMessageEvent, resp: LLMResponse
    ) -> None:
        try:
            catalog = self._catalog
            if not self._is_enabled() or catalog is None or not catalog.usable:
                self._clear_selection(event)
                return
            if resp is None or getattr(resp, "is_chunk", False):
                return

            text = getattr(resp, "completion_text", None)
            if not isinstance(text, str):
                self._clear_selection(event)
                return

            cleaned, markers = strip_markers(text)
            if not markers:
                self._clear_selection(event)
                return

            if cleaned != text:
                resp.completion_text = cleaned

            selected = catalog.select_from_markers(markers)
            self._set_selected(event, selected)
            if self._debug_enabled():
                if selected is None:
                    logger.info(
                        "[emoji_stickers] 收到标记但 emoji 不在映射中：%r",
                        markers,
                    )
                else:
                    logger.info(
                        "[emoji_stickers] 模型选择 emoji=%r，候选图片 %d 张。",
                        selected,
                        len(catalog.lookup(selected)),
                    )
        except Exception:
            logger.exception("[emoji_stickers] on_llm_response 处理失败")
            self._clear_selection(event)

    @filter.on_decorating_result()
    async def on_decorating_result(self, event: AstrMessageEvent) -> None:
        try:
            if not self._is_enabled():
                self._clear_selection(event)
                return
            catalog = self._catalog
            if catalog is None or not catalog.usable:
                self._clear_selection(event)
                return

            result = event.get_result()
            if result is None:
                self._clear_selection(event)
                return
            content_type = getattr(result, "result_content_type", None)
            if getattr(content_type, "name", None) in _STREAMING_TYPE_NAMES:
                self._clear_selection(event)
                return

            chain = getattr(result, "chain", None)
            selected = self._get_selected(event)
            found, leftover = self._strip_leftover_markers(chain)
            if found:
                selected = catalog.select_from_markers(leftover)

            if not selected:
                self._clear_selection(event)
                return

            path = catalog.choose(selected)
            if path is None:
                if self._debug_enabled():
                    logger.info(
                        "[emoji_stickers] emoji=%r 当前没有可用图片，跳过。",
                        selected,
                    )
                self._clear_selection(event)
                return

            decision = self._get_send_decision(event)
            if decision is None:
                # 未经过 on_llm_request（例如结果链自带残留标记）时退回即时判定
                decision = self._should_send()
            if not decision:
                if self._debug_enabled():
                    logger.info(
                        "[emoji_stickers] 发送概率未命中，跳过图片：emoji=%r，概率=%.2f。",
                        selected,
                        self._send_probability(),
                    )
                self._clear_selection(event)
                return

            if chain is None:
                chain = []
                result.chain = chain
            chain.append(Comp.Image.fromFileSystem(str(path)))
            if self._debug_enabled():
                logger.info(
                    "[emoji_stickers] emoji=%r，附加图片：%s", selected, path
                )
            self._clear_selection(event)
        except Exception:
            logger.exception("[emoji_stickers] on_decorating_result 处理失败")
            self._clear_selection(event)

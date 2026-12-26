# Emoji 表情选择（astrbot_plugin_emoji_stickers）

让主模型在回复末尾输出一个隐藏标记：

```text
[[emoji_sticker:😊]]
```

插件读取标记里的 emoji，删除标记，再从本地映射中选一张对应图片，**并入同一条回复**发出。
emoji 标签可以来自 Telegram 贴纸包等现成数据，不需要另外设计情绪分类或写图片描述。

## 先看限制

- **目标平台是 QQ 官方机器人**（WebSocket 或 Webhook）。AstrBot 的 QQ 官方适配器不支持 `send_by_session`，也不能发原生 QQ 自定义表情。插件发送的是普通图片（富媒体消息），QQ 客户端会把它排在文字上方；它不是可收藏的 QQ 表情。
- **必须关闭流式输出**。请在 AstrBot 配置中保持 `provider_settings.streaming_response` 为 `false`。插件检测到流式输出开启时不会注入提示词，避免隐藏标记在剥离前泄漏。
- 只面向 AstrBot 的**标准 LLM 对话流程**。内置 Agent Runner、外部 Agent、工具调用循环和强制流式场景未验证。
- 模型有权选择不配图；没有出现标记时，插件不会凭空发送表情。

## 工作方式

1. 插件启动时从数据目录加载 `emoji_stickers.json`。
2. 每次 LLM 请求前，插件把固定的“表情图片协议”和可用 emoji 列表追加到 system prompt。协议不随对话变化；映射变化后才需要重载插件。
3. 模型回复带标记时，插件在 `on_llm_response` 中删除所有标记，取最后一个可识别的 emoji。
4. 在 `on_decorating_result` 中，插件按 `send_probability` 随机决定是否发送图片；命中时把 `Image` 组件追加到当前结果的消息链，由 QQ 官方适配器一次性发出文字和图片。未命中时只发送文字，隐藏标记仍会被移除。

每张贴纸可以绑定多个 emoji；多个贴纸也可以共享一个 emoji，此时每次随机选一张。插件不修改模型正文里的普通 emoji。

## 安装

1. 将整个 `astrbot_plugin_emoji_stickers` 目录打包成 zip（zip 顶层保留插件文件夹）。
2. 在 AstrBot WebUI 的插件页上传并安装，启用插件。
3. 重新加载插件（或在首次配置完数据后重载）。

插件没有第三方 Python 依赖。
插件按 AstrBot 4.x 的公开钩子编写，`metadata.yaml` 声明兼容范围 `>=4.16,<5`。

## 配置数据

数据放在 AstrBot 的插件数据目录：

```text
<AstrBot>/data/plugin_data/astrbot_plugin_emoji_stickers/
├─ emoji_stickers.json
└─ stickers/
   ├─ 001.webp
   └─ 002.webp
```

Docker 部署时这是容器内路径，需要挂载或进入容器操作。
插件目录下的 `examples/` 含一份示例映射和 3 张占位图片；把 `examples/stickers/` 复制到数据目录、把 `examples/emoji_stickers.example.json` 复制并重命名为 `emoji_stickers.json`，即可先做一次冒烟测试。插件不会自动复制这些文件。

`emoji_stickers.json` 示例：

```json
{
  "version": 1,
  "stickers": [
    {
      "file": "001.webp",
      "emojis": ["😊", "🙂"]
    },
    {
      "file": "002.webp",
      "emojis": ["😭"]
    }
  ]
}
```

规则：

- `file` 必须是相对 `stickers/` 的路径；不能使用 `..` 或跳出该目录的绝对路径。
- 图片必须存在，扩展名只允许 `.webp`、`.png`、`.jpg`、`.jpeg`、`.gif`、`.bmp`，大小必须在 1 字节到 5 MiB 之间。
- `emojis` 必须是非空字符串数组；同一个文件可以对应多个 emoji。
- 每个 emoji 实际匹配到的图片数、缺失文件和跳过原因都会在插件启动时写入 AstrBot 日志。
- 映射只在插件加载时读取；修改后请在 WebUI 重载插件。

建议图片沿用 Telegram 静态贴纸的规格（约 512 px、500 KB 以内），但插件只检查路径、扩展名和大小，不会重采样图片。

## 配置项

| 配置 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `enabled` | bool | `true` | 总开关 |
| `debug_logging` | bool | `false` | 记录选中 emoji、候选数量和跳过原因 |
| `send_probability` | float | `1.0` | 模型选中表情后实际发送贴纸的概率，取值范围 0–1；0 表示不发送，1 表示每次发送 |

`send_probability` 默认是 `1.0`，保持原来“每次选中就发送”的行为。WebUI 会把它显示为 0–1 的滑块。

隐藏标记格式、文件名和协议文本固定，不通过配置修改。

## 为什么这样可以省 token

- 不需要人工设计“情绪分类清单”并逐张写图片说明；标签直接复用贴纸数据（例如 Telegram 贴纸自带的 emoji）。
- 不在回复之后再调用一个分类模型，而是在主模型同一次回复里用一个短标记表达选择。
- 协议文本和可用 emoji 列表是固定后缀，不随每轮对话变化，对 prompt cache 友好。
- 发送的贴纸图片只在本次外发消息链里临时使用，不写入模型对话历史，因此不会在后续请求中重复占用图片/视觉 token；隐藏标记会在写入历史前删除，模型历史只保留清洗后的正文。

但这不是零 token：可用 emoji 列表会随映射规模增长，模型每次也要多输出一个标记；每轮仍会注入固定协议和列表的文本 token。映射很大时（尤其上百个不同 emoji），建议拆分或精简后再用。

## 失败时的行为

- 映射缺失、JSON 损坏或没有可用贴纸：插件只写日志，不注入协议，不改变任何回复。
- 模型没有输出标记：不发送图片，文字照常发送。
- 标记里的 emoji 不在映射中：标记会被删除，不发送图片。
- 发送概率未命中：不发送图片，标记照常删除，文字照常发送。
- 图片在加载后被删除：跳过图片，文字照常发送。
- 读取不到会话的流式配置时：按“可能流式”处理，停止注入并记录警告。
- 任何钩子内异常都会被捕获并记录，不打断原有回复。

## 验证

在插件目录运行测试（包含纯逻辑测试，以及用最小 AstrBot 桩覆盖钩子流程的测试）：

```text
python -m unittest discover -s tests -v
```

真实 QQ 官方 Bot 的端到端验证仍需在实际 AstrBot 实例上完成：

1. 关闭流式输出，确认 `provider_settings.streaming_response` 为 `false`；
2. 放入至少一张有效图片和一条映射，重载插件；
3. 触发一条带情绪的回复，确认标记不出现在用户侧、图片与文字在同一条回复里；
4. 再测未知 emoji、缺失图片、空映射和流式开启四种情况。

## 已知限制

- QQ 官方 Bot 只能收到普通图片形态的“表情”，不能收到原生 QQ 表情，也无法控制图片与文字的上下顺序。
- 模型没有遵循隐藏标记协议时不会补发图片。
- emoji 标签本身是粗糙的检索键：部分贴纸可能没有贴切 emoji，多个贴纸共享一个 emoji 时只能随机选择。最终效果取决于映射质量。
- 没有 WebUI 管理页、Telegram 贴纸包导入器、多套贴纸包切换或图片标签自动生成。

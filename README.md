# WeChat Dot Bridge

在微信里和已有的 **OpenAI dot** 聊天，或让服务器直接把备份结果、训练进度和定时提醒发给你。

桥接运行在你的 Linux 主机上，无需开放公网入站端口。当前为 **0.1.0 实验版**，仅支持绑定账号的本人私聊。

| 用途 | 需要准备 | 接入指南 |
| --- | --- | --- |
| 只收微信通知 | 微信绑定和本机脚本，无需 dot 或 Tunnel | [启动通知服务](docs/NOTIFICATIONS.md#只收通知) |
| 和 dot 聊天，同时收通知 | 已有 dot、私人开发者插件、[Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) 和 [MCP Events](https://developers.openai.com/plugins/build/mcp-events) 权限 | [安装用户服务](docs/INSTALL.md) → [连接 dot](docs/DOT_SETUP.md) |

## 快速开始

准备 Python 3.11+ 和 [uv](https://docs.astral.sh/uv/)，然后在 Linux 上运行以下命令。

```bash
git clone https://github.com/cd233ljx/wechat-dot-bridge.git
cd wechat-dot-bridge
uv sync --locked --all-extras
```

接下来按上表的指南绑定微信并启动服务。**同一个微信绑定只能有一个接收端。** 已运行 dot 桥接时，直接使用内置通知接口，无需再启动 `serve-local`。

## 从本机发一条微信通知

先在绑定的微信私聊里发一个英文句点 `.`，让桥接取得发送上下文。然后用运行桥接的系统用户在本机执行以下命令。若安装时自定义了状态目录，请相应修改 `WDB_STATE`。

```bash
WDB_STATE="$HOME/.local/share/wechat-dot-bridge"
curl -sS --unix-socket "$WDB_STATE/notify.sock" http://localhost/v1/notifications \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: backup-demo-001' \
  -d '{"text":"服务器备份完成，校验通过。"}'
```

请求通过私有 Unix socket 提交，收件人固定为你自己。每条新通知换一个 `Idempotency-Key`。如果提交超时，使用相同的键和正文重试可避免重复提交。

返回的 `id` 可用于[查询发送状态](docs/NOTIFICATIONS.md#核对结果)。`queued` 表示已排队，`accepted` 表示微信接口已受理，手机是否收到还需另行确认。若结果为 `uncertain`，桥接不会自动重发，请先核对手机。

> [!TIP]
> **长时间没聊天，想继续收通知？** 本项目实测，超过 24 小时没给机器人发消息时，微信可能拒绝主动推送。单独发送英文句点 `.` 可[静默刷新会话](docs/NOTIFICATIONS.md#静默刷新微信会话)，不会触发 dot、输入提示或自动回复。聊天模式下，中文句号 `。`、带空格的文本和引用消息仍会交给 dot。

## 在微信里使用 dot

- 连发几张截图，再问「这几次报错有什么共同点？」dot 可以合并处理多条来信。
- 发一份文本文件，请 dot 整理后把结果作为文件传回微信。长任务可以先回进度，再回结果。
- 引用之前的消息继续提问，或发一条语音。桥接会尝试还原引用，保留语音和微信提供的转写。视频也能收发，具体理解能力取决于 dot。

模型能力来自原有 dot。桥接把消息、附件和发送状态保存在本机私有目录，dot 读取的内容会进入你的 OpenAI 会话。请保持插件仅本人可用。详见[能力与实测范围](docs/CAPABILITIES.md)和[数据安全边界](docs/SECURITY.md)。

## 文档与维护

[文档索引](docs/README.md) · [微信端验收](docs/ACCEPTANCE.md) · [排查、备份与升级](docs/OPERATIONS.md) · [变更记录](CHANGELOG.md) · [贡献指南](CONTRIBUTING.md) · [报告安全问题](SECURITY.md)

项目使用 Python、官方 MCP SDK、AnyIO、HTTPCore、Standard Webhooks 和 SQLite。微信协议参考 [Tencent/openclaw-weixin](https://github.com/Tencent/openclaw-weixin)，通道和会话管理参考 [cc-connect](https://github.com/chenhg5/cc-connect)。[上游审查](docs/UPSTREAM_AUDIT.md)记录了参考版本与适配差异。

原创代码采用 [MIT](LICENSE)，第三方来源见 [NOTICE](NOTICE.txt)。本项目与 OpenAI、腾讯无隶属或背书关系。

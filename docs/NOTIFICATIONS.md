# 本机微信通知接口

已有 dot 桥接服务时，使用配置中 `state_dir` 的值设置 `WDB_STATE`，直接跳到[提交通知](#提交)。同一绑定只能运行一个接收端。

## 只收通知

独立模式无需 dot、Tunnel 或安装脚本。在[准备好源码和依赖](../README.md#快速开始)后，从项目根目录执行以下步骤。若已有其他程序接收同一绑定的消息，先停止旧接收端，包括其他主机上的实例。

### 绑定微信

在同一个终端设置状态目录。已有桥接绑定时，使用原有的状态目录并直接[启动服务](#启动服务)。

```bash
export WDB_STATE="$HOME/.local/share/wechat-dot-bridge"
```

首次绑定可以扫码，也可以导入已有绑定。选择扫码时，先生成本地二维码。

```bash
uv run --locked --all-extras wechat-dot-bridge --state-dir "$WDB_STATE" login-start
uv run --locked --all-extras python scripts/render_login_qr.py \
  --state-dir "$WDB_STATE" --output "$WDB_STATE/weixin-login-qr.png"
```

在可信设备上打开 `$WDB_STATE/weixin-login-qr.png`，用手机微信扫码确认。不要把二维码上传到公共图床或发给他人。回到终端查询结果。

```bash
uv run --locked --all-extras wechat-dot-bridge --state-dir "$WDB_STATE" login-poll
```

等待中可重复查询。若返回 `requires_phone_verification: true`，在命令末尾加 `--verification-code` 后按提示输入。确认 `confirmed` 后继续。

若选择[导入已有的 OpenClaw 或 cc-connect 绑定](INSTALL.md#3-导入绑定或扫码)，跳过扫码步骤，将下面的示例路径换成自己的绑定文件路径。

```bash
uv run --locked --all-extras wechat-dot-bridge --state-dir "$WDB_STATE" \
  import-binding /private/path/to/selected-account.json
```

### 启动服务

```bash
uv run --locked wechat-dot-bridge --state-dir "$WDB_STATE" resume --confirm-single-consumer
uv run --locked wechat-dot-bridge --state-dir "$WDB_STATE" serve-local
```

`serve-local` 在前台运行。保持终端开启，在微信向已绑定会话发一个英文句点 `.`，然后另开终端，设置相同的 `WDB_STATE` 并[提交通知](#提交)。独立模式下的所有来信都只用于更新发送上下文，不会排入 dot 待办。

## 使用通知接口

### 静默刷新微信会话

在已绑定的本人私聊里单独发送英文句点 `.`。聊天模式下，桥接只在本机保存微信返回的发送上下文，不通知 dot、不显示输入提示，也不回复这条消息。中文句号 `。`、多个点、前后有空格的文本、引用、附件和语音仍按正常来信处理。

微信未提供新上下文时保留原有上下文。刷新不会重发失败或结果不明的通知，也不保证微信会接受接下来的推送。可在本机用 `latency --limit 1` 检查最近一条记录。成功保存时只有 `received` 阶段，结果为 `context_only`。

### 提交

业务程序负责验证自己的 webhook、决定发送时机并生成正文。以桥接服务的系统用户，通过私有目录（0700）中的 Unix socket（0600）发送 HTTP 请求。没有 TCP 监听。

```bash
curl --unix-socket "$WDB_STATE/notify.sock" http://localhost/v1/notifications \
  -H 'Content-Type: application/json' -H 'Idempotency-Key: backup-job-001' \
  -d '{"text":"服务器备份完成"}'
```

请求仅接受 `text`（最多 64 KiB UTF-8）和可选的 `expires_at`（Unix 秒，每段发送前检查）。接收方固定为当前绑定的本人。每个事件使用唯一的 `Idempotency-Key`，长度 1–128，允许 ASCII 字母、数字和 `_.:-`。同键同内容及相同截止时间返回原记录，冲突返回 409。请求超时可用完全相同的请求查询或恢复提交。

### 核对结果

202 表示已排队或正在发送。用响应中的 `id` 查询：

```bash
curl --unix-socket "$WDB_STATE/notify.sock" "http://localhost/v1/notifications/$NOTIFICATION_ID"
```

`accepted` 表示微信上游受理了全部分段，手机是否显示需另行确认。`expired` 表示剩余内容已过期。`uncertain` 表示发送结果不明，服务不会自动重发。通过 `queue` 可找回记录；核对手机后停止服务，用 `resolve-send ID --outcome delivered` 或 `not-delivered` 标记当前分段。若尚有后续分段，结果为 `partial`，后续分段不会补发。

缺少上下文返回 409，未绑定或暂停返回 503，通知队列已满返回 429。正文、签名凭据与微信身份均无需出现在 URL 或访问日志中。停止服务即关闭 socket，队列与接收上下文保存在私有 SQLite 中。升级到数据库版本 10 前按[运维说明](OPERATIONS.md)备份。

## 诊断与限额

`diagnose` 的 `notifications` 和 `status` 的 `diagnostics.notifications` 给出当前绑定的累计状态、最近 24 小时按提交时间统计的状态与固定错误类别、最早排队时长。近期失败、过期、等待过久会触发问题项，uncertain 和 partial 持续提示。通道轮询成功不会清除记录。202 后按 ID 查询终态，重复提交相同键不会重发失败记录。调用端可合并高频进度，保留开始、失败、完成三个独立事件。

聊天回复优先。主动通知之间先完成已经开始的分段，再按最早截止时间和提交顺序处理。业务需要限额时可在配置中增加 `notification_policy`，包含 `limit`（1 到 10000）和 `window_seconds`（1 到 86400）。默认关闭。窗口按本机数据库中新提交通知的数量计算，包含已过期或失败项，跨重启有效。超额返回 429 和 `notification_budget_exceeded`，重复键查询、聊天回复和同一通知的分段不占新名额。上游实际限流仍触发通道冷却。回退不支持此配置的程序前移除该可选字段。

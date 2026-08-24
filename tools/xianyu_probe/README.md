# XianYu WebSocket Event Probe

这个目录是独立的“闲鱼事件协议探针”。它只观察闲鱼 WebSocket 收到的 frame，用来确认真实账号在文字消息、拍下未付款、付款、付款后发消息、取消订单这些场景下会出现什么字段。

它不会自动回复用户，不会修改闲鱼商品或订单，不会调用 McDonald's MCP，不会创建麦当劳订单，也不会支付。

## 配置 Cookie

不要把 Cookie 写进代码、日志或 Git。

PowerShell：

```powershell
$env:XIANYU_COOKIE = '从浏览器复制的完整 Cookie'
```

也可以复制项目根目录的示例文件：

```powershell
Copy-Item .env.xianyu.example .env.xianyu.local
notepad .env.xianyu.local
```

然后只在 `.env.xianyu.local` 中填写：

```text
XIANYU_COOKIE=从浏览器复制的完整 Cookie
XIANYU_DECRYPT_JS=.runtime/XianYuApis/static/goofish_js_version_2.js
# 可选：从浏览器 Network 里复制真实 ACCS WebSocket 请求 URL
XIANYU_ACCS_WS_URL=wss://msgacs.m.taobao.com/accs/auth?token=...
```

`.env.xianyu.local` 已被 `.gitignore` 忽略，禁止提交。

可选：如果你本机已有 `cv-cat/XianYuApis`，并且希望尝试解析加密 payload，可以指定它的 JS 文件：

```powershell
$env:XIANYU_DECRYPT_JS = 'D:\path\to\XianYuApis\static\goofish_js_version_2.js'
```

没有 `XIANYU_DECRYPT_JS` 时，probe 仍会保存 WebSocket frame 外层结构，并把无法解析的 sync payload 记录为长度和 hash。

启动时会打印脱敏诊断：

```text
XianYu decrypt diagnostics
Decrypt JS: FOUND / NOT FOUND
Node: FOUND / NOT FOUND
decrypt export: FOUND / NOT FOUND
compatibility self-test: PASS / FAIL
```

这些诊断不会打印 Cookie、token、payload、买家信息或订单 ID。

## 启动 probe

推荐使用项目后端虚拟环境：

```powershell
.\backend\.venv\Scripts\python.exe tools\xianyu_probe\main.py
```

默认日志目录：

```text
.runtime/xianyu-probe/
```

你也可以指定目录：

```powershell
.\backend\.venv\Scripts\python.exe tools\xianyu_probe\main.py --output-dir .runtime\xianyu-probe
```

### 浏览器 ACCS 消息通道

闲鱼网页版消息页可能使用浏览器 ACCS 通道，而不是旧的 `wss-goofish.dingtalk.com` 通道。表现是 Network 里出现：

```text
wss://msgacs.m.taobao.com/accs/auth?token=...
```

这种情况下使用 ACCS probe：

```powershell
.\backend\.venv\Scripts\python.exe tools\xianyu_probe\accs_probe.py `
  --output-dir .runtime\xianyu-probe-accs
```

如果本机自动调用 `mtop.taobao.idlemessage.pc.accs.token` 返回“令牌过期”，可以把浏览器里已成功 `101 Switching Protocols` 的完整 WebSocket URL 写入 `.env.xianyu.local`：

```text
XIANYU_ACCS_WS_URL=wss://msgacs.m.taobao.com/accs/auth?token=...
```

注意：这个 URL 里的 `token` 也是登录凭证，不要发给别人，不要提交 GitHub。probe 只打印 `ACCS token: OBTAINED`，不会打印 token 本体。

## 测试 marker

另开一个终端，在每个真实动作发生前后写入 marker：

```powershell
.\backend\.venv\Scripts\python.exe tools\xianyu_probe\marker.py "STEP_1_TEXT_MESSAGE"
.\backend\.venv\Scripts\python.exe tools\xianyu_probe\marker.py "STEP_2_ORDER_CREATED"
.\backend\.venv\Scripts\python.exe tools\xianyu_probe\marker.py "STEP_3_ORDER_PAID"
.\backend\.venv\Scripts\python.exe tools\xianyu_probe\marker.py "STEP_4_MESSAGE_AFTER_PAYMENT"
.\backend\.venv\Scripts\python.exe tools\xianyu_probe\marker.py "STEP_5_ORDER_CANCELLED"
```

marker 会写入 `sanitized.jsonl`，格式类似：

```json
{"type":"TEST_MARKER","name":"STEP_3_ORDER_PAID","timestamp":"..."}
```

## 停止

在 probe 终端按 `Ctrl+C`。

## 日志文件

- `.runtime/xianyu-probe/raw-local.jsonl`
  - 本机调试用，保存更接近原始的 frame 结构。
  - 已被 `.gitignore` 忽略，禁止提交。

- `.runtime/xianyu-probe/sanitized.jsonl`
  - 脱敏后的分析文件。
  - Cookie、token、authorization、手机号、地址、昵称、用户 ID、订单/会话 ID 等会被脱敏或稳定 hash。
  - 仍放在 `.runtime/` 下，默认也不会提交。

控制台每收到事件只打印摘要：

```text
[EVENT #17]
lwp: ...
cid: hash_xxx
likely_message: true/false
keys:
  - ...
interesting fields:
  - ...
```

不会把完整巨大 JSON 打到终端。

## 分析事件

```powershell
.\backend\.venv\Scripts\python.exe tools\xianyu_probe\analyze_events.py
```

输出：

```text
.runtime/xianyu-probe/analysis.json
.runtime/xianyu-probe/analysis.md
```

分析会按 marker 前后默认 10 秒分组，比较每一步附近出现了哪些事件、哪些字段新出现，重点保留真实存在的 `itemId`、`orderNo`、`tradeId`、`sku`、`amount`、`status`、`cid` 等字段。

## 只读历史排查

如果卖家端能看到消息，但 WebSocket probe 没有收到 `reminderContent` / `senderUserId` / `cid`，先不要接入正式业务。可以用下面两个只读脚本拆分问题。

### 1. 从 WebSocket 启动摘要中的 sessionId 拉历史

这个脚本读取本机 `.runtime/.../raw-local.jsonl` 中已经捕获到的 `/s/vulcan` 会话摘要，然后调用只读 `listUserMessages`：

```powershell
.\backend\.venv\Scripts\python.exe tools\xianyu_probe\history_probe.py `
  --source-raw .runtime\xianyu-probe\raw-local.jsonl `
  --output-dir .runtime\xianyu-probe-history `
  --needle XIANYU_TEST_004
```

它不会回复、不会改商品、不会改订单。命中时只打印 session hash，不打印完整消息或 Cookie。

### 2. MTOP 最近会话 / 消息同步探针

如果启动摘要里没有目标会话，可以拉最近普通买家会话：

```powershell
.\backend\.venv\Scripts\python.exe tools\xianyu_probe\mtop_sync_probe.py `
  --output-dir .runtime\xianyu-probe-mtop `
  --session-types 1 `
  --fetch-sessions 50 `
  --message-sessions 30 `
  --needle XIANYU_TEST_004
```

常见 `sessionTypes`：

- `1`：普通单聊 / 买家会话
- `3`：系统消息
- `1,28,19,13,15,32,3`：前端源码中出现的全量列表

如果 Cookie 对应的账号不是卖家账号，probe 可能只能看到该账号自己的买家侧历史。一个很实用的判断方式是：在 `/s/vulcan` 会话摘要中，当前登录用户如果总是出现在 `extUserId`，而从不出现在 `ownerUserId` / `itemSellerId`，通常说明当前 Cookie 不是商品 owner / 卖家账号 Cookie。

## 重新分析旧 raw-local

如果修复了解密或解析逻辑，不需要重新跑真实订单，可以先重放旧日志：

```powershell
.\backend\.venv\Scripts\python.exe tools\xianyu_probe\reanalyze_raw.py `
  --decrypt-js .runtime\XianYuApis\static\goofish_js_version_2.js
```

输出不会覆盖旧文件：

```text
.runtime/xianyu-probe/sanitized-v2.jsonl
.runtime/xianyu-probe/analysis-v2.json
.runtime/xianyu-probe/analysis-v2.md
```

## 安全边界

这个 probe 当前只是观察工具：

- 不自动回复闲鱼用户
- 不修改闲鱼商品 / 订单
- 不调用 McDonald's MCP
- 不创建麦当劳订单
- 不打开支付链接
- 不写入正式 BusinessOrder

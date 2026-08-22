# 闲鱼网页只读事件桥接扩展

这个扩展只用于本机调试：观察你已经登录的 `https://www.goofish.com/*` 页面自己收到的 WebSocket / allowlisted HTTP 响应，并把事件单向发送到本机 Python receiver。

它不是通用爬虫，不会自动回复闲鱼消息，不会点击页面，不会创建订单，不会付款，也不会调用麦当劳 MCP。

## 安装和测试

1. 在项目根目录启动 receiver：

   ```powershell
   cd D:\麦当劳代下单项目
   python tools\xianyu_probe\browser_receiver.py
   ```

2. 复制终端里显示的 `Receiver key`。
3. 打开 Chrome，地址栏输入 `chrome://extensions`。
4. 打开右上角“开发者模式”。
5. 点击“加载已解压的扩展程序”。
6. 选择 `D:\麦当劳代下单项目\tools\xianyu_browser_probe`。
7. 点击扩展图标，确认端口是 `8765`，粘贴 `Receiver key`，保持 Capture 开启，点“保存”。
8. 打开或完全刷新闲鱼消息页面：`https://www.goofish.com/`。
9. 再点扩展图标，理想状态是：
   - `Probe receiver: CONNECTED`
   - `Page hook: ACTIVE`
   - `ACCS WebSocket: FOUND`
10. 让买家账号手动发送唯一文字：`XIANYU_TEST_007`。
11. 回到 receiver 终端和 `.runtime\xianyu-probe\sanitized.jsonl`，检查是否出现 `SERVICE: idlefish.xmsg` / `MESSAGE DETECTED` / `XIANYU_TEST_007`。
12. 生成分析报告：

   ```powershell
   python tools\xianyu_probe\analyze_events.py --input .runtime\xianyu-probe\sanitized.jsonl --output-dir .runtime\xianyu-probe
   ```

## 日志

- `.runtime\xianyu-probe\raw-local.jsonl`：本机 raw 记录，已被 Git 忽略，不要提交。
- `.runtime\xianyu-probe\sanitized.jsonl`：脱敏记录，默认也不要提交。
- `.runtime\xianyu-probe\analysis.json`
- `.runtime\xianyu-probe\analysis.md`

扩展和 receiver 不记录 Cookie、Authorization、ACCS URL query token、localStorage/sessionStorage 登录凭据、支付链接或支付秘密。

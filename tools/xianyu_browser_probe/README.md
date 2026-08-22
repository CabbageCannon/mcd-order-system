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

## 如果扩展只看到 ACCS 连接但没有收到消息帧

可以用 CDP 网络观察脚本做一次旁路抓包。它只读取 Chrome DevTools Protocol 的 Network 事件，不点击网页、不发送消息、不修改订单。

1. 关闭所有 Chrome 窗口。
2. 用 PowerShell 启动带本机调试端口的 Chrome：

   推荐直接运行本项目脚本：

   ```powershell
   cd D:\麦当劳代下单项目
   powershell -ExecutionPolicy Bypass -File tools\xianyu_probe\start_cdp_chrome.ps1
   ```

   这个脚本默认使用独立 Chrome 调试配置目录 `.runtime\chrome-cdp-profile`，不会关闭或改动你平时使用的 Chrome。缺点是新窗口可能需要重新登录闲鱼。

   也可以手动启动：

   ```powershell
   & "$env:ProgramFiles\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --remote-allow-origins=http://127.0.0.1:9222
   ```

   如果 Chrome 装在用户目录，改用：

   ```powershell
   & "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --remote-allow-origins=http://127.0.0.1:9222
   ```

3. 在这个 Chrome 里打开 `https://www.goofish.com/im` 并进入消息页面。
4. 启动 CDP 网络观察：

   ```powershell
   cd D:\麦当劳代下单项目
   python tools\xianyu_probe\cdp_network_probe.py
   ```

5. 等终端显示 `attached page: 聊天_闲鱼`。
6. 在 Chrome 里按 `Ctrl+R` 完全刷新闲鱼消息页。CDP 不会回放已经存在的 WebSocket，所以必须在 probe 启动后刷新一次。
7. 刷新完成后，让买家账号手动发送 `XIANYU_TEST_007`。
8. 等 5-10 秒后按 `Ctrl+C` 停止脚本。
9. 查看日志：

   - `.runtime\xianyu-probe-cdp\raw-local.jsonl`
   - `.runtime\xianyu-probe-cdp\sanitized.jsonl`

10. 生成分析：

   ```powershell
   python tools\xianyu_probe\analyze_events.py --input .runtime\xianyu-probe-cdp\sanitized.jsonl --output-dir .runtime\xianyu-probe-cdp
   ```

这个脚本会帮助判断新消息来自：

- `wss://msgacs.m.taobao.com/accs/auth`
- `wss://wss-goofish.dingtalk.com/`
- 闲鱼 / 淘宝 MTop 的 message/order/item 相关接口
- 或仅仅是 `gm.mmstat.com/xianyu.pc_im.chat_msgcard_exp` 曝光统计

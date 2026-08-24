# McDonald's Order Agent

卖家侧的麦当劳订单辅助工作台。它不再把客户引导到一个点餐网页，而是帮助卖家把闲鱼客户的自然语言需求转换为一份经过官方菜单验证的订单预览：查询门店、查询当前菜单、读取套餐详情和合法定制项、计算真实价格、由管理员确认后创建**未支付**订单，再由管理员本人完成支付并查询取餐信息。

> 当前项目不含、也不会实现自动支付、支付密码保存、支付页自动化、Playwright 付款、麦当劳账号池或非官方接口逆向。支付链接只在管理员接口和后台显示，必须由管理员手动操作。

## 核心流程

```text
闲鱼订单 + 客户需求
        ↓
Agent 仅解析“意图”（不产生 ProductCode/价格事实）
        ↓
官方 McDonald's MCP：门店 → 当前菜单 → 套餐详情 → 合法定制 → calculate-price
        ↓
订单预览 + 利润保护
        ↓
管理员二次确认
        ↓
create-order（仅创建未支付订单，禁止自动重试）
        ↓
管理员本人支付 → query-order → 取餐号
```

## 安全不变量

- MCP 是门店、商品、套餐结构、定制项、价格和订单状态的唯一事实来源；LLM 只可提取客户意图。
- Agent 不会猜测 ProductCode、套餐配置、门店 ID 或价格；任何 MCP Tool 缺失或参数 schema 变化都会明确失败。
- 不自动替换任何商品或定制项；例如没有中杯可乐时，不会改为雪碧。
- `calculate-price` 是进入创建预览的强制步骤。
- `create-order` 只能从 `AWAITING_CONFIRMATION` 状态人工确认后发起；数据库记录 `create_order_requested_at` 与唯一 `creation_attempt_id`，重复点击只会有一次真实调用。
- `create-order` 网络超时进入 `UNKNOWN_CREATE_RESULT`，绝不自动重试，必须人工通过官方历史订单核对。
- 当预计利润低于 `MIN_PROFIT_CENTS` 时，系统拦截订单；管理员可明确覆盖，覆盖与后续确认均写入 `order_events`。
- `MCD_MCP_TOKEN` 和 `LLM_API_KEY` 只在后端环境变量中读取，不入库、不返回浏览器、不写入日志或 Git。
- `payH5Url` 仅在管理员 Agent API 返回；旧公开客户 API 永远不含支付 URL。

## 架构

```text
frontend/                         React + Ant Design 卖家工作台
  /admin/agent                    新的 Agent 主页面

backend/app/
  integrations/mcd_mcp/           Streamable HTTP MCP client、Tool Adapter、错误处理、Fake client
  integrations/llm.py             可选 OpenAI-compatible 意图解析器
  services/agent_orders.py        受限 Agent + 显式工作流 + 利润/创建闸门
  services/configuration_matcher.py  round-aware 套餐内部配置匹配与确认闸门
  api/agent.py                    仅管理员可访问的 Agent API
  models.py                       保留 BusinessOrder / OrderEvent，并增加 Agent 字段
  providers/                      旧 V0.1 Manual Restaurant/Catalog/Fulfillment（legacy）
  scripts/live_mcd_smoke_test.py  显式确认的真实 MCP Smoke Test
```

旧的 CustomerOrderPage、Manual Catalog 和客户定位选店 API 保留为 legacy，以保护现有订单数据和手工履约流程；新后台默认打开 `/admin/agent`。

## 配置与启动

需要 Python 3.12+ 和 Node.js 20+。

### 一键启动（Windows）

```powershell
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

首次运行会创建 `backend/.venv`、安装依赖、执行 Alembic 迁移并写入种子数据，然后在后台启动服务：

- 管理后台：`http://localhost:5173/admin/agent`
- API 健康检查：`http://localhost:8000/health`
- 运行日志：`.runtime/`（已被 Git 忽略）

使用 `-OpenBrowser` 可自动打开管理员后台。正式使用前请编辑 `backend/.env`：

```env
DATABASE_URL=sqlite:///./data/app.db
JWT_SECRET=use-a-long-random-secret
ADMIN_USERNAME=admin
ADMIN_PASSWORD=change-me

MCD_MCP_URL=https://mcp.mcd.cn
MCD_MCP_TOKEN=

LLM_PROVIDER=openai-compatible
LLM_BASE_URL=
LLM_API_KEY=
LLM_MODEL=

ENABLE_MCD_LIVE_TOOLS=true
ALLOW_LIVE_ORDER_CREATION=false
LIVE_TEST_MAX_ORDERS=2
MIN_PROFIT_CENTS=100
MAX_AGENT_STEPS=20
MCD_TOOL_TIMEOUT_SECONDS=15
MCD_READ_RETRY_ATTEMPTS=3
ALLOW_WITH_ORDER_CARD_PURCHASE=false
COMPONENT_AUTO_MATCH_MIN_SCORE=0.92
COMPONENT_AUTO_MATCH_MIN_MARGIN=0.15
COMPONENT_MATCH_RECALL_LIMIT=12
```

`backend/.env` 是唯一的后端配置来源：无论从项目根目录、`backend/` 目录、测试还是一键脚本启动，都会读取此文件；根目录 `.env` 不会被后端加载。真实 `.env` 已由 `.gitignore` 排除；示例文件中的 `MCD_MCP_TOKEN` 与 `LLM_API_KEY` 必须保持为空。

生产环境优先使用 `ADMIN_PASSWORD_HASH`，而不是原始密码环境变量。若同时设置两个值，**Hash 优先**，此时修改 `ADMIN_PASSWORD` 不会改变登录密码。Hash 可使用 `$2b$...` 或引号包裹的 `$2b$...`；不要写成 Python bytes literal（例如 `b"$2b$..."`）。格式错误会返回 `ADMIN_PASSWORD_HASH_FORMAT_INVALID`，而不是伪装成密码错误。

### 管理员认证与重启诊断

```powershell
cd backend
.\.venv\Scripts\python.exe scripts\diagnose_admin_auth.py
# 仅在本机交互终端进行一次不落盘的密码验证：
.\.venv\Scripts\python.exe scripts\diagnose_admin_auth.py --check-password
```

诊断脚本只输出是否配置、Hash 前缀/长度和 JWT 是否为默认值，绝不显示密码、完整 Hash 或 JWT Secret。

`Settings` 在 Python import 时读取环境变量。因此修改 `backend/.env` 后必须重启服务：

```powershell
powershell -ExecutionPolicy Bypass -File .\start.ps1 -Restart
```

一键脚本会在 `.runtime/backend.pid` 和 `.runtime/frontend.pid` 记录**已验证的监听进程**。普通启动遇到本项目已记录的后端会明确提示环境变量尚未生效；`-Restart` 仅停止 PID 与启动时间均匹配的受管进程。占用端口但未被本项目记录的进程不会被自动结束。

### 手动启动

```powershell
cd backend
Copy-Item ..\.env.example .env
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
alembic upgrade head
python -m app.seed
uvicorn app.main:app --reload
```

```powershell
cd frontend
Copy-Item .env.example .env
npm install
npm run dev
```

## McDonald's MCP Client

`backend/app/integrations/mcd_mcp/client.py` 通过带 `Authorization: Bearer` 的 Streamable HTTP JSON-RPC 访问 `MCD_MCP_URL`。应用启动和管理员状态页都会执行 `tools/list` 健康检查；连接或 Token 异常只会显示为 Disconnected，不会令 FastAPI 崩溃。

`McpToolAdapter` 使用当前官方普通到店自取 Tool 的精确映射，并从实时 `tools/list` 读取每个 Tool 的 input schema 校验字段：

- `query-nearby-stores`
- `query-meals`
- `query-meal-detail`
- `calculate-price`
- `create-order`
- `query-order`
- `order-list`（仅用于 `UNKNOWN_CREATE_RESULT` 后的人工核对）

普通到店自取固定为 `beType=1`、`orderType=1`；门店查询使用 `searchType=2`，下游不传 `beCode`。每种能力都使用 `McdOrderContext` 和专属 Builder：详情的 `productCode` 只能来自菜单，报价与创建复用同一份冻结 `resolved_mcd_items`。找不到精确 Tool 时返回 `EXPECTED_MCP_TOOL_MISSING`，required/conditional 参数或嵌套 DTO 不兼容时返回 `MCP_TOOL_SCHEMA_CHANGED`，不会猜测其他 Tool 或伪造请求参数。只读 MCP 调用在出现瞬时网络错误时最多按 `MCD_READ_RETRY_ATTEMPTS` 重试；`create-order` 永不重试。

如果配置 `LLM_API_KEY`、`LLM_BASE_URL` 和 `LLM_MODEL`，会使用 OpenAI-compatible LLM 仅解析 `store_query`、`meal_query`、主食/小食/饮料、定制意图和取餐方式。没有 LLM 配置时使用受限的规则解析器。无论哪种解析器，含有 ProductCode、门店 ID 或价格字段的 LLM 输出都会被拒绝。

套餐匹配先对当前 `query-meals` 返回的真实商品名做标准化精确匹配；唯一精确匹配直接选中。其他情况最多召回 `MEAL_MATCH_RECALL_LIMIT`（默认 10）个 MCP 候选给受限 LLM 排序，LLM 只能返回这些候选已有的 `productCode`。仅当置信度达到 `MEAL_AUTO_MATCH_MIN_CONFIDENCE`（默认 0.92）且第一、二名差值达到 `MEAL_AUTO_MATCH_MIN_MARGIN`（默认 0.15）才会自动选择；LLM 不可用、候选不唯一或分数不足时必须由管理员确认。后台会保留并展示 `meal_match` 的方法、置信度和候选来源。

套餐已选定后，`query-meal-detail` 的 `rounds[].choices[]` 会由 round-aware matcher 单独处理：同一客户需求只消费一个符合 `minQuantity/maxQuantity` 的 round 容量，`®`、数量后缀、`汉堡/堡`、`中薯条/中薯` 和杯型前后顺序等展示差异可进行受限标准化；“双层”等语义修饰不会被删除。唯一高置信候选可自动选中；同名商品出现在多个 round、低置信 lexical/LLM 匹配、或必选 round 没有唯一默认项时转入 `NEEDS_CONFIGURATION_CONFIRMATION`，由管理员选择本次 MCP 快照中的 `round_id + product_code`。选项必须属于该 round，前端伪造 code 会被拒绝；确认后会复用已冻结的 meal-detail，不会重新执行菜单套餐匹配。

## Agent 状态与后台使用

状态机：

```text
RECEIVED
→ RESOLVING_STORE → NEEDS_STORE_CONFIRMATION（如有多个候选）
→ RESOLVING_MEAL  → NEEDS_MEAL_CONFIRMATION（如有多个候选）
→ RESOLVING_CONFIGURATION → CALCULATING_PRICE
→ AWAITING_CONFIRMATION / PROFIT_GUARD_BLOCKED
→ CREATING_ORDER → AWAITING_PAYMENT → PAID / FULFILLED
```

在 **Order Agent** 页面输入闲鱼订单号、闲鱼售价（元）与客户需求；可选地选择本地 `ProductVariant` 作为闲鱼 SKU 提示。若不选，Agent 仅使用 `match_hints` 和旧 Variant 名称来匹配本地 SKU，真正的麦当劳 ProductCode 仍必须来自 MCP 菜单。

典型输入：

```text
广州五山店
麦金卡四件套
麦辣鸡腿堡
中薯
中杯可乐
可乐少冰
店内取餐
```

工作台会展示 MCP 联通状态、候选门店/套餐、执行 Trace、实时价格、利润和创建前预览。只有 MCP 已连通、套餐完整满足、合法定制存在、价格已计算且管理员再次点击确认时才会启用建单操作。

## 数据迁移与兼容性

`0002_order_agent` 和 `0003_provider_raw_status` 通过 Alembic 在现有 `BusinessOrder` 上追加 Agent 所需的原始需求、意图、门店/商品解析、报价、MCP 订单、支付链接、Provider 原始状态、Trace 和幂等字段；不删除 SQLite 数据库，也不破坏旧订单。

`SaleProduct` / `ProductVariant` 仍存在。`ProductVariant.match_hints` 现在用于映射闲鱼 SKU 和辅助 Agent 匹配，而不是充当永远有效的麦当劳商品编码。

## API（管理员 JWT）

- `GET /api/admin/mcp/status`：MCP 联通和动态 Tool 列表
- `POST /api/admin/agent/orders`：创建并运行 Agent 订单
- `GET /api/admin/agent/orders` / `/{id}`：读取 Agent 订单（仅管理员）
- `POST /{id}/select-store`、`/{id}/select-meal`：确认 MCP 候选
- `POST /{id}/select-configuration`：确认套餐内部 MCP `round_id + product_code` 候选
- `POST /{id}/override-profit-guard`：明确覆盖利润保护
- `POST /{id}/create`：人工确认后创建未支付订单
- `POST /{id}/query`：支付后查询官方状态与取餐号

公开的 `/api/orders/public/*` 仍是 legacy 客户订单 API；它不暴露 MCP Token、MCP 原始状态或支付链接。

## 测试

```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest -q

cd ..\frontend
npm run build
```

测试使用 `FakeMcDonaldsMCPClient`，无需真实 Token。覆盖意图解析、多候选暂停、LLM 事实注入、定制项校验、价格/利润、利润覆盖、确认闸门、重复建单、create-order 超时不重试、Live 开关、支付链接不进入公开 payload、query-order 状态和取餐号，以及旧 V0.1 状态机安全测试。

## Live McDonald's MCP Test

默认配置：

```env
ALLOW_LIVE_ORDER_CREATION=false
```

`backend/scripts/inspect_mcd_mcp_tools.py` 仅执行 `initialize → notifications/initialized → tools/list`，递归打印 Tool 的 nested `items/properties` schema，并把脱敏 Schema 保存至 `.runtime/mcd-tools-schema.json`。它没有任何 create-order 路径。

`backend/scripts/live_mcd_smoke_test.py` 在 Token 为空、`--read-only` 或创建开关关闭时不会创建真实订单。它不会访问、打开或支付 `payH5Url`。

先检查真实 Schema：

```powershell
cd backend
.\.venv\Scripts\python.exe scripts\inspect_mcd_mcp_tools.py
.\.venv\Scripts\python.exe scripts\inspect_mcd_mcp_tools.py --tool calculate-price
```

然后只读走通门店、菜单、详情、报价：

```powershell
.\.venv\Scripts\python.exe scripts\live_mcd_smoke_test.py --read-only --city "广州市" --store-query "五山" --meal-query "人气超值四件套随心选" --main "麦辣鸡腿堡" --side "中薯" --drink "中杯可乐" --customization "可乐少冰" --expected-benefit MCGOLD --debug-snapshot
```

多个门店或套餐候选时脚本会列出 MCP 返回的名称、地址/价格与 Code，并要求输入序号；绝不会自动选择第一项。也可使用 `--store-code` 或 `--product-code`，但脚本会先验证该 Code 位于本次 MCP 候选中。它会打印 `MEAL DETAIL SUMMARY`，并在 `--debug-snapshot` 时保存脱敏的 `meal-detail-summary.json`。当套餐内部存在歧义，传入经过核验的 `--configuration-selection request_key=round_id:product_code` 可继续只读算价。传入本地 SKU 所需的 `--expected-benefit MCGOLD|BREAKFAST_CARD` 会额外打印脱敏 `BENEFIT EVIDENCE`；它只使用当前 MCP 菜单与报价事实，严格区分已有权益与“随单购”。`--stop-after stores|menu|detail|price` 可安全地停止联调。

`calculate-price` / `create-order` 的 `items` 使用官方嵌套 DTO：每个商品至少为 `productCode` + `quantity`，特调使用 `modification.values[]` 的 `code/key/quantity`，套餐选项使用 `roundList[].round` 与 `comboItemList[].code/quantity`。响应中的 `productName`、`roundCode`、`roundName` 和内部 `customizations` 不会被发送给 MCP。

仅当你同时：

1. 在 `backend/.env` 填入真实 `MCD_MCP_TOKEN`；
2. 显式设置 `ALLOW_LIVE_ORDER_CREATION=true`；
3. 在交互式终端运行脚本；
4. 在预览后准确输入 `CREATE`；

脚本才会创建一笔真实的**未支付**测试订单。单次运行被 `LIVE_TEST_MAX_ORDERS` 硬限制（默认 2；脚本默认请求 1），创建失败或超时也绝不自动重试。

即使将来开启建单，传入 `--read-only` 仍会强制停止在 `calculate-price`。脚本只把 `timestamp`、门店/商品 Code 与名称、计算金额、优惠类型、订单 ID、Provider 状态和 `payment=NOT_ATTEMPTED` 写入 `.runtime/live-mcd-smoke-results.jsonl`；绝不写 Token、Authorization、支付链接或 LLM Key。创建后只调用 `query-order`，并明确输出 `payment: NOT ATTEMPTED`。请在官方麦当劳账号中人工处理未支付测试订单；不要为 Smoke Test 支付。

## 推荐验证顺序

1. `python scripts/diagnose_admin_auth.py`，确认实际使用的是 `backend/.env`、Hash/PASSWORD 来源与 JWT 配置。
2. `python -m pytest -q`。
3. `cd ../frontend && npm run build`。
4. `powershell -ExecutionPolicy Bypass -File .\start.ps1 -Restart`，登录 `/admin/agent`。
5. 配置 Token 后运行 `inspect_mcd_mcp_tools.py`，以真实 Schema 复核 Adapter。
6. 运行带 `--read-only` 的 Smoke Test，并人工确认门店、菜单、套餐结构、合法 customization、权益、价格与 cents 单位。
7. 未来另行明确授权后，才允许移除 `--read-only` 并将 `ALLOW_LIVE_ORDER_CREATION=true`。

## 当前限制

- 本仓库不附带 McDonald's MCP Token；未配置 Token 时状态页会显示 Disconnected，Agent 不会尝试真实菜单或建单。
- 官方 MCP 的实际 Tool 名称、参数与返回结构必须以 `tools/list` 为准。如与 Adapter 当前可识别的 schema 不兼容，系统会停止并提示，而不会猜测。
- 管理员点击“我已完成支付，查询订单”后，后台会每 3 秒查询一次，最多 30 秒；可随时停止，并保留手动刷新。
- 旧 Customer 页仍为 legacy，新的卖家工作台是项目主入口。

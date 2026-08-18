# 麦当劳代下单系统 V0.1

面向小规模人工履约的业务管理 MVP。闲鱼端完成商品选择后，管理员创建一笔绑定精确 `ProductVariant` 的订单；客户只可选择门店和该门店当前允许的免费制作偏好，不能换套餐、改价格或改状态。

> 本项目当前只使用 Manual Provider / 本地测试数据，不包含也不声称拥有真实麦当劳门店、菜单或下单 API。管理员仍须在麦当劳 App 或小程序中人工下单。

## 已实现功能

- `SaleProduct → ProductVariant → BusinessOrder` 核心模型；创建订单即保存商品、售价、预计成本与最大履约成本快照。
- 难以预测的 `public_token` 客户链接；客户提交 API 的严格 Schema 不接收 Variant、价格或状态字段。
- Manual Restaurant Provider 支持定位附近门店与关键词搜索；订单保留选中门店快照。
- Manual Catalog Provider 只在完整 Variant 可履约时放行，绝不自动换商品；支持单选和多选免费定制，服务端重新校验。
- 原子化订单状态机与 `order_events` 事件审计：创建、客户提交、开始履约、完成、取消、退款申请及退款完成。
- JWT 管理员登录、环境变量凭据、bcrypt 密码验证、过期 Token。
- 实际成本超过订单最大成本时，必须进行额外确认；已完成订单退款要求额外人工确认，退款完成再要求人工确认。
- React + Ant Design 客户移动端流程和管理员 PC 后台（订单、商品、精确套餐、Manual Catalog）。

## 项目结构

```text
backend/
  app/
    api/            Customer 与 Admin 路由
    core/           配置、JWT、业务错误
    db/             SQLAlchemy 会话与 Base
    providers/      Restaurant / Catalog / Fulfillment 抽象及 Manual 实现
    services/       订单状态机与业务约束
    models.py       订单、商品、门店、Catalog、审计事件
    seed.py         幂等测试数据脚本
  alembic/          数据库迁移
  tests/            核心安全与状态测试
frontend/
  src/
    pages/          客户订单页、管理员后台
    api/            Axios 客户端
    components/     可复用商品摘要
```

## 安装与启动

需要 Python 3.12+ 与 Node.js 20+。

### 一键启动（Windows）

在项目根目录执行以下命令。首次运行会创建后端虚拟环境、安装依赖、执行迁移并写入种子数据；随后在后台启动前端和后端，日志写入被 Git 忽略的 `.runtime/` 目录。

```powershell
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

需要自动打开管理员后台时：

```powershell
powershell -ExecutionPolicy Bypass -File .\start.ps1 -OpenBrowser
```

后续再次运行会复用依赖和数据库；若端口 `8000` 或 `5173` 已被使用，脚本会保留已有服务而不重复启动。

1. 在 `backend` 目录创建本地环境配置：

```powershell
cd backend
Copy-Item ..\.env.example .env
```

2. 编辑 `backend/.env`。开发默认管理员为 `admin / change-me`，上线前必须改为强密码和长随机 JWT 密钥。

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
alembic upgrade head
python -m app.seed
uvicorn app.main:app --reload
```

3. 新开终端启动前端：

```powershell
cd frontend
Copy-Item .env.example .env
npm install
npm run dev
```

- 客户专属链接格式：`http://localhost:5173/order/{public_token}`
- 管理员后台：`http://localhost:5173/admin`
- 后端健康检查：`http://localhost:8000/health`

生产环境优先配置 `ADMIN_PASSWORD_HASH`，而不是保留原始 `ADMIN_PASSWORD`。可用以下命令生成 hash：

```powershell
python -c "import bcrypt; print(bcrypt.hashpw(b'您的强密码', bcrypt.gensalt()).decode())"
```

`DATABASE_URL` 可切换为 PostgreSQL SQLAlchemy URL；业务代码不使用 SQLite 私有 SQL。部署时还应把 `FRONTEND_URL` 改为实际的 HTTPS 前端地址。浏览器定位通常要求 HTTPS（localhost 除外）。

## 初始测试数据

运行 `python -m app.seed` 会幂等创建：

- 销售商品 `XY_MCGOLD_A`：麦金卡四件套 A，售价 1300 分，预计/最大成本 1200 分。
- 精确套餐 `MCGOLD_A_CHICKEN_FRIES_COKE_M`：麦辣鸡腿堡 + 中薯 + 中杯可乐。
- 测试店 A 和 C 可完整履约；B 缺少“中杯可乐”。
- A 支持正常冰、少冰、去冰；C 支持正常冰、去冰。A 另有一个不展示且不可提交的 `+¥5` 付费测试选项，用于验证安全边界。

## 管理与业务流程

1. 以管理员登录，在“精确套餐”确认客户从闲鱼购买的 Variant。
2. 在“订单管理”填写闲鱼订单号、选择精确套餐，系统生成不可预测的客户链接。
3. 客户打开链接，读取锁定套餐，使用定位或搜索选择门店。
4. 系统检查该门店能否完整履约；不可履约时会显示缺少商品，且不能提交。
5. 客户只从当前门店返回的免费 Customization 中选择后提交，订单进入 `SUBMITTED`。
6. 管理员点击“开始人工下单”，在外部麦当劳 App / 小程序手工履约，随后填写麦当劳订单号、取餐号、实际成本。
7. 客户刷新其专属链接，即可看到 `FULFILLED` 和大号取餐码。

### 如何配置商品与套餐

1. 在“销售商品”创建或启用 `SaleProduct`。
2. 在“精确套餐”创建关联该商品的 `ProductVariant`。主食、小食、饮料、规格均为必填字段；不同饮料或规格必须创建不同 Variant。
3. 修改商品/套餐只影响新订单。历史订单永远显示创建时的 Snapshot。

### 如何配置门店、可售性与定制

在“Manual Catalog”中：

1. 新增门店（`store_code` 必须稳定且唯一）。
2. 为每个门店 + Variant 保存完整套餐的可售关系。若不可售，填写原因和缺少商品；不要以同价商品代替。
3. 新增个性化分组，然后新增选项。`price_delta = 0` 的活动选项才会返回给客户；任意付费选项都会被服务端拒绝。

## 安全边界

- 客户提交只接受 `store_code`、`customizations`、`customer_note`。Pydantic `extra=forbid` 会拒绝手工注入的 `product_variant_id`、价格或状态。
- 服务端从订单读取绑定 Variant，再次检查门店完整可履约性和定制项，而不是相信前端。
- `CREATED → SUBMITTED` 使用带旧状态条件的数据库更新，阻止双击与重试造成的重复提交。
- 所有状态改变集中在 `OrderService`；订单状态修改和审计事件在同一数据库提交中完成。
- 客户不登录；链接仅依赖高熵随机 `public_token`。生产部署请使用 HTTPS，并避免在公开渠道暴露客户链接。

## 测试

在 `backend` 目录运行：

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

测试覆盖：状态机与事件、Variant 不可修改、完整套餐可售性、未知/付费 Customization、防重复提交、成本确认、已完成订单重复完成、退款确认，以及客户 API 拒绝 Variant 注入。

已在本工作区实际执行：

```text
6 passed
npm run build  # 成功
```

还实际通过 HTTP 跑通了：管理员登录 → 创建 `XY202608170001` → 测试店 B 返回不可履约 → 测试店 A 返回正常冰/少冰/去冰 → 选择少冰提交 → 开始处理 → 填写 `MCD123456 / A037 / 1200` → 客户接口返回 `FULFILLED` 与取餐号 `A037`。

## 当前限制与后续扩展

V0.1 没有真实麦当劳菜单、门店或自动下单能力，也没有闲鱼 API、自动退款、账号池、支付自动化或浏览器自动化。履约仍完全由管理员人工完成。

未来接入合规的真实数据源时，实现并替换以下 Provider，不要把第三方请求写进路由或 `OrderService`：

- `backend/app/providers/restaurant.py`：`RestaurantProvider`
- `backend/app/providers/catalog.py`：`CatalogProvider`
- `backend/app/providers/fulfillment.py`：`FulfillmentProvider`

这样既保留现有订单约束、状态机和审计，也不会让外部 API 逻辑侵入业务层。

import { AppstoreOutlined, DatabaseOutlined, DashboardOutlined, LogoutOutlined, PlusOutlined, RobotOutlined, SettingOutlined, ShoppingOutlined, UnorderedListOutlined } from '@ant-design/icons'
import {
  Alert, Button, Card, Col, Drawer, Form, Input, InputNumber, Layout, Menu, Modal, Popconfirm,
  Row, Select, Space, Statistic, Switch, Table, Tag, Typography, message,
} from 'antd'
import { useCallback, useEffect, useState } from 'react'
import { api, errorCode, errorMessage } from '../api/client'
import { LegacyAgentWorkbench } from './AgentWorkbench'
import { ChatWorkbench } from './ChatWorkbench'
import type { AdminCustomizationGroup, AdminOrder, Dashboard, ProductVariant, SaleProduct, Store } from '../types'
import { money } from '../utils/money'
import { statusColors, statusLabels } from '../utils/status'

type Section = 'chat' | 'history' | 'settings' | 'legacy' | 'dashboard' | 'orders' | 'products' | 'variants' | 'catalog'
interface LoginValues { username: string; password: string }
interface CreateOrderValues { xianyu_order_no: string; product_variant_id: number; customer_note?: string }
interface FulfillValues { mcd_order_no: string; pickup_code: string; actual_cost: number; admin_note?: string }
interface ProductValues { code: string; name: string; description?: string; sale_price: number; expected_cost: number; max_fulfillment_cost: number; benefit_type?: string }
interface VariantValues { sale_product_id: number; variant_code: string; display_name: string; main_product_code: string; main_product_name: string; side_product_code: string; side_product_name: string; drink_product_code: string; drink_product_name: string; size_code: string; size_name: string; expected_cost: number; max_fulfillment_cost: number }
interface RestaurantValues { store_code: string; name: string; address: string; latitude: number; longitude: number }
interface AvailabilityValues { store_code: string; variant_id: number; is_available: boolean; unavailable_reason?: string; missing_items?: string }
interface GroupValues { store_code: string; variant_id: number; group_code: string; group_name: string; selection_type: 'single' | 'multiple'; required: boolean }
interface OptionValues { group_id: number; code: string; name: string; price_delta: number }

const { Header, Content, Sider } = Layout

function StatusTag({ status }: { status: AdminOrder['status'] }) {
  return <Tag color={statusColors[status]}>{statusLabels[status]}</Tag>
}

function LoginPanel({ onLogin }: { onLogin: () => void }) {
  const [loading, setLoading] = useState(false)
  const login = async (values: LoginValues) => {
    setLoading(true)
    try {
      const response = await api.post<{ access_token: string }>('/api/admin/login', values)
      localStorage.setItem('admin_access_token', response.data.access_token)
      onLogin()
    } catch (error) {
      message.error(errorMessage(error))
    } finally { setLoading(false) }
  }
  return <main className="login-page"><Card title="麦当劳代下单管理后台" className="login-card">
    <Typography.Paragraph type="secondary">使用环境变量中配置的管理员账号登录。</Typography.Paragraph>
    <Form<LoginValues> layout="vertical" onFinish={login} initialValues={{ username: 'admin' }}>
      <Form.Item name="username" label="用户名" rules={[{ required: true, message: '请输入用户名' }]}><Input autoComplete="username" /></Form.Item>
      <Form.Item name="password" label="密码" rules={[{ required: true, message: '请输入密码' }]}><Input.Password autoComplete="current-password" /></Form.Item>
      <Button type="primary" htmlType="submit" block loading={loading}>登录</Button>
    </Form>
  </Card></main>
}

function DashboardView() {
  const [data, setData] = useState<Dashboard | null>(null)
  const [error, setError] = useState('')
  useEffect(() => { void (async () => { try { setData((await api.get<Dashboard>('/api/admin/dashboard')).data) } catch (cause) { setError(errorMessage(cause)) } })() }, [])
  if (error) return <Alert type="error" showIcon message={error} />
  if (!data) return <Card loading />
  const metrics: [string, number, boolean][] = [
    ['今日业务订单', data.today_agent_orders, false], ['已创建麦当劳订单', data.mcd_orders_created, false], ['已支付/已完成', data.agent_paid_or_fulfilled, false], ['待支付', data.agent_awaiting_payment, false],
    ['今日闲鱼销售额', data.today_xianyu_sales, true], ['今日麦当劳成本', data.today_mcd_cost, true], ['今日 Agent 毛利润', data.today_agent_profit, true],
    ['今日订单', data.today_orders, false], ['今日已完成', data.today_fulfilled, false], ['待客户提交', data.pending_customer, false],
    ['待履约', data.pending_fulfillment, false], ['处理中', data.processing, false], ['退款相关', data.refund_related, false],
    ['今日销售额', data.today_sales, true], ['今日成本', data.today_cost, true], ['今日毛利润', data.today_profit, true], ['累计毛利润', data.total_profit, true],
  ]
  return <Row gutter={[16, 16]}>{metrics.map(([title, value, currency]) => <Col xs={12} md={8} xl={6} key={title}><Card><Statistic title={title} value={currency ? value / 100 : value} precision={currency ? 2 : 0} prefix={currency ? '¥' : undefined} /></Card></Col>)}</Row>
}

function OrdersView() {
  const [orders, setOrders] = useState<AdminOrder[]>([])
  const [variants, setVariants] = useState<ProductVariant[]>([])
  const [selected, setSelected] = useState<AdminOrder | null>(null)
  const [createOpen, setCreateOpen] = useState(false)
  const [fulfillOpen, setFulfillOpen] = useState(false)
  const [loading, setLoading] = useState(false)
  const [createForm] = Form.useForm<CreateOrderValues>()
  const [fulfillForm] = Form.useForm<FulfillValues>()

  const refresh = useCallback(async () => {
    setLoading(true)
    try {
      const [ordersResponse, variantsResponse] = await Promise.all([api.get<AdminOrder[]>('/api/admin/orders'), api.get<ProductVariant[]>('/api/admin/variants')])
      setOrders(ordersResponse.data); setVariants(variantsResponse.data)
    } catch (error) { message.error(errorMessage(error)) } finally { setLoading(false) }
  }, [])
  useEffect(() => { void refresh() }, [refresh])

  const openDetails = async (id: number) => {
    try { setSelected((await api.get<AdminOrder>(`/api/admin/orders/${id}`)).data) } catch (error) { message.error(errorMessage(error)) }
  }
  const createOrder = async (values: CreateOrderValues) => {
    try {
      const created = (await api.post<AdminOrder>('/api/admin/orders', values)).data
      message.success(`订单已创建，客户链接：${created.public_url}`)
      setCreateOpen(false); createForm.resetFields(); await refresh(); void openDetails(created.id)
    } catch (error) { message.error(errorMessage(error)) }
  }
  const start = async () => {
    if (!selected) return
    try { const next = (await api.post<AdminOrder>(`/api/admin/orders/${selected.id}/start`)).data; setSelected(next); await refresh(); message.success('已开始处理') } catch (error) { message.error(errorMessage(error)) }
  }
  const fulfil = async (values: FulfillValues, confirmed = false) => {
    if (!selected) return
    try {
      const next = (await api.post<AdminOrder>(`/api/admin/orders/${selected.id}/fulfill`, { ...values, confirm_cost_exceeded: confirmed })).data
      setSelected(next); setFulfillOpen(false); fulfillForm.resetFields(); await refresh(); message.success('订单已完成')
    } catch (error) {
      if (errorCode(error) === 'FULFILLMENT_COST_EXCEEDED' && !confirmed) {
        Modal.confirm({ title: '成本异常', content: `该商品最大允许履约成本为 ${money(selected.max_fulfillment_cost_snapshot)}，仍要完成吗？`, okText: '确认超成本完成', cancelText: '返回修改', onOk: () => fulfil(values, true) })
      } else message.error(errorMessage(error))
    }
  }
  const cancel = async () => {
    if (!selected) return
    try { setSelected((await api.post<AdminOrder>(`/api/admin/orders/${selected.id}/cancel`)).data); await refresh(); message.success('订单已取消') } catch (error) { message.error(errorMessage(error)) }
  }

  return <><Space className="page-actions"><Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>创建业务订单</Button><Button onClick={() => void refresh()} loading={loading}>刷新</Button></Space>
    <Table rowKey="id" loading={loading} dataSource={orders} scroll={{ x: 960 }} onRow={(record) => ({ onClick: () => void openDetails(record.id) })} columns={[
      { title: '闲鱼订单号', dataIndex: 'xianyu_order_no' }, { title: '套餐', render: (_, item) => item.product_snapshot.display_name },
      { title: '状态', render: (_, item) => <StatusTag status={item.status} /> }, { title: '门店', render: (_, item) => item.store_snapshot?.name || '-' },
      { title: '实际成本', render: (_, item) => item.actual_cost === null ? '-' : money(item.actual_cost) }, { title: '创建时间', dataIndex: 'created_at', render: (value: string) => new Date(value).toLocaleString() },
    ]} />
    <Modal title="创建业务订单" open={createOpen} onCancel={() => setCreateOpen(false)} footer={null} destroyOnClose><Form<CreateOrderValues> form={createForm} layout="vertical" onFinish={createOrder}>
      <Form.Item name="xianyu_order_no" label="闲鱼订单号" rules={[{ required: true, message: '请输入闲鱼订单号' }]}><Input placeholder="XY202608170001" /></Form.Item>
      <Form.Item name="product_variant_id" label="客户已购买的精确套餐" rules={[{ required: true, message: '请选择套餐' }]}><Select options={variants.filter((item) => item.is_active).map((item) => ({ value: item.id, label: `${item.variant_code} · ${item.display_name}` }))} /></Form.Item>
      <Form.Item name="customer_note" label="客户备注"><Input.TextArea rows={3} /></Form.Item><Button type="primary" htmlType="submit">生成客户专属链接</Button>
    </Form></Modal>
    <Drawer title="订单详情" width={560} open={selected !== null} onClose={() => setSelected(null)}>
      {selected && <Space direction="vertical" className="full-width" size="middle"><Card size="small"><Typography.Text strong>{selected.product_snapshot.sale_product_name}</Typography.Text><br />{selected.product_snapshot.display_name}<br /><StatusTag status={selected.status} /></Card>
        <Card size="small"><Typography.Text>客户链接</Typography.Text><Typography.Paragraph copyable={{ text: selected.public_url }} className="url-text">{selected.public_url}</Typography.Paragraph><Typography.Text>门店：{selected.store_snapshot?.name || '尚未选择'}</Typography.Text></Card>
        {selected.status === 'SUBMITTED' && <Button type="primary" icon={<ShoppingOutlined />} onClick={() => void start()}>开始人工下单</Button>}
        {selected.status === 'PROCESSING' && <Button type="primary" onClick={() => setFulfillOpen(true)}>填写取餐信息并完成</Button>}
        {(selected.status === 'CREATED' || selected.status === 'SUBMITTED') && <Popconfirm title="确定取消该订单吗？" onConfirm={() => void cancel()}><Button danger>取消订单</Button></Popconfirm>}
        {selected.events && <Card title="订单事件" size="small">{selected.events.map((event) => <Typography.Paragraph key={event.id}><strong>{event.event_type}</strong> · {event.message}<br /><Typography.Text type="secondary">{new Date(event.created_at).toLocaleString()}</Typography.Text></Typography.Paragraph>)}</Card>}
      </Space>}
    </Drawer>
    <Modal title="完成订单" open={fulfillOpen} onCancel={() => setFulfillOpen(false)} footer={null} destroyOnClose><Form<FulfillValues> form={fulfillForm} layout="vertical" onFinish={(values) => void fulfil(values)}>
      <Form.Item name="mcd_order_no" label="麦当劳订单号" rules={[{ required: true }]}><Input /></Form.Item><Form.Item name="pickup_code" label="取餐号" rules={[{ required: true }]}><Input /></Form.Item><Form.Item name="actual_cost" label="实际成本（分）" rules={[{ required: true }]}><InputNumber min={0} precision={0} className="full-width" /></Form.Item><Form.Item name="admin_note" label="管理员备注"><Input.TextArea /></Form.Item><Button type="primary" htmlType="submit">完成订单</Button>
    </Form></Modal>
  </>
}

function ProductsView() {
  const [items, setItems] = useState<SaleProduct[]>([]); const [open, setOpen] = useState(false); const [form] = Form.useForm<ProductValues>()
  const refresh = useCallback(async () => { try { setItems((await api.get<SaleProduct[]>('/api/admin/products')).data) } catch (error) { message.error(errorMessage(error)) } }, [])
  useEffect(() => { void refresh() }, [refresh])
  const submit = async (values: ProductValues) => { try { await api.post('/api/admin/products', values); setOpen(false); form.resetFields(); await refresh(); message.success('商品已创建') } catch (error) { message.error(errorMessage(error)) } }
  const toggle = async (item: SaleProduct) => { try { await api.patch(`/api/admin/products/${item.id}`, { is_active: !item.is_active }); await refresh() } catch (error) { message.error(errorMessage(error)) } }
  return <><Space className="page-actions"><Button type="primary" icon={<PlusOutlined />} onClick={() => setOpen(true)}>新建销售商品</Button></Space><Table rowKey="id" dataSource={items} scroll={{ x: 840 }} columns={[
    { title: '编码', dataIndex: 'code' }, { title: '商品', dataIndex: 'name' }, { title: '售价', render: (_, item) => money(item.sale_price) }, { title: '最大成本', render: (_, item) => money(item.max_fulfillment_cost) }, { title: '状态', render: (_, item) => item.is_active ? <Tag color="green">启用</Tag> : <Tag>停用</Tag> }, { title: '操作', render: (_, item) => <Button size="small" onClick={() => void toggle(item)}>{item.is_active ? '停用' : '启用'}</Button> },
  ]} /><Modal title="新建销售商品" open={open} onCancel={() => setOpen(false)} footer={null}><ProductForm form={form} onFinish={submit} /></Modal></>
}

function ProductForm({ form, onFinish }: { form: ReturnType<typeof Form.useForm<ProductValues>>[0]; onFinish: (values: ProductValues) => void }) {
  return <Form<ProductValues> form={form} layout="vertical" onFinish={onFinish}><Form.Item name="code" label="商品编码" rules={[{ required: true }]}><Input /></Form.Item><Form.Item name="name" label="商品名称" rules={[{ required: true }]}><Input /></Form.Item><Form.Item name="description" label="说明"><Input.TextArea /></Form.Item><Row gutter={8}><Col span={8}><Form.Item name="sale_price" label="售价（分）" rules={[{ required: true }]}><InputNumber min={0} className="full-width" /></Form.Item></Col><Col span={8}><Form.Item name="expected_cost" label="预计成本（分）" rules={[{ required: true }]}><InputNumber min={0} className="full-width" /></Form.Item></Col><Col span={8}><Form.Item name="max_fulfillment_cost" label="最大成本（分）" rules={[{ required: true }]}><InputNumber min={0} className="full-width" /></Form.Item></Col></Row><Form.Item name="benefit_type" label="权益类型"><Input /></Form.Item><Button type="primary" htmlType="submit">保存</Button></Form>
}

function VariantsView() {
  const [items, setItems] = useState<ProductVariant[]>([]); const [products, setProducts] = useState<SaleProduct[]>([]); const [open, setOpen] = useState(false); const [form] = Form.useForm<VariantValues>()
  const refresh = useCallback(async () => { try { const [variants, saleProducts] = await Promise.all([api.get<ProductVariant[]>('/api/admin/variants'), api.get<SaleProduct[]>('/api/admin/products')]); setItems(variants.data); setProducts(saleProducts.data) } catch (error) { message.error(errorMessage(error)) } }, [])
  useEffect(() => { void refresh() }, [refresh])
  const submit = async (values: VariantValues) => { try { await api.post('/api/admin/variants', values); setOpen(false); form.resetFields(); await refresh(); message.success('套餐已创建') } catch (error) { message.error(errorMessage(error)) } }
  const toggle = async (item: ProductVariant) => { try { await api.patch(`/api/admin/variants/${item.id}`, { is_active: !item.is_active }); await refresh() } catch (error) { message.error(errorMessage(error)) } }
  return <><Space className="page-actions"><Button type="primary" icon={<PlusOutlined />} onClick={() => setOpen(true)}>新建精确套餐</Button></Space><Table rowKey="id" dataSource={items} scroll={{ x: 1000 }} columns={[
    { title: '套餐编码', dataIndex: 'variant_code' }, { title: '套餐内容', dataIndex: 'display_name' }, { title: '所属商品 ID', dataIndex: 'sale_product_id' }, { title: '最大成本', render: (_, item) => money(item.max_fulfillment_cost) }, { title: '状态', render: (_, item) => item.is_active ? <Tag color="green">启用</Tag> : <Tag>停用</Tag> }, { title: '操作', render: (_, item) => <Button size="small" onClick={() => void toggle(item)}>{item.is_active ? '停用' : '启用'}</Button> },
  ]} /><Modal title="新建精确套餐" width={760} open={open} onCancel={() => setOpen(false)} footer={null}><VariantForm form={form} products={products} onFinish={submit} /></Modal></>
}

function VariantForm({ form, products, onFinish }: { form: ReturnType<typeof Form.useForm<VariantValues>>[0]; products: SaleProduct[]; onFinish: (values: VariantValues) => void }) {
  return <Form<VariantValues> form={form} layout="vertical" onFinish={onFinish}><Row gutter={8}><Col span={12}><Form.Item name="sale_product_id" label="所属销售商品" rules={[{ required: true }]}><Select options={products.map((item) => ({ value: item.id, label: item.name }))} /></Form.Item></Col><Col span={12}><Form.Item name="variant_code" label="套餐编码" rules={[{ required: true }]}><Input /></Form.Item></Col></Row><Form.Item name="display_name" label="展示名称" rules={[{ required: true }]}><Input /></Form.Item><Row gutter={8}>{[['main_product_code', '主食编码'], ['main_product_name', '主食名称'], ['side_product_code', '小食编码'], ['side_product_name', '小食名称'], ['drink_product_code', '饮料编码'], ['drink_product_name', '饮料名称'], ['size_code', '规格编码'], ['size_name', '规格名称']].map(([name, label]) => <Col span={12} key={name}><Form.Item name={name} label={label} rules={[{ required: true }]}><Input /></Form.Item></Col>)}</Row><Row gutter={8}><Col span={12}><Form.Item name="expected_cost" label="预计成本（分）" rules={[{ required: true }]}><InputNumber min={0} className="full-width" /></Form.Item></Col><Col span={12}><Form.Item name="max_fulfillment_cost" label="最大履约成本（分）" rules={[{ required: true }]}><InputNumber min={0} className="full-width" /></Form.Item></Col></Row><Button type="primary" htmlType="submit">保存</Button></Form>
}

function CatalogView() {
  const [stores, setStores] = useState<Store[]>([]); const [variants, setVariants] = useState<ProductVariant[]>([]); const [groups, setGroups] = useState<AdminCustomizationGroup[]>([])
  const [restaurantForm] = Form.useForm<RestaurantValues>(); const [availabilityForm] = Form.useForm<AvailabilityValues>(); const [groupForm] = Form.useForm<GroupValues>(); const [optionForm] = Form.useForm<OptionValues>()
  const refresh = useCallback(async () => { try { const [restaurants, productVariants, customGroups] = await Promise.all([api.get<Store[]>('/api/admin/catalog/restaurants'), api.get<ProductVariant[]>('/api/admin/variants'), api.get<AdminCustomizationGroup[]>('/api/admin/catalog/customization-groups')]); setStores(restaurants.data); setVariants(productVariants.data); setGroups(customGroups.data) } catch (error) { message.error(errorMessage(error)) } }, [])
  useEffect(() => { void refresh() }, [refresh])
  const makeSubmit = <T,>(url: string, after: () => void) => async (values: T) => { try { await api.post(url, values); message.success('已保存'); after(); await refresh() } catch (error) { message.error(errorMessage(error)) } }
  const upsertAvailability = async (values: AvailabilityValues) => { try { const { store_code, missing_items, ...payload } = values; await api.put(`/api/admin/catalog/restaurants/${store_code}/availability`, { ...payload, missing_items: missing_items ? missing_items.split(/[，,]/).map((item) => item.trim()).filter(Boolean) : [] }); availabilityForm.resetFields(); message.success('可售关系已保存'); await refresh() } catch (error) { message.error(errorMessage(error)) } }
  return <Space direction="vertical" size="large" className="full-width"><Card title="门店"><Form<RestaurantValues> form={restaurantForm} layout="inline" onFinish={makeSubmit('/api/admin/catalog/restaurants', () => restaurantForm.resetFields())}><Form.Item name="store_code" rules={[{ required: true }]}><Input placeholder="门店编码" /></Form.Item><Form.Item name="name" rules={[{ required: true }]}><Input placeholder="门店名称" /></Form.Item><Form.Item name="address" rules={[{ required: true }]}><Input placeholder="地址" /></Form.Item><Form.Item name="latitude" rules={[{ required: true }]}><InputNumber placeholder="纬度" /></Form.Item><Form.Item name="longitude" rules={[{ required: true }]}><InputNumber placeholder="经度" /></Form.Item><Button type="primary" htmlType="submit">新增门店</Button></Form><Table rowKey="store_code" size="small" dataSource={stores} pagination={false} scroll={{ x: 760 }} columns={[{ title: '编码', dataIndex: 'store_code' }, { title: '名称', dataIndex: 'name' }, { title: '地址', dataIndex: 'address' }, { title: '营业', render: (_, item) => item.is_open ? <Tag color="green">营业中</Tag> : <Tag>暂停</Tag> }]} /></Card>
    <Card title="完整套餐可售关系"><Typography.Paragraph type="secondary">必须把整个 Variant 配置为可售；不可售时填写缺少商品，系统不会自动替换。</Typography.Paragraph><Form<AvailabilityValues> form={availabilityForm} layout="inline" onFinish={upsertAvailability} initialValues={{ is_available: true }}><Form.Item name="store_code" rules={[{ required: true }]}><Select placeholder="选择门店" className="catalog-select" options={stores.map((item) => ({ value: item.store_code, label: item.name }))} /></Form.Item><Form.Item name="variant_id" rules={[{ required: true }]}><Select placeholder="选择精确套餐" className="catalog-select" options={variants.map((item) => ({ value: item.id, label: item.display_name }))} /></Form.Item><Form.Item name="is_available" valuePropName="checked"><Switch checkedChildren="可售" unCheckedChildren="不可售" /></Form.Item><Form.Item name="unavailable_reason"><Input placeholder="不可售原因" /></Form.Item><Form.Item name="missing_items"><Input placeholder="缺少商品，用逗号分隔" /></Form.Item><Button type="primary" htmlType="submit">保存关系</Button></Form></Card>
    <Card title="免费个性化配置"><Form<GroupValues> form={groupForm} layout="inline" onFinish={makeSubmit('/api/admin/catalog/customization-groups', () => groupForm.resetFields())} initialValues={{ selection_type: 'single', required: false }}><Form.Item name="store_code" rules={[{ required: true }]}><Select placeholder="门店" className="catalog-select" options={stores.map((item) => ({ value: item.store_code, label: item.name }))} /></Form.Item><Form.Item name="variant_id" rules={[{ required: true }]}><Select placeholder="套餐" className="catalog-select" options={variants.map((item) => ({ value: item.id, label: item.display_name }))} /></Form.Item><Form.Item name="group_code" rules={[{ required: true }]}><Input placeholder="分组编码" /></Form.Item><Form.Item name="group_name" rules={[{ required: true }]}><Input placeholder="分组名称" /></Form.Item><Form.Item name="selection_type"><Select options={[{ value: 'single', label: '单选' }, { value: 'multiple', label: '多选' }]} /></Form.Item><Form.Item name="required" valuePropName="checked"><Switch checkedChildren="必选" unCheckedChildren="可选" /></Form.Item><Button type="primary" htmlType="submit">新增分组</Button></Form><Table rowKey="id" size="small" dataSource={groups} pagination={false} scroll={{ x: 760 }} columns={[{ title: '门店', dataIndex: 'store_code' }, { title: '套餐 ID', dataIndex: 'variant_id' }, { title: '分组', dataIndex: 'group_name' }, { title: '选项', render: (_, group) => group.options.map((option) => option.name).join('、') || '-' }]} /><Typography.Title level={5}>添加选项</Typography.Title><Form<OptionValues> form={optionForm} layout="inline" onFinish={async (values) => { const { group_id, ...payload } = values; await makeSubmit(`/api/admin/catalog/customization-groups/${group_id}/options`, () => optionForm.resetFields())(payload) }} initialValues={{ price_delta: 0 }}><Form.Item name="group_id" rules={[{ required: true }]}><Select placeholder="选择分组" className="catalog-select" options={groups.map((item) => ({ value: item.id, label: `${item.store_code} · ${item.group_name}` }))} /></Form.Item><Form.Item name="code" rules={[{ required: true }]}><Input placeholder="选项编码" /></Form.Item><Form.Item name="name" rules={[{ required: true }]}><Input placeholder="选项名称" /></Form.Item><Form.Item name="price_delta"><InputNumber min={0} placeholder="加价（分）" /></Form.Item><Button type="primary" htmlType="submit">新增选项</Button></Form></Card>
  </Space>
}

export function AdminPage() {
  const [authenticated, setAuthenticated] = useState(Boolean(localStorage.getItem('admin_access_token')))
  const [section, setSection] = useState<Section>('chat')
  const logout = () => { localStorage.removeItem('admin_access_token'); setAuthenticated(false) }
  if (!authenticated) return <LoginPanel onLogin={() => setAuthenticated(true)} />
  const content = {
    chat: <ChatWorkbench initialSection="chat" />, history: <ChatWorkbench initialSection="history" />, settings: <ChatWorkbench initialSection="settings" />, legacy: <LegacyAgentWorkbench />,
    dashboard: <DashboardView />, orders: <OrdersView />, products: <ProductsView />, variants: <VariantsView />, catalog: <CatalogView />,
  }[section]
  return <Layout className="admin-layout"><Sider breakpoint="lg" collapsedWidth="0"><div className="admin-brand">代下单管理</div><Menu theme="dark" mode="inline" selectedKeys={[section]} onClick={(event) => setSection(event.key as Section)} items={[
    { key: 'chat', icon: <RobotOutlined />, label: '对话下单' }, { key: 'history', icon: <UnorderedListOutlined />, label: '订单历史' }, { key: 'settings', icon: <SettingOutlined />, label: '设置' },
    { type: 'divider' }, { key: 'legacy', icon: <RobotOutlined />, label: 'Legacy Agent' }, { key: 'dashboard', icon: <DashboardOutlined />, label: '概览' },
    { key: 'orders', icon: <UnorderedListOutlined />, label: '订单管理' }, { key: 'products', icon: <AppstoreOutlined />, label: '销售商品' }, { key: 'variants', icon: <ShoppingOutlined />, label: '精确套餐' }, { key: 'catalog', icon: <DatabaseOutlined />, label: 'Manual Catalog' },
  ]} /></Sider><Layout><Header className="admin-header"><Typography.Text strong>{({ chat: '对话下单', history: '订单历史', settings: '设置', legacy: 'Legacy Agent', dashboard: '概览', orders: '订单管理', products: '销售商品', variants: '精确套餐', catalog: 'Manual Catalog' })[section]}</Typography.Text><Button type="text" icon={<LogoutOutlined />} onClick={logout}>退出</Button></Header><Content className="admin-content">{content}</Content></Layout></Layout>
}

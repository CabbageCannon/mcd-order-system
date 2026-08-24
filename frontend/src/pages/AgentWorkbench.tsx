import { CopyOutlined, ExclamationCircleOutlined, LinkOutlined, ReloadOutlined, RobotOutlined } from '@ant-design/icons'
import { Alert, Button, Card, Col, Descriptions, Form, Input, InputNumber, Modal, Row, Select, Skeleton, Space, Statistic, Tag, Timeline, Typography, message } from 'antd'
import { useCallback, useEffect, useState } from 'react'
import { api, errorMessage } from '../api/client'
import type { AgentOrder, AgentStatus, McpStatus, ProductVariant } from '../types'
import { money } from '../utils/money'

interface AgentInputValues { xianyu_order_no: string; sale_price_yuan: number; raw_customer_request: string; product_variant_id?: number }

const agentLabel: Record<AgentStatus, string> = {
  LEGACY: '旧订单', RECEIVED: '已接收', RESOLVING_STORE: '查询门店', NEEDS_STORE_CONFIRMATION: '待确认门店', RESOLVING_MEAL: '查询菜单', NEEDS_MEAL_CONFIRMATION: '待确认套餐', RESOLVING_CONFIGURATION: '校验配置', NEEDS_CONFIGURATION_CONFIRMATION: '待确认套餐内部配置', CALCULATING_PRICE: '计算价格', AWAITING_CONFIRMATION: '待创建确认', PROFIT_GUARD_BLOCKED: '利润保护已阻止', CREATING_ORDER: '正在创建订单', UNKNOWN_CREATE_RESULT: '创建结果未知', PAYMENT_REVIEW_REQUIRED: '支付前需人工复核', AWAITING_PAYMENT: '等待人工支付', PAID: '已支付', PREPARING: '备餐中', FULFILLED: '可取餐', ERROR: '处理失败',
}

const agentColor: Record<AgentStatus, string> = {
  LEGACY: 'default', RECEIVED: 'blue', RESOLVING_STORE: 'processing', NEEDS_STORE_CONFIRMATION: 'orange', RESOLVING_MEAL: 'processing', NEEDS_MEAL_CONFIRMATION: 'orange', RESOLVING_CONFIGURATION: 'processing', NEEDS_CONFIGURATION_CONFIRMATION: 'orange', CALCULATING_PRICE: 'processing', AWAITING_CONFIRMATION: 'blue', PROFIT_GUARD_BLOCKED: 'red', CREATING_ORDER: 'processing', UNKNOWN_CREATE_RESULT: 'red', PAYMENT_REVIEW_REQUIRED: 'red', AWAITING_PAYMENT: 'gold', PAID: 'blue', PREPARING: 'blue', FULFILLED: 'green', ERROR: 'red',
}

function storeCandidateCode(candidate: Record<string, unknown>): string {
  for (const key of ['storeCode', 'store_code', 'storeId', 'store_id', 'restaurantId']) {
    const value = candidate[key]
    if (typeof value === 'string' || typeof value === 'number') return String(value)
  }
  return ''
}

function mealCandidateCode(candidate: Record<string, unknown>): string {
  for (const key of ['productCode', 'product_code', 'comboCode', 'combo_code', 'itemCode', 'item_code', 'code', 'skuCode', 'sku_code']) {
    const value = candidate[key]
    if (typeof value === 'string' || typeof value === 'number') return String(value)
  }
  return ''
}

function candidateName(candidate: Record<string, unknown>): string {
  for (const key of ['storeName', 'store_name', 'productName', 'product_name', 'displayName', 'display_name', 'itemName', 'item_name', 'name', 'title']) {
    const value = candidate[key]
    if (typeof value === 'string') return value
  }
  return storeCandidateCode(candidate) || mealCandidateCode(candidate)
}

function candidates(source: Record<string, unknown> | null, key: string): Record<string, unknown>[] {
  const value = source?.[key]
  return Array.isArray(value) ? value.filter((item): item is Record<string, unknown> => typeof item === 'object' && item !== null) : []
}

export function LegacyAgentWorkbench() {
  const [form] = Form.useForm<AgentInputValues>()
  const [mcp, setMcp] = useState<McpStatus | null>(null)
  const [variants, setVariants] = useState<ProductVariant[]>([])
  const [orders, setOrders] = useState<AgentOrder[]>([])
  const [active, setActive] = useState<AgentOrder | null>(null)
  const [loading, setLoading] = useState(true)
  const [working, setWorking] = useState(false)
  const [polling, setPolling] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [configurationSelections, setConfigurationSelections] = useState<Record<string, { round_id: string; product_code: string }>>({})
  const [recoveryOrders, setRecoveryOrders] = useState<Record<string, unknown>[]>([])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const [mcpResponse, variantsResponse, ordersResponse] = await Promise.all([
        api.get<McpStatus>('/api/admin/mcp/status'), api.get<ProductVariant[]>('/api/admin/variants'), api.get<AgentOrder[]>('/api/admin/agent/orders'),
      ])
      setMcp(mcpResponse.data); setVariants(variantsResponse.data); setOrders(ordersResponse.data)
      const selectedId = active?.id ?? ordersResponse.data[0]?.id
      if (selectedId) {
        const detail = await api.get<AgentOrder>(`/api/admin/agent/orders/${selectedId}`)
        setActive(detail.data)
        setOrders((current) => [detail.data, ...current.filter((item) => item.id !== detail.data.id)])
      } else setActive(null)
      setError(null)
    } catch (cause) { setError(errorMessage(cause)) } finally { setLoading(false) }
  }, [])

  useEffect(() => { void load() }, [load])

  const updateActive = (order: AgentOrder) => {
    setActive(order)
    setOrders((current) => [order, ...current.filter((item) => item.id !== order.id)])
  }

  const refreshMcp = async () => {
    setWorking(true)
    try { setMcp((await api.post<McpStatus>('/api/admin/mcp/refresh')).data); setError(null) } catch (cause) { setError(errorMessage(cause)) } finally { setWorking(false) }
  }

  const create = async (values: AgentInputValues) => {
    setWorking(true)
    try {
      const response = await api.post<AgentOrder>('/api/admin/agent/orders', { xianyu_order_no: values.xianyu_order_no, xianyu_sale_price: Math.round(values.sale_price_yuan * 100), raw_customer_request: values.raw_customer_request, product_variant_id: values.product_variant_id })
      updateActive(response.data); form.resetFields(); message.success('Agent 已完成本轮处理。')
    } catch (cause) { setError(errorMessage(cause)) } finally { setWorking(false) }
  }

  const action = async (path: string, body?: Record<string, unknown>) => {
    if (!active) return
    const orderId = active.id
    setWorking(true)
    try {
      updateActive((await api.post<AgentOrder>(`/api/admin/agent/orders/${orderId}/${path}`, body)).data)
      setError(null)
    } catch (cause) {
      setError(errorMessage(cause))
      // An action can have persisted a state transition before a later
      // validation failure. Reconcile only this local order snapshot; this
      // does not trigger any MCP request or page-wide refresh.
      try { updateActive((await api.get<AgentOrder>(`/api/admin/agent/orders/${orderId}`)).data) } catch { /* keep the original action error */ }
    } finally { setWorking(false) }
  }

  useEffect(() => { setConfigurationSelections({}); setRecoveryOrders([]) }, [active?.id, active?.agent_status])

  useEffect(() => {
    if (!polling || !active || active.agent_status !== 'AWAITING_PAYMENT') return
    let stopped = false
    let attempts = 0
    const timer = window.setInterval(async () => {
      attempts += 1
      if (attempts > 10) { window.clearInterval(timer); setPolling(false); return }
      try {
        const response = await api.post<AgentOrder>(`/api/admin/agent/orders/${active.id}/query`)
        if (stopped) return
        updateActive(response.data)
        if (response.data.agent_status !== 'AWAITING_PAYMENT') setPolling(false)
      } catch (cause) {
        if (!stopped) { setError(errorMessage(cause)); setPolling(false) }
      }
    }, 3000)
    return () => { stopped = true; window.clearInterval(timer) }
  }, [polling, active?.id, active?.agent_status])

  const openCreateConfirm = () => Modal.confirm({
    title: '确认创建麦当劳订单',
    icon: <ExclamationCircleOutlined />, content: '系统将调用官方 MCP 创建真实的未支付订单。不会执行支付操作；支付必须由你本人在麦当劳页面完成。',
    okText: '确认创建未支付订单', cancelText: '返回检查', onOk: () => action('create', { confirm_create_order: true }),
  })
  const openProfitOverride = () => Modal.confirm({ title: '覆盖利润保护', content: '当前订单低于最小利润阈值。继续后仍需再次确认创建订单。', okText: '强制继续', cancelText: '取消', onOk: () => action('override-profit-guard', { confirm_profit_guard_override: true }) })
  const copyPickup = async () => { if (active?.pickup_code) { await navigator.clipboard.writeText(active.pickup_code); message.success('取餐号已复制') } }
  const openPayment = () => { if (active?.mcd_pay_url) window.open(active.mcd_pay_url, '_blank', 'noopener,noreferrer') }
  const recoverUnknownCreate = async () => {
    if (!active) return
    setWorking(true)
    try {
      const response = await api.get<{ orders: Record<string, unknown>[] }>(`/api/admin/agent/orders/${active.id}/recent-provider-orders`)
      setRecoveryOrders(Array.isArray(response.data.orders) ? response.data.orders : [])
      setError(null)
    } catch (cause) { setError(errorMessage(cause)) } finally { setWorking(false) }
  }

  const storeCandidates = candidates(active?.resolved_store || null, 'candidates')
  const mealCandidates = candidates(active?.resolved_items || null, 'meal_candidates')
  const configurationCandidates = candidates(active?.resolved_items || null, 'configuration_candidates')
  const mealMatch = (active?.resolved_items?.meal_match && typeof active.resolved_items.meal_match === 'object') ? active.resolved_items.meal_match as Record<string, unknown> : null
  const mealMatchMethod = typeof mealMatch?.method === 'string' ? mealMatch.method : null
  const mealMatchConfidence = typeof mealMatch?.confidence === 'number' ? mealMatch.confidence : null
  const benefitEvidence = (active?.resolved_items?.benefit_evidence && typeof active.resolved_items.benefit_evidence === 'object') ? active.resolved_items.benefit_evidence as Record<string, unknown> : null
  const benefitStatus = typeof benefitEvidence?.status === 'string' ? benefitEvidence.status : null
  const benefitExpected = typeof benefitEvidence?.expected === 'string' ? benefitEvidence.expected : null
  const menuDiscountType = typeof benefitEvidence?.menu_discount_type === 'string' ? benefitEvidence.menu_discount_type : null
  const benefitSource = typeof benefitEvidence?.source === 'string' ? benefitEvidence.source : null
  const createdEvidence = (active?.price_quote?.created_order_evidence && typeof active.price_quote.created_order_evidence === 'object') ? active.price_quote.created_order_evidence as Record<string, unknown> : null
  const createdRealTotal = typeof createdEvidence?.real_total_amount_cents === 'number' ? createdEvidence.real_total_amount_cents : null
  const createdDiscount = typeof createdEvidence?.discount_amount_cents === 'number' ? createdEvidence.discount_amount_cents : null
  const profitNegative = (active?.expected_profit || 0) < 0

  return <Space direction="vertical" size="large" className="full-width">
    {error && <Alert type="error" showIcon closable message={error} onClose={() => setError(null)} />}
    <Card title={<Space><RobotOutlined />McDonald's MCP</Space>} extra={<Button icon={<ReloadOutlined />} loading={working} onClick={() => void refreshMcp()}>重新检测 MCP</Button>}>
      {loading && !mcp ? <Skeleton active paragraph={{ rows: 1 }} /> : <Space direction="vertical"><Typography.Text><Tag color={mcp?.connected ? 'green' : 'red'}>{mcp?.connected ? 'Connected' : 'Disconnected'}</Tag>{mcp?.connected ? `已发现 ${mcp.tools.length} 个 MCP Tool` : mcp?.error || '未配置 MCP 连接'}</Typography.Text>{mcp?.connected && <Typography.Text type="secondary" className="tool-list">{mcp.tools.map((tool) => tool.name).join(' · ')}</Typography.Text>}</Space>}
    </Card>
    <Row gutter={[16, 16]}>
      <Col xs={24} lg={10}><Card title="订单输入"><Typography.Paragraph type="secondary">只输入闲鱼订单和客户需求。套餐、配置、价格和 ProductCode 都必须由 MCP 当前数据确认。</Typography.Paragraph><Form<AgentInputValues> form={form} layout="vertical" onFinish={create} initialValues={{ raw_customer_request: '广州五山店\n麦金卡四件套\n麦辣鸡腿堡\n中薯\n中杯可乐\n可乐少冰\n店内取餐' }}>
        <Form.Item name="xianyu_order_no" label="闲鱼订单号" rules={[{ required: true, message: '请输入闲鱼订单号' }]}><Input placeholder="XY202608180001" /></Form.Item>
        <Form.Item name="sale_price_yuan" label="闲鱼售价（元）" rules={[{ required: true, message: '请输入闲鱼售价' }]}><InputNumber min={0} precision={2} className="full-width" placeholder="13.00" /></Form.Item>
        <Form.Item name="product_variant_id" label="闲鱼 SKU（可选，能消除本地匹配歧义）"><Select allowClear placeholder="让 Agent 根据 match hints 匹配" options={variants.filter((item) => item.is_active).map((item) => ({ value: item.id, label: `${item.variant_code} · ${item.display_name}` }))} /></Form.Item>
        <Form.Item name="raw_customer_request" label="客户需求" rules={[{ required: true, message: '请输入客户需求' }]}><Input.TextArea rows={10} /></Form.Item>
        <Button type="primary" htmlType="submit" icon={<RobotOutlined />} loading={working} disabled={!mcp?.connected} block>让 Agent 处理</Button>
      </Form></Card></Col>
      <Col xs={24} lg={14}><Card title="Agent 执行结果" extra={<Space>{active && <Tag color={agentColor[active.agent_status]}>{agentLabel[active.agent_status]}</Tag>}<Select aria-label="选择 Agent 订单" value={active?.id} className="agent-order-select" placeholder="最近订单" onChange={(orderId: number) => { void api.get<AgentOrder>(`/api/admin/agent/orders/${orderId}`).then((response) => updateActive(response.data)).catch((cause) => setError(errorMessage(cause))) }} options={orders.map((order) => ({ value: order.id, label: `${order.xianyu_order_no} · ${agentLabel[order.agent_status]}` }))} /></Space>}>
        {loading && !active ? <Skeleton active paragraph={{ rows: 8 }} /> : !active ? <Alert type="info" showIcon message="输入订单后，Agent 会在这里展示每一步真实 MCP 执行结果。" /> : <Space direction="vertical" size="middle" className="full-width">
          <Descriptions column={{ xs: 1, sm: 2 }} size="small"><Descriptions.Item label="闲鱼订单">{active.xianyu_order_no}</Descriptions.Item><Descriptions.Item label="匹配 SKU">{active.product_snapshot.display_name}</Descriptions.Item><Descriptions.Item label="门店">{candidateName((active.resolved_store?.selected as Record<string, unknown>) || {}) || '待确认'}</Descriptions.Item><Descriptions.Item label="套餐">{candidateName((active.resolved_items?.selected_meal as Record<string, unknown>) || {}) || '待确认'}</Descriptions.Item>{mealMatchMethod && <Descriptions.Item label="套餐匹配"><Tag color={mealMatchMethod === 'EXACT' ? 'green' : mealMatchMethod === 'LLM' ? 'blue' : 'orange'}>{mealMatchMethod === 'EXACT' ? 'Exact match' : mealMatchMethod === 'LLM' ? `Auto/LLM ${mealMatchConfidence !== null ? Math.round(mealMatchConfidence * 100) + '%' : ''}` : '需要人工确认'}</Tag></Descriptions.Item>}{benefitEvidence && <><Descriptions.Item label="权益要求">{benefitExpected || '无'}</Descriptions.Item><Descriptions.Item label="MCP 菜单优惠">{menuDiscountType || '未返回'}</Descriptions.Item><Descriptions.Item label="权益验证"><Tag color={benefitStatus === 'CONFIRMED' ? 'green' : benefitStatus === 'UNKNOWN' ? 'orange' : benefitStatus === 'NOT_REQUIRED' ? 'default' : 'red'}>{benefitStatus === 'CONFIRMED' ? `已确认${benefitSource ? ` · ${benefitSource}` : ''}` : benefitStatus === 'UNKNOWN' ? '无法确认' : benefitStatus === 'NOT_REQUIRED' ? '不要求权益' : '未应用'}</Tag></Descriptions.Item></>}</Descriptions>
          {active.agent_status === 'NEEDS_STORE_CONFIRMATION' && <Card size="small" title="请选择门店"><Space wrap>{storeCandidates.map((item) => <Button key={storeCandidateCode(item)} loading={working} onClick={() => void action('select-store', { candidate_id: storeCandidateCode(item) })}>{candidateName(item)}</Button>)}</Space></Card>}
          {active.agent_status === 'NEEDS_MEAL_CONFIRMATION' && <Card size="small" title="套餐匹配置信度不足，请确认"><Space wrap>{mealCandidates.map((item) => <Button key={mealCandidateCode(item)} loading={working} onClick={() => void action('select-meal', { candidate_id: mealCandidateCode(item) })}>{candidateName(item)}</Button>)}</Space></Card>}
          {active.agent_status === 'NEEDS_CONFIGURATION_CONFIRMATION' && <Card size="small" title="套餐内部配置待确认"><Space direction="vertical" className="full-width">{configurationCandidates.map((group) => {
            const requestKey = typeof group.request_key === 'string' ? group.request_key : ''
            const requestedName = typeof group.requested_name === 'string' ? group.requested_name : ''
            const options = candidates(group, 'candidates')
            const selected = configurationSelections[requestKey]
            return <Card size="small" key={requestKey || JSON.stringify(group)} title={requestedName ? `客户要求：${requestedName}` : `套餐位置：${typeof group.round_id === 'string' ? group.round_id : '必选项'}`}><Space wrap>{options.map((option) => {
              const roundId = typeof option.round_id === 'string' ? option.round_id : ''
              const productCode = typeof option.product_code === 'string' ? option.product_code : ''
              const selectedHere = selected?.round_id === roundId && selected?.product_code === productCode
              return <Button key={`${roundId}:${productCode}`} type={selectedHere ? 'primary' : 'default'} loading={working} onClick={() => setConfigurationSelections((current) => ({ ...current, [requestKey]: { round_id: roundId, product_code: productCode } }))}>{candidateName(option)} <Typography.Text type="secondary">· Round {roundId}</Typography.Text></Button>
            })}</Space></Card>
          })}<Button type="primary" loading={working} disabled={configurationCandidates.some((group) => typeof group.request_key !== 'string' || !configurationSelections[group.request_key])} onClick={() => void action('select-configuration', { selections: Object.entries(configurationSelections).map(([request_key, selection]) => ({ request_key, ...selection })) })}>确认套餐内部配置</Button></Space></Card>}
          {(active.mcd_calculated_price !== null || active.expected_profit !== null) && <Row gutter={[12, 12]}><Col xs={24} sm={8}><Card size="small"><Statistic title="闲鱼售价" value={money(active.xianyu_sale_price)} /></Card></Col><Col xs={24} sm={8}><Card size="small"><Statistic title="麦当劳成本" value={money(active.mcd_calculated_price)} /></Card></Col><Col xs={24} sm={8}><Card size="small"><Statistic title="预计利润" value={money(active.expected_profit)} valueStyle={{ color: profitNegative ? '#cf1322' : '#389e0d' }} /></Card></Col></Row>}
          {active.agent_status === 'PROFIT_GUARD_BLOCKED' && <Alert type="error" showIcon message="利润保护触发，系统已阻止创建订单。" action={<Button danger size="small" loading={working} onClick={openProfitOverride}>强制继续</Button>} />}
          {active.agent_status === 'AWAITING_CONFIRMATION' && <Alert type="success" showIcon message="ORDER PREVIEW 已准备完成。请核对门店、套餐、个性化和价格后创建。" action={<Button type="primary" size="small" loading={working} onClick={openCreateConfirm}>确认创建订单</Button>} />}
          {active.agent_status === 'PAYMENT_REVIEW_REQUIRED' && <Alert type="error" showIcon message="订单已创建，但金额或支付链接需要人工复核；暂不建议支付，也禁止再次创建。" description={<Space><Typography.Text>Order ID：{active.mcd_order_id}</Typography.Text><Button loading={working} onClick={() => void action('query')}>查询最新订单状态</Button></Space>} />}
          {active.agent_status === 'AWAITING_PAYMENT' && <Alert type="warning" showIcon message="麦当劳订单已创建，等待你本人支付。系统不会支付。" description={<Space wrap><Typography.Text>Order ID：{active.mcd_order_id}</Typography.Text><Typography.Text>预报价：{money(active.mcd_calculated_price)}</Typography.Text><Typography.Text>创建后应付：{createdRealTotal === null ? '待确认' : money(createdRealTotal)}</Typography.Text><Typography.Text>创建后优惠：{createdDiscount === null ? '待确认' : money(createdDiscount)}</Typography.Text>{active.mcd_pay_url && <Button type="primary" icon={<LinkOutlined />} onClick={openPayment}>打开麦当劳支付页面</Button>}<Button loading={working} onClick={() => { void action('query'); setPolling(true) }}>{polling ? '支付状态轮询中（最多 30 秒）' : '我已完成支付，查询订单'}</Button><Button disabled={!polling} onClick={() => setPolling(false)}>停止轮询</Button></Space>} />}
          {(active.agent_status === 'PAID' || active.agent_status === 'PREPARING' || active.agent_status === 'FULFILLED') && <Alert type="success" showIcon message={active.pickup_code ? `官方订单状态：${active.provider_order_status || '已更新'}` : '已支付，等待取餐码。'} description={active.pickup_code ? <Space><Typography.Text strong>取餐号：<span className="tabular-number">{active.pickup_code}</span></Typography.Text><Button icon={<CopyOutlined />} onClick={() => void copyPickup()}>复制取餐码</Button><Button loading={working} onClick={() => void action('query')}>手动刷新</Button></Space> : <Button loading={working} onClick={() => void action('query')}>查询最新状态</Button>} />}
          {active.agent_status === 'UNKNOWN_CREATE_RESULT' && <Alert type="error" showIcon message="create-order 结果未知，系统没有重试。请使用麦当劳官方账号或历史订单人工核对。" description={<Space direction="vertical"><Button loading={working} onClick={() => void recoverUnknownCreate()}>查询麦当劳最近订单</Button>{recoveryOrders.map((item) => <Typography.Text key={String(item.order_id || JSON.stringify(item))}>订单 {String(item.order_id || '未知')} · {String(item.provider_status || 'UNKNOWN')} · {typeof item.real_total_amount_cents === 'number' ? money(item.real_total_amount_cents) : '金额未知'}</Typography.Text>)}</Space>} />}
          <Card size="small" title="Tool Execution"><Timeline items={active.agent_trace.map((item) => ({ color: item.event.includes('ERROR') || item.event.includes('BLOCKED') ? 'red' : item.event.includes('READY') || item.event.includes('RESOLVED') ? 'green' : 'blue', children: <><Typography.Text strong>{item.event}</Typography.Text><br /><Typography.Text>{item.message}</Typography.Text><br /><Typography.Text type="secondary">{new Date(item.at).toLocaleString()}</Typography.Text></> }))} /></Card>
        </Space>}
      </Card></Col>
    </Row>
  </Space>
}

export const AgentWorkbench = LegacyAgentWorkbench

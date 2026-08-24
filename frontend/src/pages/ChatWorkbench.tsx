import {
  CheckCircleOutlined, ClockCircleOutlined, CopyOutlined, HistoryOutlined,
  LinkOutlined, ReloadOutlined, RobotOutlined, SendOutlined, SettingOutlined, ToolOutlined,
} from '@ant-design/icons'
import { Alert, Button, Empty, Input, InputNumber, Popconfirm, Segmented, Skeleton, Space, Tag, Typography, message } from 'antd'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, errorCode, errorMessage } from '../api/client'
import type { AgentEvent, AgentOrder, AgentStatus, Conversation, ConversationSummary, McpStatus } from '../types'
import { money } from '../utils/money'

type ChatSection = 'chat' | 'history' | 'settings'

interface ComposerState {
  content: string
  xianyu_order_no: string
  sale_price_yuan: number | null
}

interface SettingsSummary {
  mcd_mcp_token_configured: boolean
  llm_provider: string
  llm_model: string
  llm_api_key_configured: boolean
  jwt_secret_configured: boolean
  min_profit_cents: number
  allow_live_order_creation: boolean
  allow_with_order_card_purchase: boolean
  max_agent_steps: number
  max_order_status_query_attempts: number
}

const statusText: Record<AgentStatus, string> = {
  LEGACY: '旧订单', RECEIVED: '已接收', RESOLVING_STORE: '查询门店', NEEDS_STORE_CONFIRMATION: '确认门店',
  RESOLVING_MEAL: '查询菜单', NEEDS_MEAL_CONFIRMATION: '确认套餐', RESOLVING_CONFIGURATION: '校验配置',
  NEEDS_CONFIGURATION_CONFIRMATION: '确认配置', CALCULATING_PRICE: '计算价格', AWAITING_CONFIRMATION: '待创建',
  PROFIT_GUARD_BLOCKED: '利润保护', CREATING_ORDER: '创建中', UNKNOWN_CREATE_RESULT: '结果未知',
  PAYMENT_REVIEW_REQUIRED: '支付复核', AWAITING_PAYMENT: '待支付', PAID: '已支付', PREPARING: '制作中',
  FULFILLED: '可取餐', ERROR: '失败',
}

const statusTone: Record<AgentStatus, string> = {
  LEGACY: 'default', RECEIVED: 'blue', RESOLVING_STORE: 'processing', NEEDS_STORE_CONFIRMATION: 'orange',
  RESOLVING_MEAL: 'processing', NEEDS_MEAL_CONFIRMATION: 'orange', RESOLVING_CONFIGURATION: 'processing',
  NEEDS_CONFIGURATION_CONFIRMATION: 'orange', CALCULATING_PRICE: 'processing', AWAITING_CONFIRMATION: 'blue',
  PROFIT_GUARD_BLOCKED: 'red', CREATING_ORDER: 'processing', UNKNOWN_CREATE_RESULT: 'red',
  PAYMENT_REVIEW_REQUIRED: 'red', AWAITING_PAYMENT: 'gold', PAID: 'blue', PREPARING: 'blue',
  FULFILLED: 'green', ERROR: 'red',
}

const reloadOnEvents = new Set([
  'STORE_NEEDS_CONFIRMATION', 'STORE_RESOLVED', 'MEAL_NEEDS_CONFIRMATION', 'MEAL_RESOLVED',
  'CONFIGURATION_NEEDS_CONFIRMATION', 'CONFIGURATION_RESOLVED', 'PRICE_CALCULATED',
  'BENEFIT_VALIDATED', 'PROFIT_GUARD_BLOCKED', 'ORDER_PREVIEW_READY', 'MCD_ORDER_CREATED',
  'CREATED_PRICE_VALIDATED', 'UNKNOWN_CREATE_RESULT', 'CREATED_PRICE_MISMATCH',
  'PAYMENT_LINK_RECOVERY_REQUIRED', 'ORDER_STATUS_QUERIED', 'PICKUP_CODE_RECEIVED',
  'RUN_FAILED', 'WAITING_USER_CONFIRMATION',
])

const strictTemplate = `闲鱼订单号: XY123456
成交价: 35

城市: 广州市
门店: 五山
套餐: 人气超值四件套随心选

主食: 麦辣鸡腿堡
小食: 中薯
饮料: 中杯可乐

特调: 可乐少冰; 汉堡去酱
取餐方式: 店内取餐`

function candidateCode(candidate: Record<string, unknown>, kind: 'store' | 'meal'): string {
  const keys = kind === 'store'
    ? ['storeCode', 'store_code', 'storeId', 'store_id', 'restaurantId']
    : ['productCode', 'product_code', 'comboCode', 'combo_code', 'itemCode', 'item_code', 'code', 'skuCode', 'sku_code']
  for (const key of keys) {
    const value = candidate[key]
    if (typeof value === 'string' || typeof value === 'number') return String(value)
  }
  return ''
}

function displayName(record?: Record<string, unknown> | null): string {
  if (!record) return ''
  for (const key of ['storeName', 'store_name', 'productName', 'product_name', 'displayName', 'display_name', 'itemName', 'item_name', 'name', 'title']) {
    const value = record[key]
    if (typeof value === 'string' && value) return value
  }
  return candidateCode(record, 'store') || candidateCode(record, 'meal')
}

function candidates(source: Record<string, unknown> | null | undefined, key: string): Record<string, unknown>[] {
  const value = source?.[key]
  return Array.isArray(value) ? value.filter((item): item is Record<string, unknown> => typeof item === 'object' && item !== null) : []
}

function formatDuration(ms?: number | null): string {
  if (typeof ms !== 'number') return ''
  return `${(ms / 1000).toFixed(2)}s`
}

function useTick(active: boolean) {
  const [, setTick] = useState(0)
  useEffect(() => {
    if (!active) return
    const timer = window.setInterval(() => setTick((value) => value + 1), 500)
    return () => window.clearInterval(timer)
  }, [active])
}

export function ChatWorkbench({ initialSection = 'chat' }: { initialSection?: ChatSection }) {
  const [section, setSection] = useState<ChatSection>(initialSection)
  const [sessions, setSessions] = useState<ConversationSummary[]>([])
  const [conversation, setConversation] = useState<Conversation | null>(null)
  const [mcp, setMcp] = useState<McpStatus | null>(null)
  const [settings, setSettings] = useState<SettingsSummary | null>(null)
  const [loading, setLoading] = useState(true)
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [composer, setComposer] = useState<ComposerState>({ content: '', xianyu_order_no: '', sale_price_yuan: null })
  const [configurationSelections, setConfigurationSelections] = useState<Record<string, { round_id: string; product_code: string }>>({})
  const lastEventId = useRef(0)
  const activeOrder = conversation?.active_order || null
  const running = Boolean(conversation?.runs.some((run) => run.status === 'QUEUED' || run.status === 'RUNNING'))
  useTick(running || activeOrder?.agent_status === 'CREATING_ORDER')

  const loadConversation = useCallback(async (id: number) => {
    const response = await api.get<Conversation>(`/api/admin/conversations/${id}`)
    setConversation(response.data)
    const maxEvent = Math.max(0, ...response.data.runs.flatMap((run) => (run.events || []).map((event) => event.id)))
    lastEventId.current = Math.max(lastEventId.current, maxEvent)
  }, [])

  const loadAll = useCallback(async () => {
    setLoading(true)
    try {
      const [sessionResponse, mcpResponse, settingsResponse] = await Promise.all([
        api.get<ConversationSummary[]>('/api/admin/conversations'),
        api.get<McpStatus>('/api/admin/mcp/status'),
        api.get<SettingsSummary>('/api/admin/settings/summary'),
      ])
      setSessions(sessionResponse.data)
      setMcp(mcpResponse.data)
      setSettings(settingsResponse.data)
      if (sessionResponse.data[0]) await loadConversation(sessionResponse.data[0].id)
      else {
        const created = await api.post<Conversation>('/api/admin/conversations', { title: '新对话' })
        setSessions([{ id: created.data.id, title: created.data.title, active_order_id: null, agent_status: null, created_at: created.data.created_at, updated_at: created.data.updated_at }])
        setConversation(created.data)
      }
      setError(null)
    } catch (cause) {
      setError(errorMessage(cause))
    } finally {
      setLoading(false)
    }
  }, [loadConversation])

  useEffect(() => { void loadAll() }, [loadAll])

  useEffect(() => {
    if (!conversation) return
    const controller = new AbortController()
    void streamEvents(conversation.id, lastEventId.current, controller.signal, async (event) => {
      lastEventId.current = Math.max(lastEventId.current, event.id)
      setConversation((current) => appendEvent(current, event))
      if (reloadOnEvents.has(event.event_type)) {
        try {
          await loadConversation(conversation.id)
          const sessionResponse = await api.get<ConversationSummary[]>('/api/admin/conversations')
          setSessions(sessionResponse.data)
        } catch (cause) {
          setError(errorMessage(cause))
        }
      }
    }).catch((cause) => {
      if (!controller.signal.aborted) setError(errorMessage(cause))
    })
    return () => controller.abort()
  }, [conversation?.id, loadConversation])

  const createSession = async () => {
    setSending(true)
    try {
      const created = await api.post<Conversation>('/api/admin/conversations', { title: '新对话' })
      setConversation(created.data)
      setSessions((current) => [{ id: created.data.id, title: created.data.title, active_order_id: null, agent_status: null, created_at: created.data.created_at, updated_at: created.data.updated_at }, ...current])
      setSection('chat')
      setError(null)
    } catch (cause) { setError(errorMessage(cause)) } finally { setSending(false) }
  }

  const sendMessage = async () => {
    if (!conversation || !composer.content.trim()) return
    setSending(true)
    try {
      const payload = {
        content: composer.content,
        xianyu_order_no: composer.xianyu_order_no || undefined,
        xianyu_sale_price: composer.sale_price_yuan === null ? undefined : Math.round(composer.sale_price_yuan * 100),
      }
      const response = await api.post<{ conversation: Conversation }>(`/api/admin/conversations/${conversation.id}/messages`, payload)
      setConversation(response.data.conversation)
      setComposer({ content: '', xianyu_order_no: '', sale_price_yuan: null })
      setError(null)
    } catch (cause) {
      setError(errorCode(cause) === 'DUPLICATE_XIANYU_ORDER' ? '闲鱼订单号已经存在，请检查是否重复创建。' : errorMessage(cause))
    } finally { setSending(false) }
  }

  const action = async (body: Record<string, unknown>) => {
    if (!conversation) return
    setSending(true)
    try {
      const response = await api.post<{ conversation: Conversation }>(`/api/admin/conversations/${conversation.id}/actions`, body)
      setConversation(response.data.conversation)
      setError(null)
    } catch (cause) { setError(errorMessage(cause)) } finally { setSending(false) }
  }

  const refreshMcp = async () => {
    setSending(true)
    try { setMcp((await api.post<McpStatus>('/api/admin/mcp/refresh')).data); setError(null) } catch (cause) { setError(errorMessage(cause)) } finally { setSending(false) }
  }

  const copyPickup = async () => {
    if (activeOrder?.pickup_code) {
      await navigator.clipboard.writeText(activeOrder.pickup_code)
      message.success('取餐码已复制')
    }
  }

  return <div className="chat-shell">
    <aside className="conversation-sidebar">
      <div className="sidebar-top">
        <Typography.Title level={4}>卖家 Agent</Typography.Title>
        <Button type="primary" icon={<RobotOutlined />} onClick={() => void createSession()} loading={sending}>新对话</Button>
      </div>
      <Segmented block value={section} onChange={(value) => setSection(value as ChatSection)} options={[
        { label: '对话下单', value: 'chat', icon: <RobotOutlined /> },
        { label: '订单历史', value: 'history', icon: <HistoryOutlined /> },
        { label: '设置', value: 'settings', icon: <SettingOutlined /> },
      ]} />
      <div className="conversation-list">
        {sessions.map((item) => <button key={item.id} className={`conversation-item ${conversation?.id === item.id ? 'active' : ''}`} onClick={() => { setSection('chat'); void loadConversation(item.id) }}>
          <span>{item.title}</span>
          <small>{item.agent_status ? statusText[item.agent_status] : '新对话'} · {new Date(item.updated_at).toLocaleDateString()}</small>
        </button>)}
      </div>
    </aside>
    <main className="chat-main">
      {error && <Alert type="error" showIcon closable message={error} onClose={() => setError(null)} />}
      {loading ? <Skeleton active paragraph={{ rows: 10 }} /> : section === 'chat'
        ? <ChatPanel conversation={conversation} activeOrder={activeOrder} sending={sending} composer={composer} setComposer={setComposer} action={action} sendMessage={sendMessage} configurationSelections={configurationSelections} setConfigurationSelections={setConfigurationSelections} copyPickup={copyPickup} />
        : section === 'history'
          ? <HistoryPanel sessions={sessions} openConversation={(id) => { setSection('chat'); void loadConversation(id) }} />
          : <SettingsPanel mcp={mcp} settings={settings} refreshMcp={refreshMcp} working={sending} />}
    </main>
  </div>
}

function ChatPanel(props: {
  conversation: Conversation | null
  activeOrder: AgentOrder | null
  sending: boolean
  composer: ComposerState
  setComposer: (next: ComposerState | ((current: ComposerState) => ComposerState)) => void
  action: (body: Record<string, unknown>) => Promise<void>
  sendMessage: () => Promise<void>
  configurationSelections: Record<string, { round_id: string; product_code: string }>
  setConfigurationSelections: (next: Record<string, { round_id: string; product_code: string }> | ((current: Record<string, { round_id: string; product_code: string }>) => Record<string, { round_id: string; product_code: string }>)) => void
  copyPickup: () => Promise<void>
}) {
  const { conversation, activeOrder } = props
  const events = useMemo(() => conversation?.runs.flatMap((run) => run.events || []) || [], [conversation])
  if (!conversation) return <Empty description="还没有对话" />
  return <div className="chat-workspace">
    <div className="message-list">
      {conversation.messages.map((item) => <div key={item.id} className={`chat-message ${item.role === 'USER' ? 'user' : 'assistant'}`}>
        <div className="message-bubble">
          <Typography.Text>{item.content}</Typography.Text>
          {typeof item.metadata.template === 'string' && <div className="template-block">
            <pre>{item.metadata.template}</pre>
            <Button size="small" icon={<CopyOutlined />} onClick={() => {
              props.setComposer((current) => ({ ...current, content: String(item.metadata.template) }))
              void navigator.clipboard.writeText(String(item.metadata.template))
            }}>复制格式</Button>
          </div>}
          <small>{new Date(item.created_at).toLocaleTimeString()}</small>
        </div>
      </div>)}
      {events.length > 0 && <AgentTimeline events={events} />}
      {!activeOrder && <DraftInteraction conversation={conversation} sending={props.sending} action={props.action} />}
      {activeOrder && <OrderInteraction order={activeOrder} sending={props.sending} action={props.action} configurationSelections={props.configurationSelections} setConfigurationSelections={props.setConfigurationSelections} copyPickup={props.copyPickup} />}
    </div>
    <div className="composer">
      <div className="composer-business">
        <Input size="small" placeholder="闲鱼订单号，可在文本中自动识别" value={props.composer.xianyu_order_no} onChange={(event) => props.setComposer((current) => ({ ...current, xianyu_order_no: event.target.value }))} />
        <InputNumber size="small" min={0} precision={2} placeholder="成交价" value={props.composer.sale_price_yuan} onChange={(value) => props.setComposer((current) => ({ ...current, sale_price_yuan: typeof value === 'number' ? value : null }))} addonAfter="元" />
      </div>
      <Input.TextArea
        rows={3}
        value={props.composer.content}
        placeholder="输入一整段自然语言订单，例如：闲鱼订单 XY123，卖 35 元，帮我在广州五山麦当劳点一个人气超值四件套……"
        onChange={(event) => props.setComposer((current) => ({ ...current, content: event.target.value }))}
        onPressEnter={(event) => {
          if (!event.shiftKey) {
            event.preventDefault()
            void props.sendMessage()
          }
        }}
      />
      <div className="composer-actions">
        <Typography.Text type="secondary">创建真实麦当劳订单前仍必须人工确认。</Typography.Text>
        <Space>
          <Button onClick={() => props.setComposer((current) => ({ ...current, content: strictTemplate }))}>严格格式</Button>
          <Button type="primary" icon={<SendOutlined />} loading={props.sending} onClick={() => void props.sendMessage()}>发送</Button>
        </Space>
      </div>
    </div>
  </div>
}

function DraftInteraction({ conversation, sending, action }: { conversation: Conversation; sending: boolean; action: (body: Record<string, unknown>) => Promise<void> }) {
  const draft = conversation.draft || {}
  const variantCandidates = candidates(draft, 'variant_candidates')
  const pending = Array.isArray(draft.pending_fields) ? draft.pending_fields.map(String) : []
  if (variantCandidates.length > 0) {
    return <div className="assistant-card">
      <div className="order-card-header"><span>请选择闲鱼 SKU</span><Tag color="orange">NEEDS_VARIANT_CONFIRMATION</Tag></div>
      <div className="choice-group">
        {variantCandidates.map((candidate) => {
          const id = String(candidate.variant_id || '')
          return <button key={id} className="choice-button" disabled={sending} onClick={() => void action({ action: 'select_variant', candidate_id: id })}>
            <span>{String(candidate.display_name || candidate.variant_code || id)}</span>
            <small>{String(candidate.sale_product || '')} · score {String(candidate.score || 0)}</small>
          </button>
        })}
      </div>
    </div>
  }
  if (pending.length > 0) {
    return <div className="assistant-card">
      <div className="order-card-header"><span>对话草稿</span><Tag color="blue">{String(draft.parse_mode || 'DRAFT')}</Tag></div>
      <Typography.Text type="secondary">已记录的信息会保留，继续补充缺失字段即可。</Typography.Text>
      <div className="draft-fields">
        {pending.map((field) => <Tag key={field}>{field}</Tag>)}
      </div>
    </div>
  }
  return null
}

function AgentTimeline({ events }: { events: AgentEvent[] }) {
  const latestRunStarted = events.find((event) => event.event_type === 'RUN_STARTED')?.created_at
  const latestFinished = [...events].reverse().find((event) => event.event_type === 'RUN_COMPLETED' || event.event_type === 'RUN_FAILED')?.created_at
  const totalMs = latestRunStarted ? Math.max(0, new Date(latestFinished || new Date()).getTime() - new Date(latestRunStarted).getTime()) : null
  return <div className="agent-timeline">
    <div className="timeline-header"><RobotOutlined /><span>Agent 执行过程</span>{totalMs !== null && <Tag>{formatDuration(totalMs)}</Tag>}</div>
    {events.map((event) => <div key={event.id} className={`timeline-row ${event.finished_at || !event.started_at ? '' : 'running'}`}>
      {event.event_type.includes('FAILED') || event.event_type.includes('ERROR') ? <span className="dot failed" /> : event.finished_at || !event.started_at ? <CheckCircleOutlined className="step-ok" /> : <ClockCircleOutlined className="step-running" />}
      <div>
        <Typography.Text>{event.message}</Typography.Text>
        <div className="event-meta">
          {event.provider_tool && <span><ToolOutlined /> {event.provider_tool}</span>}
          {event.duration_ms !== null && <span>{formatDuration(event.duration_ms)}</span>}
        </div>
      </div>
    </div>)}
  </div>
}

function OrderInteraction(props: {
  order: AgentOrder
  sending: boolean
  action: (body: Record<string, unknown>) => Promise<void>
  configurationSelections: Record<string, { round_id: string; product_code: string }>
  setConfigurationSelections: (next: Record<string, { round_id: string; product_code: string }> | ((current: Record<string, { round_id: string; product_code: string }>) => Record<string, { round_id: string; product_code: string }>)) => void
  copyPickup: () => Promise<void>
}) {
  const { order } = props
  const storeCandidates = candidates(order.resolved_store, 'candidates')
  const mealCandidates = candidates(order.resolved_items, 'meal_candidates')
  const configurationCandidates = candidates(order.resolved_items, 'configuration_candidates')
  return <div className="assistant-card">
    <div className="order-card-header">
      <span>当前订单</span>
      <Tag color={statusTone[order.agent_status]}>{statusText[order.agent_status]}</Tag>
    </div>
    {order.agent_status === 'NEEDS_STORE_CONFIRMATION' && <ConfirmationList title="我找到几个可能的门店，请确认。" candidates={storeCandidates} kind="store" sending={props.sending} onSelect={(candidate_id) => props.action({ action: 'select_store', candidate_id })} />}
    {order.agent_status === 'NEEDS_MEAL_CONFIRMATION' && <ConfirmationList title="你说的套餐对应多个当前可售套餐。" candidates={mealCandidates} kind="meal" sending={props.sending} onSelect={(candidate_id) => props.action({ action: 'select_meal', candidate_id })} />}
    {order.agent_status === 'NEEDS_CONFIGURATION_CONFIRMATION' && <ConfigurationCard order={order} groups={configurationCandidates} selections={props.configurationSelections} setSelections={props.setConfigurationSelections} sending={props.sending} action={props.action} />}
    {(order.agent_status === 'AWAITING_CONFIRMATION' || order.agent_status === 'PROFIT_GUARD_BLOCKED') && <OrderPreview order={order} sending={props.sending} action={props.action} />}
    {(order.agent_status === 'AWAITING_PAYMENT' || order.agent_status === 'PAYMENT_REVIEW_REQUIRED') && <PaymentCard order={order} sending={props.sending} action={props.action} />}
    {(order.agent_status === 'PAID' || order.agent_status === 'PREPARING' || order.agent_status === 'FULFILLED') && <PickupCard order={order} sending={props.sending} action={props.action} copyPickup={props.copyPickup} />}
    {order.agent_status === 'UNKNOWN_CREATE_RESULT' && <Alert type="error" showIcon message="create-order 结果未知，系统没有重试。请人工核对最近订单。" />}
    {order.agent_status === 'ERROR' && <Alert type="error" showIcon message="本次 Agent 执行失败，请查看上方事件。" />}
  </div>
}

function ConfirmationList({ title, candidates: items, kind, sending, onSelect }: { title: string; candidates: Record<string, unknown>[]; kind: 'store' | 'meal'; sending: boolean; onSelect: (id: string) => Promise<void> }) {
  return <div className="choice-group">
    <Typography.Text strong>{title}</Typography.Text>
    {items.map((candidate) => {
      const id = candidateCode(candidate, kind)
      return <button key={id} className="choice-button" disabled={sending} onClick={() => void onSelect(id)}>
        <span>{displayName(candidate)}</span>
        {typeof candidate.address === 'string' && <small>{candidate.address}</small>}
        {typeof candidate.discountType === 'string' && <small>{candidate.discountType}</small>}
      </button>
    })}
  </div>
}

function ConfigurationCard(props: {
  order: AgentOrder
  groups: Record<string, unknown>[]
  selections: Record<string, { round_id: string; product_code: string }>
  setSelections: (next: Record<string, { round_id: string; product_code: string }> | ((current: Record<string, { round_id: string; product_code: string }>) => Record<string, { round_id: string; product_code: string }>)) => void
  sending: boolean
  action: (body: Record<string, unknown>) => Promise<void>
}) {
  const complete = props.groups.every((group) => typeof group.request_key === 'string' && props.selections[group.request_key])
  return <div className="choice-group">
    <Typography.Text strong>套餐内部配置待确认</Typography.Text>
    {props.groups.map((group) => {
      const requestKey = typeof group.request_key === 'string' ? group.request_key : ''
      const requestedName = typeof group.requested_name === 'string' ? group.requested_name : '必选项'
      return <div key={requestKey || JSON.stringify(group)} className="configuration-group">
        <Typography.Text>{requestedName}</Typography.Text>
        {candidates(group, 'candidates').map((candidate) => {
          const roundId = typeof candidate.round_id === 'string' ? candidate.round_id : ''
          const productCode = typeof candidate.product_code === 'string' ? candidate.product_code : ''
          const selected = props.selections[requestKey]?.round_id === roundId && props.selections[requestKey]?.product_code === productCode
          return <button key={`${roundId}:${productCode}`} className={`choice-button compact ${selected ? 'selected' : ''}`} disabled={props.sending} onClick={() => props.setSelections((current) => ({ ...current, [requestKey]: { round_id: roundId, product_code: productCode } }))}>
            <span>{displayName(candidate)}</span>
            <small>Round {roundId}</small>
          </button>
        })}
      </div>
    })}
    <Button type="primary" disabled={!complete} loading={props.sending} onClick={() => void props.action({ action: 'select_configuration', selections: Object.entries(props.selections).map(([request_key, selection]) => ({ request_key, ...selection })) })}>确认并继续</Button>
  </div>
}

function OrderPreview({ order, sending, action }: { order: AgentOrder; sending: boolean; action: (body: Record<string, unknown>) => Promise<void> }) {
  const selectedStore = (order.resolved_store?.selected || {}) as Record<string, unknown>
  const selectedMeal = (order.resolved_items?.selected_meal || {}) as Record<string, unknown>
  const benefit = (order.resolved_items?.benefit_evidence || {}) as Record<string, unknown>
  return <div className="preview-card">
    <Typography.Title level={4}>{displayName(selectedStore) || '麦当劳门店'}</Typography.Title>
    <Typography.Text>{displayName(selectedMeal) || order.product_snapshot.display_name}</Typography.Text>
    <div className="price-lines">
      <span>麦当劳应付</span><strong>{money(order.mcd_calculated_price)}</strong>
      <span>闲鱼售价</span><strong>{money(order.xianyu_sale_price)}</strong>
      <span>预计利润</span><strong>{money(order.expected_profit)}</strong>
      <span>权益</span><strong>{String(benefit.status || '未返回')}</strong>
    </div>
    {order.agent_status === 'PROFIT_GUARD_BLOCKED'
      ? <Button danger loading={sending} onClick={() => void action({ action: 'override_profit_guard', confirm_profit_guard_override: true })}>覆盖利润保护</Button>
      : <Popconfirm title="确认创建麦当劳订单？" description="这会创建真实未支付订单，支付仍必须由你本人完成。" okText="确认创建" cancelText="再检查" onConfirm={() => void action({ action: 'create_order', confirm_create_order: true })}>
        <Button type="primary" loading={sending}>确认创建订单</Button>
      </Popconfirm>}
  </div>
}

function PaymentCard({ order, sending, action }: { order: AgentOrder; sending: boolean; action: (body: Record<string, unknown>) => Promise<void> }) {
  const evidence = (order.price_quote?.created_order_evidence || {}) as Record<string, unknown>
  const realTotal = typeof evidence.real_total_amount_cents === 'number' ? evidence.real_total_amount_cents : null
  const discount = typeof evidence.discount_amount_cents === 'number' ? evidence.discount_amount_cents : null
  return <div className="payment-card">
    <Typography.Text strong>订单已创建</Typography.Text>
    <div className="price-lines">
      <span>麦当劳订单号</span><strong>{order.mcd_order_id || '-'}</strong>
      <span>预报价</span><strong>{money(order.mcd_calculated_price)}</strong>
      <span>创建后金额</span><strong>{money(realTotal)}</strong>
      <span>优惠</span><strong>{money(discount)}</strong>
    </div>
    <Space wrap>
      {order.mcd_pay_url && <Button type="primary" icon={<LinkOutlined />} onClick={() => window.open(order.mcd_pay_url || '', '_blank', 'noopener,noreferrer')}>打开麦当劳支付页面</Button>}
      <Button icon={<ReloadOutlined />} loading={sending} onClick={() => void action({ action: 'query_order' })}>查询支付状态</Button>
    </Space>
  </div>
}

function PickupCard({ order, sending, action, copyPickup }: { order: AgentOrder; sending: boolean; action: (body: Record<string, unknown>) => Promise<void>; copyPickup: () => Promise<void> }) {
  return <div className="pickup-card">
    <Typography.Text strong>{order.pickup_code ? '订单已经可以取餐' : '订单状态已更新'}</Typography.Text>
    {order.pickup_code && <div className="pickup-mini">{order.pickup_code}</div>}
    <Space>
      {order.pickup_code && <Button icon={<CopyOutlined />} onClick={() => void copyPickup()}>复制取餐码</Button>}
      <Button icon={<ReloadOutlined />} loading={sending} onClick={() => void action({ action: 'query_order' })}>再次查询</Button>
    </Space>
  </div>
}

function HistoryPanel({ sessions, openConversation }: { sessions: ConversationSummary[]; openConversation: (id: number) => void }) {
  const [orders, setOrders] = useState<AgentOrder[]>([])
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    void api.get<AgentOrder[]>('/api/admin/agent/orders')
      .then((response) => setOrders(response.data))
      .catch((cause) => setError(errorMessage(cause)))
  }, [])
  const conversationByOrder = new Map(sessions.filter((item) => item.active_order_id).map((item) => [item.active_order_id, item.id]))
  return <div className="history-panel">
    <Typography.Title level={3}>订单历史</Typography.Title>
    {error && <Alert type="error" showIcon message={error} />}
    {orders.length === 0 ? <Empty description="暂无历史订单" /> : orders.map((order) => {
      const selectedStore = (order.resolved_store?.selected || {}) as Record<string, unknown>
      const selectedMeal = (order.resolved_items?.selected_meal || {}) as Record<string, unknown>
      const conversationId = conversationByOrder.get(order.id)
      return <button key={order.id} className="history-row order-history-row" onClick={() => conversationId && openConversation(conversationId)}>
        <span>{order.xianyu_order_no}</span>
        <small>{order.mcd_order_id || '-'}</small>
        <small>{displayName(selectedStore) || '-'}</small>
        <small>{displayName(selectedMeal) || order.product_snapshot.display_name}</small>
        <small>{money(order.xianyu_sale_price)}</small>
        <small>{money(order.mcd_calculated_price)}</small>
        <small>{money(order.expected_profit)}</small>
        <Tag color={statusTone[order.agent_status]}>{statusText[order.agent_status]}</Tag>
        <small>{new Date(order.created_at).toLocaleString()}</small>
      </button>
    })}
  </div>
}

function SettingsPanel({ mcp, settings, refreshMcp, working }: { mcp: McpStatus | null; settings: SettingsSummary | null; refreshMcp: () => Promise<void>; working: boolean }) {
  return <div className="settings-panel">
    <Typography.Title level={3}>设置</Typography.Title>
    <div className="settings-grid">
      <div>
        <Typography.Text strong>McDonald's MCP</Typography.Text>
        <p><Tag color={mcp?.connected ? 'green' : 'red'}>{mcp?.connected ? 'Connected' : 'Disconnected'}</Tag>{mcp?.connected ? `发现 ${mcp.tools.length} 个 Tool` : mcp?.error || '未连接'}</p>
        <Button icon={<ReloadOutlined />} loading={working} onClick={() => void refreshMcp()}>重新检测 MCP</Button>
      </div>
      <div>
        <Typography.Text strong>Agent 安全闸门</Typography.Text>
        <p>MIN_PROFIT_CENTS：{settings?.min_profit_cents ?? '-'}</p>
        <p>ALLOW_LIVE_ORDER_CREATION：{settings?.allow_live_order_creation ? 'true' : 'false'}</p>
        <p>ALLOW_WITH_ORDER_CARD_PURCHASE：{settings?.allow_with_order_card_purchase ? 'true' : 'false'}</p>
        <p>MAX_AGENT_STEPS：{settings?.max_agent_steps ?? '-'}</p>
        <p>MAX_ORDER_STATUS_QUERY_ATTEMPTS：{settings?.max_order_status_query_attempts ?? '-'}</p>
      </div>
      <div>
        <Typography.Text strong>敏感配置</Typography.Text>
        <p>MCD_MCP_TOKEN：{settings?.mcd_mcp_token_configured ? 'Configured' : 'Not configured'}</p>
        <p>LLM：{settings?.llm_provider || '-'} {settings?.llm_model || ''}</p>
        <p>LLM_API_KEY：{settings?.llm_api_key_configured ? 'Configured' : 'Not configured'}</p>
        <p>JWT_SECRET：{settings?.jwt_secret_configured ? 'Custom' : 'Default'}</p>
      </div>
      <div>
        <Typography.Text strong>旧工作台</Typography.Text>
        <p>Legacy AgentWorkbench 仍保留在高级管理入口，便于回归验证。</p>
      </div>
    </div>
  </div>
}

async function streamEvents(conversationId: number, after: number, signal: AbortSignal, onEvent: (event: AgentEvent) => Promise<void>) {
  const baseURL = api.defaults.baseURL || ''
  const token = localStorage.getItem('admin_access_token')
  const response = await fetch(`${baseURL}/api/admin/conversations/${conversationId}/events?after=${after}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
    signal,
  })
  if (!response.ok || !response.body) throw new Error('SSE connection failed')
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  while (!signal.aborted) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const chunks = buffer.split('\n\n')
    buffer = chunks.pop() || ''
    for (const chunk of chunks) {
      const dataLine = chunk.split('\n').find((line) => line.startsWith('data: '))
      if (dataLine) await onEvent(JSON.parse(dataLine.slice(6)) as AgentEvent)
    }
  }
}

function appendEvent(current: Conversation | null, event: AgentEvent): Conversation | null {
  if (!current) return current
  return {
    ...current,
    runs: current.runs.map((run) => run.id === event.run_id
      ? { ...run, events: [...(run.events || []).filter((item) => item.id !== event.id), event].sort((a, b) => a.id - b.id) }
      : run),
  }
}

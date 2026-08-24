export type OrderStatus = 'CREATED' | 'SUBMITTED' | 'PROCESSING' | 'FULFILLED' | 'CANCELLED' | 'REFUND_REQUESTED' | 'REFUNDED'

export interface ProductSnapshot {
  sale_product_code: string
  sale_product_name: string
  variant_code: string
  display_name: string
  main_product: { code: string; name: string }
  side_product: { code: string; name: string }
  drink_product: { code: string; name: string }
  size: { code: string; name: string }
}

export interface Store {
  store_code: string
  name: string
  address: string
  latitude: number
  longitude: number
  distance?: number | null
  is_open: boolean
  business_hours: string
  provider?: string
}

export interface CustomizationOption { code: string; name: string; price_delta: number }
export interface CustomizationGroup {
  group_code: string
  group_name: string
  selection_type: 'single' | 'multiple'
  required: boolean
  options: CustomizationOption[]
}
export type CustomizationSelection = Record<string, string | string[]>
export interface CustomizationSnapshot { group_name: string; selection_type: string; options: CustomizationOption[] }

export interface PublicOrder {
  public_token: string
  xianyu_order_no: string
  status: OrderStatus
  product: ProductSnapshot
  sale_price: number
  store: Store | null
  customizations: Record<string, CustomizationSnapshot> | null
  mcd_order_no: string | null
  pickup_code: string | null
  customer_note: string
  submitted_at: string | null
  fulfilled_at: string | null
}

export interface Availability { store_code: string; status: string; fulfillable: boolean; message: string; missing_items: string[] }

export interface SaleProduct {
  id: number; code: string; name: string; description: string; sale_price: number; expected_cost: number
  max_fulfillment_cost: number; benefit_type: string; is_active: boolean
}

export interface ProductVariant {
  id: number; sale_product_id: number; variant_code: string; display_name: string
  main_product_code: string; main_product_name: string; side_product_code: string; side_product_name: string
  drink_product_code: string; drink_product_name: string; size_code: string; size_name: string
  expected_cost: number; max_fulfillment_cost: number; is_active: boolean; provider_metadata: Record<string, unknown>
}

export interface AdminOrder {
  id: number; public_token: string; public_url: string; xianyu_order_no: string; product_variant_id: number
  sale_price_snapshot: number; expected_cost_snapshot: number; max_fulfillment_cost_snapshot: number
  product_snapshot: ProductSnapshot; status: OrderStatus; store_code: string | null; store_snapshot: Store | null
  customization_snapshot: Record<string, CustomizationSnapshot> | null; mcd_order_no: string | null; pickup_code: string | null
  actual_cost: number | null; profit: number | null; customer_note: string; admin_note: string; created_at: string
  events?: OrderEvent[]
}
export interface OrderEvent { id: number; event_type: string; old_status: string | null; new_status: string | null; message: string; created_at: string; metadata: Record<string, unknown> }
export interface Dashboard { today_orders: number; today_fulfilled: number; pending_customer: number; pending_fulfillment: number; processing: number; refund_related: number; today_sales: number; today_cost: number; today_profit: number; total_profit: number; today_agent_orders: number; mcd_orders_created: number; agent_paid_or_fulfilled: number; agent_awaiting_payment: number; today_xianyu_sales: number; today_mcd_cost: number; today_agent_profit: number }
export interface AvailabilitySetting { variant_id: number; is_available: boolean; unavailable_reason: string; missing_items: string[] }
export interface AdminCustomizationGroup extends CustomizationGroup { id: number; store_code: string; variant_id: number; is_active: boolean }

export type AgentStatus = 'LEGACY' | 'RECEIVED' | 'RESOLVING_STORE' | 'NEEDS_STORE_CONFIRMATION' | 'RESOLVING_MEAL' | 'NEEDS_MEAL_CONFIRMATION' | 'RESOLVING_CONFIGURATION' | 'NEEDS_CONFIGURATION_CONFIRMATION' | 'CALCULATING_PRICE' | 'AWAITING_CONFIRMATION' | 'PROFIT_GUARD_BLOCKED' | 'CREATING_ORDER' | 'UNKNOWN_CREATE_RESULT' | 'PAYMENT_REVIEW_REQUIRED' | 'AWAITING_PAYMENT' | 'PAID' | 'PREPARING' | 'FULFILLED' | 'ERROR'
export interface McpStatus { connected: boolean; error: string | null; checked_at: string | null; tools: { name: string; description: string }[] }
export interface AgentOrder {
  id: number; xianyu_order_no: string; agent_status: AgentStatus; raw_customer_request: string
  parsed_customer_request: Record<string, unknown> | null; product_snapshot: ProductSnapshot
  resolved_store: Record<string, unknown> | null; resolved_items: Record<string, unknown> | null; price_quote: Record<string, unknown> | null
  xianyu_sale_price: number | null; mcd_calculated_price: number | null; expected_profit: number | null
  mcd_order_id: string | null; mcd_pay_id: string | null; mcd_pay_url: string | null; provider_order_status: string | null
  provider_raw_status: Record<string, unknown> | null; pickup_code: string | null; agent_trace: { at: string; event: string; message: string }[]
  creation_attempt_id: string | null; create_order_requested_at: string | null; created_at: string
}

export type ConversationRole = 'USER' | 'ASSISTANT' | 'SYSTEM'
export type ConversationMessageType = 'TEXT' | 'STATUS' | 'TOOL' | 'CONFIRMATION' | 'ORDER_PREVIEW' | 'PAYMENT' | 'ERROR'
export type AgentRunStatus = 'QUEUED' | 'RUNNING' | 'WAITING_USER' | 'COMPLETED' | 'FAILED'

export interface AgentEvent {
  id: number; run_id: number; order_id: number | null; event_type: string; message: string
  capability: string | null; provider_tool: string | null; started_at: string | null; finished_at: string | null
  duration_ms: number | null; metadata: Record<string, unknown>; created_at: string
}

export interface AgentRun {
  id: number; conversation_id: number; business_order_id: number | null; status: AgentRunStatus
  started_at: string | null; finished_at: string | null; duration_ms: number | null; current_step: string | null
  created_at: string; events?: AgentEvent[]
}

export interface ConversationMessage {
  id: number; conversation_id: number; role: ConversationRole; type: ConversationMessageType
  content: string; metadata: Record<string, unknown>; created_at: string
}

export interface Conversation {
  id: number; title: string; active_order_id: number | null; created_at: string; updated_at: string
  active_order: AgentOrder | null; draft: Record<string, unknown>; messages: ConversationMessage[]; runs: AgentRun[]
}

export interface ConversationSummary {
  id: number; title: string; active_order_id: number | null; agent_status: AgentStatus | null
  created_at: string; updated_at: string
}

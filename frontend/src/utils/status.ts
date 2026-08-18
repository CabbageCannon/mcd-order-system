import type { OrderStatus } from '../types'

export const statusLabels: Record<OrderStatus, string> = {
  CREATED: '待客户提交', SUBMITTED: '待履约', PROCESSING: '处理中', FULFILLED: '已完成',
  CANCELLED: '已取消', REFUND_REQUESTED: '退款处理中', REFUNDED: '已退款',
}

export const statusColors: Record<OrderStatus, string> = {
  CREATED: 'default', SUBMITTED: 'blue', PROCESSING: 'gold', FULFILLED: 'green',
  CANCELLED: 'default', REFUND_REQUESTED: 'orange', REFUNDED: 'red',
}


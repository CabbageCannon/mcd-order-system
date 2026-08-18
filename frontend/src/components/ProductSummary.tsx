import { Descriptions, Tag, Typography } from 'antd'
import type { ProductSnapshot } from '../types'
import { money } from '../utils/money'

interface Props { product: ProductSnapshot; salePrice?: number; readonly?: boolean }

export function ProductSummary({ product, salePrice, readonly = true }: Props) {
  return (
    <section className="product-summary" aria-label="已购商品">
      <Typography.Title level={4}>{readonly ? '您已购买的套餐' : '商品套餐'}</Typography.Title>
      <Typography.Title level={5}>{product.sale_product_name}</Typography.Title>
      <Descriptions column={1} size="small">
        <Descriptions.Item label="主食">{product.main_product.name}</Descriptions.Item>
        <Descriptions.Item label="小食">{product.side_product.name}</Descriptions.Item>
        <Descriptions.Item label="饮料">{product.drink_product.name}</Descriptions.Item>
        {salePrice !== undefined && <Descriptions.Item label="闲鱼已支付"><strong className="tabular-number">{money(salePrice)}</strong></Descriptions.Item>}
      </Descriptions>
      {readonly && <Tag color="blue">商品内容已锁定，不可修改</Tag>}
    </section>
  )
}


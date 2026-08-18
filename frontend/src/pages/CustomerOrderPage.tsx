import { EnvironmentOutlined, LoadingOutlined, SearchOutlined } from '@ant-design/icons'
import { Alert, Button, Card, Checkbox, Empty, Input, List, Radio, Result, Space, Spin, Steps, Tag, Typography, message } from 'antd'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { useParams } from 'react-router-dom'
import { api, errorMessage } from '../api/client'
import { ProductSummary } from '../components/ProductSummary'
import type { Availability, CustomizationGroup, CustomizationSelection, PublicOrder, Store } from '../types'
import { statusLabels } from '../utils/status'

const completedSteps = ['查看已购商品', '选择麦当劳', '个性化选择', '等待履约', '查看取餐号']

function distanceLabel(distance: number | null | undefined): string {
  if (distance === undefined || distance === null) return ''
  return distance < 1000 ? `${distance}m` : `${(distance / 1000).toFixed(1)}km`
}

function choicesText(order: PublicOrder): string[] {
  return Object.values(order.customizations || {}).flatMap((group) => group.options.map((option) => `${group.group_name}：${option.name}`))
}

export function CustomerOrderPage() {
  const { token = '' } = useParams()
  const [order, setOrder] = useState<PublicOrder | null>(null)
  const [stores, setStores] = useState<Store[]>([])
  const [selectedStore, setSelectedStore] = useState<Store | null>(null)
  const [availability, setAvailability] = useState<Availability | null>(null)
  const [groups, setGroups] = useState<CustomizationGroup[]>([])
  const [selections, setSelections] = useState<CustomizationSelection>({})
  const [search, setSearch] = useState('')
  const [loading, setLoading] = useState(true)
  const [locating, setLocating] = useState(false)
  const [checking, setChecking] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [pageError, setPageError] = useState<string | null>(null)

  const loadOrder = useCallback(async () => {
    if (!token) return
    setLoading(true)
    try {
      const response = await api.get<PublicOrder>(`/api/orders/public/${token}`)
      setOrder(response.data)
      setPageError(null)
    } catch (error) {
      setPageError(errorMessage(error))
    } finally {
      setLoading(false)
    }
  }, [token])

  useEffect(() => { void loadOrder() }, [loadOrder])

  const searchStores = async (keyword: string) => {
    if (!token || !keyword.trim()) return
    setLocating(true)
    try {
      const response = await api.get<Store[]>(`/api/orders/public/${token}/restaurants/search`, { params: { q: keyword.trim() } })
      setStores(response.data)
      if (!response.data.length) message.info('没有找到匹配的麦当劳门店。')
    } catch (error) {
      message.error(errorMessage(error))
    } finally {
      setLocating(false)
    }
  }

  const useLocation = () => {
    if (!navigator.geolocation) {
      setPageError('当前浏览器不支持定位，请直接搜索麦当劳门店。')
      return
    }
    setLocating(true)
    setPageError(null)
    navigator.geolocation.getCurrentPosition(
      async ({ coords }) => {
        try {
          const response = await api.get<Store[]>(`/api/orders/public/${token}/restaurants/nearby`, { params: { latitude: coords.latitude, longitude: coords.longitude } })
          setStores(response.data)
        } catch (error) {
          setPageError(errorMessage(error))
        } finally {
          setLocating(false)
        }
      },
      () => {
        setLocating(false)
        setPageError('无法获取位置。您可以直接搜索麦当劳门店。')
      },
      { enableHighAccuracy: false, timeout: 10_000, maximumAge: 300_000 },
    )
  }

  const chooseStore = async (store: Store) => {
    setSelectedStore(store)
    setAvailability(null)
    setGroups([])
    setSelections({})
    setChecking(true)
    try {
      const check = await api.get<Availability>(`/api/orders/public/${token}/restaurants/${store.store_code}/availability`)
      setAvailability(check.data)
      if (check.data.fulfillable) {
        const customizations = await api.get<CustomizationGroup[]>(`/api/orders/public/${token}/restaurants/${store.store_code}/customizations`)
        setGroups(customizations.data)
      }
    } catch (error) {
      setPageError(errorMessage(error))
    } finally {
      setChecking(false)
    }
  }

  const requiredComplete = useMemo(
    () => groups.filter((group) => group.required).every((group) => {
      const value = selections[group.group_code]
      return Array.isArray(value) ? value.length > 0 : Boolean(value)
    }), [groups, selections],
  )

  const submit = async () => {
    if (!selectedStore) return
    setSubmitting(true)
    try {
      const response = await api.post<PublicOrder>(`/api/orders/public/${token}/submit`, { store_code: selectedStore.store_code, customizations: selections })
      setOrder(response.data)
      message.success('订单已提交，管理员将尽快人工下单。')
    } catch (error) {
      setPageError(errorMessage(error))
    } finally {
      setSubmitting(false)
    }
  }

  if (loading) return <main className="customer-page center-state"><Spin size="large" /></main>
  if (pageError && !order) return <main className="customer-page"><Result status="error" title="无法打开订单" subTitle={pageError} /></main>
  if (!order) return null

  if (order.status === 'FULFILLED') {
    return <main className="customer-page"><Card><Result status="success" title="下单成功" subTitle="请到所选门店凭取餐号取餐。" />
      <div className="pickup-code tabular-number">{order.pickup_code}</div>
      <Typography.Paragraph className="pickup-caption">取餐号</Typography.Paragraph>
      <ProductSummary product={order.product} salePrice={order.sale_price} />
      <Typography.Paragraph><strong>门店：</strong>{order.store?.name || '-'}<br /><strong>麦当劳订单号：</strong>{order.mcd_order_no || '-'}</Typography.Paragraph>
      {choicesText(order).map((item) => <Tag key={item}>{item}</Tag>)}
    </Card></main>
  }

  if (order.status !== 'CREATED') {
    return <main className="customer-page"><Card><Result status="info" title={statusLabels[order.status]} subTitle="订单已提交，管理员会按照您锁定的套餐和个性化要求人工履约。" />
      <ProductSummary product={order.product} salePrice={order.sale_price} />
      {order.store && <Alert type="info" showIcon message={`取餐门店：${order.store.name}`} description={order.store.address} />}
    </Card></main>
  }

  return (
    <main className="customer-page">
      <Typography.Title level={3}>选择取餐门店</Typography.Title>
      <Steps className="customer-steps" current={availability?.fulfillable ? 2 : selectedStore ? 1 : 0} size="small" items={completedSteps.slice(0, 3).map((title) => ({ title }))} />
      {pageError && <Alert closable type="warning" showIcon message={pageError} onClose={() => setPageError(null)} />}
      <Card><ProductSummary product={order.product} salePrice={order.sale_price} /></Card>
      <Card title="选择麦当劳门店">
        <Space direction="vertical" className="full-width" size="middle">
          <Button icon={<EnvironmentOutlined />} loading={locating} onClick={useLocation}>使用当前位置</Button>
          <Input.Search aria-label="搜索麦当劳门店" placeholder="搜索麦当劳门店，例如：五山、天河城" value={search} onChange={(event) => setSearch(event.target.value)} onSearch={searchStores} enterButton={<SearchOutlined />} loading={locating} />
          {locating && <div className="inline-loading"><LoadingOutlined /> 正在查询门店…</div>}
          <List dataSource={stores} locale={{ emptyText: <Empty description="使用当前位置或搜索门店" /> }} renderItem={(store) => (
            <List.Item actions={[<Button key="choose" type={selectedStore?.store_code === store.store_code ? 'primary' : 'default'} onClick={() => void chooseStore(store)}>选择</Button>]}>
              <List.Item.Meta title={<>{store.name} {!store.is_open && <Tag color="red">暂停营业</Tag>}</>} description={<>{store.address}{store.distance !== undefined && <span> · {distanceLabel(store.distance)}</span>}</>} />
            </List.Item>
          )} />
        </Space>
      </Card>
      {checking && <Card><Spin /> 正在检查该餐厅是否可以提供您的套餐…</Card>}
      {availability && !availability.fulfillable && <Alert type="error" showIcon message={availability.message} description={availability.missing_items.length ? `缺少：${availability.missing_items.join('、')}。请选择其他麦当劳餐厅。` : '请选择其他麦当劳餐厅。'} />}
      {availability?.fulfillable && selectedStore && <Card title="个性化选择">
        <Alert type="success" showIcon message={`✓ ${availability.message}`} description={`${selectedStore.name} · ${selectedStore.address}`} />
        {groups.map((group) => <section className="customization-group" key={group.group_code}>
          <Typography.Text strong>{group.group_name}{group.required ? '（必选）' : '（可选）'}</Typography.Text>
          {group.selection_type === 'single' ? <Radio.Group value={selections[group.group_code]} onChange={(event) => setSelections((current) => ({ ...current, [group.group_code]: event.target.value }))}>
            <Space direction="vertical">{group.options.map((option) => <Radio key={option.code} value={option.code}>{option.name}</Radio>)}</Space>
          </Radio.Group> : <Checkbox.Group value={Array.isArray(selections[group.group_code]) ? selections[group.group_code] as string[] : []} onChange={(values) => setSelections((current) => ({ ...current, [group.group_code]: values.map(String) }))}>
            <Space direction="vertical">{group.options.map((option) => <Checkbox key={option.code} value={option.code}>{option.name}</Checkbox>)}</Space>
          </Checkbox.Group>}
        </section>)}
        <Button type="primary" block size="large" disabled={!requiredComplete} loading={submitting} onClick={() => void submit()}>确认提交订单</Button>
      </Card>}
      <Typography.Paragraph type="secondary" className="customer-help">提交后将由管理员人工在麦当劳完成下单。系统不会替换您的套餐商品。</Typography.Paragraph>
    </main>
  )
}

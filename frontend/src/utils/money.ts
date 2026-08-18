export const money = (cents: number | null | undefined): string => `¥${((cents || 0) / 100).toFixed(2)}`


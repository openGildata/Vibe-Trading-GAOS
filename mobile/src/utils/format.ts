export function fmtPct(v: number | null | undefined, digits = 2): string {
  if (v == null || !isFinite(Number(v))) return '--'
  const n = Number(v)
  const sign = n > 0 ? '+' : ''
  return `${sign}${n.toFixed(digits)}%`
}

export function fmtMoney(v: number | null | undefined, digits = 0): string {
  if (v == null || !isFinite(Number(v))) return '--'
  return '¥' + Number(v).toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits })
}

export function fmtNum(v: number | null | undefined, digits = 2): string {
  if (v == null || !isFinite(Number(v))) return '--'
  return Number(v).toFixed(digits)
}

/** A 股红涨绿跌：>0 红(up)，<0 绿(down)。 */
export function pnlClass(v: number | null | undefined): string {
  if (v == null || !isFinite(Number(v)) || Number(v) === 0) return ''
  return Number(v) > 0 ? 'up' : 'down'
}

/** YYYYMMDD → YYYY-MM-DD */
export function fmtDate(s: string | null | undefined): string {
  if (!s || s.length !== 8) return s || ''
  return `${s.slice(0, 4)}-${s.slice(4, 6)}-${s.slice(6, 8)}`
}

/** Date → YYYYMMDD */
export function toYMD(d: Date): string {
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}${m}${day}`
}

/** YYYY-MM-DD → YYYYMMDD */
export function fromInputDate(s: string): string {
  return (s || '').replace(/-/g, '')
}

/** YYYYMMDD → YYYY-MM-DD（input[type=date] 用） */
export function toInputDate(s: string): string {
  return fmtDate(s)
}

export function fmtShares(v: number | null | undefined): string {
  if (v == null) return '--'
  return Number(v).toLocaleString('zh-CN')
}
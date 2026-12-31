export function safeParse<T>(s: unknown, fallback: T): T {
  if (s == null) return fallback
  if (typeof s === 'object') return s as T
  try {
    return JSON.parse(String(s)) as T
  } catch {
    return fallback
  }
}

/** 把回测 run 行里的 *_json 字符串字段解析为对象（后端返回原始行）。 */
export function parseRun(r: any): any {
  if (!r) return r
  return {
    ...r,
    metrics: safeParse(r.metrics_json, {}),
    curve: safeParse(r.equity_curve_json, []),
    trades: safeParse(r.trades_json, []),
    positions: safeParse(r.positions_json, []),
    params_snapshot: safeParse(r.params_snapshot, {}),
  }
}
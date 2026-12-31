// 香农报告移动端浅色覆盖：报告 HTML 是诊断时落库的存量数据（PC 暗色版），
// 改后端渲染器只对新报告生效；故在移动端 iframe load 时同源注入覆盖样式，新老报告都生效、PC 零影响。
// 只改配色与窄屏布局，不改报告结构与文案。色板对齐 styles/tokens.css。
const STYLE_ID = 'vq-mobile-report'
const SCROLL_CLS = 'vq-tbl-scroll'

const CSS = `
body{background:linear-gradient(180deg,#f5f8fd,#eef2f9);color:#1b2230}
.hero{background:linear-gradient(170deg,#ffffff 0%,#f3f6fc 55%,#edf2fa 100%);color:#1b2230;padding:26px 16px 20px;border-bottom:1px solid rgba(27,34,48,.08)}
.hero .inner{padding:0}
.hero .brand{color:#c8912f}
.hero h1{font-size:19px;font-weight:750;line-height:1.4}
.hero .meta{font-size:11.5px;color:#515b6e;opacity:1;gap:4px 14px}
.wrap{padding:0 12px 28px}
.ai-note{background:rgba(200,145,47,.08);border:1px solid rgba(200,145,47,.22);color:#515b6e;font-size:12px;padding:10px 12px}
.card{background:rgba(255,255,255,.82);border:1px solid rgba(27,34,48,.10);border-radius:16px;padding:14px;margin:12px 0;box-shadow:0 4px 14px rgba(28,48,90,.06)}
.card h2{font-size:16px;font-weight:750;color:#1b2230}
.card h3{color:#515b6e}
.sub{color:#515b6e;font-size:12px}
.glance{grid-template-columns:1fr;gap:8px}
.g-item{background:#f5f8fd;border:1px solid rgba(27,34,48,.08);font-size:12.5px;padding:10px 12px}
.g-item .no{background:#c8912f}
.g-foot{border-top:1px dashed rgba(27,34,48,.18);color:#515b6e}
.${SCROLL_CLS}{overflow-x:auto;-webkit-overflow-scrolling:touch;margin:10px 0}
.${SCROLL_CLS} table{margin:0;font-size:12.5px}
th{background:#f0f3f9;color:#515b6e;border-bottom:1px solid rgba(27,34,48,.14);padding:7px 9px}
td{border-bottom:1px solid rgba(27,34,48,.08);padding:7px 9px}
tr:hover td{background:#f5f8fd}
.bar-wrap{background:#e8edf5}
.kv{font-size:12.5px;color:#1b2230}
.tag{background:rgba(200,145,47,.14);color:#9a6c1c}
.tag.warn{background:rgba(229,72,77,.12);color:#e5484d}
summary{color:#9a6c1c}
.note{background:#f0f3f9;color:#515b6e;border:1px solid rgba(27,34,48,.08)}
.disc{background:rgba(255,255,255,.6);border:1px solid rgba(27,34,48,.10);color:#515b6e;padding:12px 14px}
[style*="8b96ab"],[style*="98a2b8"]{color:#6b7488 !important}
[style*="e06455"]{color:#e5484d !important}
[style*="4dbd7d"]{color:#18a058 !important}
[style*="EBA95C"]{color:#c8912f !important}
.bar[style*="EBA95C"]{background:#c8912f !important}
`

// 幂等：同源注入覆盖样式 + 给每个表格包横向滚动容器（宽表在表格区域内横滑，不撑爆整页）。
// 跨源 iframe 读 contentDocument 会抛 SecurityError，直接放弃覆盖、保持原样。
export function applyMobileReportTheme(frame: HTMLIFrameElement | null | undefined): void {
  if (!frame) return
  let doc: Document | null
  try {
    doc = frame.contentDocument
  } catch {
    return
  }
  if (!doc || !doc.head || !doc.body) return
  if (doc.getElementById(STYLE_ID)) return

  const style = doc.createElement('style')
  style.id = STYLE_ID
  style.textContent = CSS
  doc.head.appendChild(style)

  doc.querySelectorAll('table').forEach((t) => {
    if (t.parentElement?.classList.contains(SCROLL_CLS)) return
    const w = doc.createElement('div')
    w.className = SCROLL_CLS
    t.parentNode!.insertBefore(w, t)
    w.appendChild(t)
  })
}
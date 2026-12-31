/** 输入框随内容长高。border-box 下高度需补上边框，否则比内容矮 2px 会冒出滚动条。 */
export function growTextarea(el: HTMLTextAreaElement, max = 132) {
  el.style.height = 'auto'
  const cs = getComputedStyle(el)
  const borders = parseFloat(cs.borderTopWidth) + parseFloat(cs.borderBottomWidth)
  el.style.height = Math.min(el.scrollHeight + borders, max) + 'px'
}
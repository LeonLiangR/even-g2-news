import { CATEGORIES } from './config'
import type { CategoryKey, NewsFeedPayload } from './types'

export interface PhoneUIHandlers {
  onRefresh: () => Promise<void>
  onSelectCategory: (cat: CategoryKey) => void
  onSaveFeedUrl: (url: string) => Promise<void>
}

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

function pad2(n: number): string {
  return String(n).padStart(2, '0')
}

export class PhoneUI {
  private readonly root: HTMLElement
  private readonly handlers: PhoneUIHandlers
  private payload: NewsFeedPayload | null = null
  private category: CategoryKey = 'all'
  private feedUrl = ''
  private glassesConnected = false
  private widgetPreviewMode: 'card' | 'expanded' = 'card'
  private loading = false
  private statusMsg = 'SYNCING'
  private expandedItemIds = new Set<string>()

  constructor(root: HTMLElement, handlers: PhoneUIHandlers) {
    this.root = root
    this.handlers = handlers
  }

  setState(partial: {
    payload?: NewsFeedPayload | null
    category?: CategoryKey
    feedUrl?: string
    glassesConnected?: boolean
    loading?: boolean
    statusMsg?: string
  }): void {
    if (partial.payload !== undefined) this.payload = partial.payload
    if (partial.category !== undefined) this.category = partial.category
    if (partial.feedUrl !== undefined) this.feedUrl = partial.feedUrl
    if (partial.glassesConnected !== undefined) this.glassesConnected = partial.glassesConnected
    if (partial.loading !== undefined) this.loading = partial.loading
    if (partial.statusMsg !== undefined) this.statusMsg = partial.statusMsg
    this.render()
  }

  render(): void {
    const items = (this.payload?.items ?? []).filter(
      (item) => this.category === 'all' || item.category === this.category,
    )
    const w = this.payload?.widget

    const cardPreviewHtml = w
      ? `
        <div class="lens lens-card">
          <div class="lens-item">${escapeHtml(w.card1)}</div>
          <div class="lens-item">${escapeHtml(w.card2)}</div>
          <div class="lens-item">${escapeHtml(w.card3)}</div>
          <div class="lens-item">${escapeHtml(w.card4)}</div>
          ${w.card5 ? `<div class="lens-item">${escapeHtml(w.card5)}</div>` : ''}
        </div>
      `
      : '<div class="lens lens-card"><div class="lens-empty">SYNCING FEED...</div></div>'

    const expandedPreviewHtml = w
      ? `
        <div class="lens lens-expanded">
          <div class="lens-exp-item">${escapeHtml(w.exp1).replace(/\n/g, '<br/>')}</div>
          <div class="lens-exp-item">${escapeHtml(w.exp2).replace(/\n/g, '<br/>')}</div>
          <div class="lens-exp-item">${escapeHtml(w.exp3).replace(/\n/g, '<br/>')}</div>
          <div class="lens-exp-item">${escapeHtml(w.exp4).replace(/\n/g, '<br/>')}</div>
        </div>
      `
      : '<div class="lens lens-expanded"><div class="lens-empty">SYNCING FEED...</div></div>'

    const pillsHtml = CATEGORIES.map((c) => {
      const count =
        c.key === 'all'
          ? (this.payload?.items.length ?? 0)
          : (this.payload?.items.filter((i) => i.category === c.key).length ?? 0)
      return `
        <button class="pill ${c.key === this.category ? 'active' : ''}" data-cat="${c.key}">
          <span>${escapeHtml(c.short)}</span>
          <span class="pill-count">${pad2(count)}</span>
        </button>
      `
    }).join('')

    const listHtml = items.length
      ? items
          .map((item, idx) => {
            const isOpen = this.expandedItemIds.has(item.id)
            return `
              <article class="article ${isOpen ? 'open' : ''}" data-item-id="${escapeHtml(item.id)}">
                <div class="article-index">${pad2(idx + 1)}</div>
                <div class="article-main">
                  <div class="article-meta">
                    <span class="source-code">${escapeHtml(item.sourceCode || item.source)}</span>
                    <span class="dot-sep">·</span>
                    <span class="source-name">${escapeHtml(item.source)}</span>
                    <span class="article-time">${escapeHtml(item.publishedAt)}</span>
                  </div>
                  <h3 class="article-title">${escapeHtml(item.title)}</h3>
                  ${
                    isOpen
                      ? `<div class="article-body">
                           <p class="article-summary">${escapeHtml(item.summary)}</p>
                           ${
                             item.url
                               ? `<a class="read-link" href="${escapeHtml(item.url)}" target="_blank" rel="noopener noreferrer">阅读原文 ↗</a>`
                               : ''
                           }
                         </div>`
                      : ''
                  }
                </div>
              </article>
            `
          })
          .join('')
      : `<div class="empty-box">暂无内容</div>`

    const isLive = this.statusMsg === 'LIVE'
    this.root.innerHTML = `
      <div class="shell">
        <header class="masthead">
          <div class="masthead-left">
            <div class="eyebrow">
              <span class="status-dot ${this.loading ? 'pulsing' : isLive ? 'live' : ''}"></span>
              <span>EVEN G2 // ${this.glassesConnected ? 'LINKED' : 'PREVIEW'}</span>
              <span class="dot-sep">·</span>
              <span>${escapeHtml(this.payload?.updatedTime ?? '--:--')}</span>
            </div>
            <h1 class="brand">深度日报</h1>
          </div>
          <button id="btn-refresh" class="icon-pill" ${this.loading ? 'disabled' : ''}>
            <span class="refresh-glyph ${this.loading ? 'spin' : ''}">↻</span>
            <span>${this.loading ? '同步中' : '刷新'}</span>
          </button>
        </header>

        <section class="hardware-card">
          <div class="hardware-head">
            <div class="hardware-label">
              <span class="mono-tag">WAVEGUIDE</span>
              <span class="hardware-sub">看板实时预览</span>
            </div>
            <div class="segment">
              <button class="seg-btn ${this.widgetPreviewMode === 'card' ? 'active' : ''}" data-mode="card">卡片 4条</button>
              <button class="seg-btn ${this.widgetPreviewMode === 'expanded' ? 'active' : ''}" data-mode="expanded">展开摘要</button>
            </div>
          </div>

          <div class="lens-stage">
            ${this.widgetPreviewMode === 'card' ? cardPreviewHtml : expandedPreviewHtml}
          </div>

          <div class="gesture-grid">
            <div class="gesture-cell"><span class="g-key">滑动</span><span class="g-val">切条 / 翻页</span></div>
            <div class="gesture-cell"><span class="g-key">轻点</span><span class="g-val">看摘要 / 下篇</span></div>
            <div class="gesture-cell"><span class="g-key">双击</span><span class="g-val">返回 / 退出</span></div>
            <div class="gesture-cell"><span class="g-key">长按</span><span class="g-val">切源 / 刷新</span></div>
          </div>
        </section>

        <nav class="filter-bar" aria-label="信息源筛选">${pillsHtml}</nav>

        <section class="feed">${listHtml}</section>

        <details class="config-drawer">
          <summary>
            <span>数据源配置</span>
            <span class="mono-tag">JSON FEED</span>
          </summary>
          <div class="config-body">
            <label for="feed-url-input">自定义 news.json 地址（留空使用默认源）</label>
            <input id="feed-url-input" type="url" value="${escapeHtml(this.feedUrl)}" placeholder="https://leonliangr.github.io/even-g2-news/news.json" />
            <button id="btn-save-url" class="save-btn">保存并同步</button>
          </div>
        </details>
      </div>
    `

    this.bindEvents()
  }

  private bindEvents(): void {
    this.root.querySelector('#btn-refresh')?.addEventListener('click', () => {
      void this.handlers.onRefresh()
    })

    this.root.querySelectorAll<HTMLButtonElement>('.seg-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const mode = btn.dataset.mode === 'expanded' ? 'expanded' : 'card'
        this.widgetPreviewMode = mode
        this.render()
      })
    })

    this.root.querySelectorAll<HTMLButtonElement>('.pill').forEach((btn) => {
      btn.addEventListener('click', () => {
        const cat = (btn.dataset.cat ?? 'all') as CategoryKey
        this.handlers.onSelectCategory(cat)
      })
    })

    this.root.querySelectorAll<HTMLElement>('.article').forEach((el) => {
      el.addEventListener('click', (e) => {
        if ((e.target as HTMLElement).closest('a')) return
        const id = el.dataset.itemId
        if (!id) return
        if (this.expandedItemIds.has(id)) {
          this.expandedItemIds.delete(id)
        } else {
          this.expandedItemIds.add(id)
        }
        this.render()
      })
    })

    this.root.querySelector('#btn-save-url')?.addEventListener('click', () => {
      const input = this.root.querySelector<HTMLInputElement>('#feed-url-input')
      if (!input) return
      void this.handlers.onSaveFeedUrl(input.value.trim())
    })
  }
}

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

export class PhoneUI {
  private readonly root: HTMLElement
  private readonly handlers: PhoneUIHandlers
  private payload: NewsFeedPayload | null = null
  private category: CategoryKey = 'all'
  private feedUrl = ''
  private glassesConnected = false
  private widgetPreviewMode: 'card' | 'expanded' = 'card'
  private loading = false
  private statusMsg = '正在加载热点新闻...'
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
        <div class="g2-screen g2-card">
          <div class="g2-line g2-dim">${escapeHtml(w.cardHeader)}</div>
          <div class="g2-block">${escapeHtml(w.cardTech).replace(/\n/g, '<br/>')}</div>
          <div class="g2-block">${escapeHtml(w.cardFinance).replace(/\n/g, '<br/>')}</div>
          <div class="g2-block">${escapeHtml(w.cardSports).replace(/\n/g, '<br/>')}</div>
          <div class="g2-block">${escapeHtml(w.cardExtra).replace(/\n/g, '<br/>')}</div>
        </div>
      `
      : '<div class="g2-screen g2-card"><div class="g2-dim">等待数据...</div></div>'

    const expandedPreviewHtml = w
      ? `
        <div class="g2-screen g2-expanded">
          <div class="g2-line g2-dim">${escapeHtml(w.expHeader)}</div>
          <div class="g2-exp-block">${escapeHtml(w.expTech).replace(/\n/g, '<br/>')}</div>
          <div class="g2-exp-block">${escapeHtml(w.expFinance).replace(/\n/g, '<br/>')}</div>
          <div class="g2-exp-block">${escapeHtml(w.expSports).replace(/\n/g, '<br/>')}</div>
        </div>
      `
      : '<div class="g2-screen g2-expanded"><div class="g2-dim">等待数据...</div></div>'

    const tabsHtml = CATEGORIES.map(
      (c) =>
        `<button class="tab-btn ${c.key === this.category ? 'active' : ''}" data-cat="${c.key}">${escapeHtml(c.short)}</button>`,
    ).join('')

    const listHtml = items.length
      ? items
          .map((item) => {
            const isOpen = this.expandedItemIds.has(item.id)
            return `
              <article class="news-card ${isOpen ? 'open' : ''}" data-item-id="${escapeHtml(item.id)}">
                <div class="news-meta">
                  <span class="tag tag-${item.category}">${escapeHtml(item.categoryLabel)}</span>
                  <span class="source">${escapeHtml(item.source)}</span>
                  <span class="badge ${item.isImportant ? 'important' : ''}">${escapeHtml(item.badge)}</span>
                  <span class="time">${escapeHtml(item.publishedAt)}</span>
                </div>
                <h3 class="news-title">${escapeHtml(item.title)}</h3>
                ${
                  isOpen
                    ? `<p class="news-summary">${escapeHtml(item.summary)}</p>
                       <a class="news-link" href="${escapeHtml(item.url)}" target="_blank" rel="noopener noreferrer">查看原文 →</a>`
                    : `<p class="news-hint">点击展开摘要</p>`
                }
              </article>
            `
          })
          .join('')
      : `<div class="empty-state">${escapeHtml(this.statusMsg)}</div>`

    this.root.innerHTML = `
      <div class="container">
        <header class="topbar">
          <div>
            <h1>热点快讯 · Even G2</h1>
            <p class="subtitle">
              ${this.glassesConnected ? '● G2 眼镜已连接' : '○ 浏览器预览模式'}
              · ${this.payload ? `更新于 ${escapeHtml(this.payload.updatedAt)}` : escapeHtml(this.statusMsg)}
            </p>
          </div>
          <button id="btn-refresh" class="btn-primary" ${this.loading ? 'disabled' : ''}>
            ${this.loading ? '刷新中…' : '刷新'}
          </button>
        </header>

        <section class="panel">
          <div class="panel-head">
            <span class="panel-title">G2 看板实景模拟</span>
            <div class="seg">
              <button class="seg-btn ${this.widgetPreviewMode === 'card' ? 'active' : ''}" data-mode="card">卡片(仅标题)</button>
              <button class="seg-btn ${this.widgetPreviewMode === 'expanded' ? 'active' : ''}" data-mode="expanded">展开(看摘要)</button>
            </div>
          </div>
          <div class="g2-wrap">
            ${this.widgetPreviewMode === 'card' ? cardPreviewHtml : expandedPreviewHtml}
          </div>
          <p class="gesture-tip">
            眼镜插件操作：上下滑动选新闻 · 轻点看摘要 · 详情页下滑翻页/轻点下一条 · 双击返回 · 轻点长按呼出频道菜单
          </p>
        </section>

        <section class="tabs">${tabsHtml}</section>

        <section class="news-list">${listHtml}</section>

        <details class="settings-panel">
          <summary>数据源设置（GitHub Pages JSON）</summary>
          <div class="settings-body">
            <label for="feed-url-input">news.json 地址（留空自动读取默认源）</label>
            <input id="feed-url-input" type="url" value="${escapeHtml(this.feedUrl)}" placeholder="https://你的用户名.github.io/even-g2-news/news.json" />
            <button id="btn-save-url" class="btn-secondary">保存并刷新</button>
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

    this.root.querySelectorAll<HTMLButtonElement>('.tab-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const cat = (btn.dataset.cat ?? 'all') as CategoryKey
        this.handlers.onSelectCategory(cat)
      })
    })

    this.root.querySelectorAll<HTMLElement>('.news-card').forEach((card) => {
      card.addEventListener('click', (e) => {
        if ((e.target as HTMLElement).closest('a')) return
        const id = card.dataset.itemId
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

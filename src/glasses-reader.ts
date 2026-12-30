import {
  CreateStartUpPageContainer,
  MenuContainerProperty,
  MenuItemProperty,
  StartUpPageCreateResult,
  TextContainerProperty,
  TextContainerUpgrade,
  type EvenAppBridge,
  type EvenHubEvent,
} from '@evenrealities/even_hub_sdk'
import { measureTextWrap, pxTruncate } from '@evenrealities/pretext'
import { CATEGORIES, MENU_REFRESH_ID } from './config'
import type { CategoryKey, NewsFeedPayload, NewsItem } from './types'

type ReaderScreen = 'list' | 'detail'

const BODY_WIDTH = 552
const VISIBLE_LIST_ROWS = 7
const DETAIL_MAX_LINES = 8 // 8 * 27px = 216px inside 248px body container
const BLE_CALL_TIMEOUT_MS = 5000

// Hardware gesture debouncing tuned for G2 temple & R1 ring
const SAME_DIR_SCROLL_DEBOUNCE_MS = 260
const CHANGE_DIR_SCROLL_DEBOUNCE_MS = 50
const SCROLL_SUPPRESS_AFTER_TEXT_MS = 80
const TAP_COOLDOWN_MS = 220

function withTimeout<T>(promise: Promise<T>, label: string): Promise<T> {
  return Promise.race([
    promise,
    new Promise<never>((_, reject) => {
      setTimeout(() => reject(new Error(`BLE timeout: ${label}`)), BLE_CALL_TIMEOUT_MS)
    }),
  ])
}

/**
 * Pixel-accurate pagination using @evenrealities/pretext matching LVGL metrics.
 */
function paginateForG2(text: string, maxWidth: number, maxLines: number): string[] {
  const normalized = text.replace(/\r\n/g, '\n').trim()
  if (!normalized) return ['暂无内容']

  const paragraphs = normalized.split('\n')
  const wrappedLines: string[] = []

  for (const para of paragraphs) {
    if (!para.trim()) {
      wrappedLines.push('')
      continue
    }
    let rest = para
    while (rest.length > 0) {
      if (measureTextWrap(rest, maxWidth).lineCount <= 1) {
        wrappedLines.push(rest)
        break
      }
      let lo = 1
      let hi = rest.length
      while (lo < hi) {
        const mid = Math.ceil((lo + hi) / 2)
        if (measureTextWrap(rest.slice(0, mid), maxWidth).lineCount <= 1) {
          lo = mid
        } else {
          hi = mid - 1
        }
      }
      wrappedLines.push(rest.slice(0, lo))
      rest = rest.slice(lo).trimStart()
    }
  }

  const pages: string[] = []
  for (let i = 0; i < wrappedLines.length; i += maxLines) {
    const chunk = wrappedLines.slice(i, i + maxLines).join('\n').trim()
    if (chunk) pages.push(chunk)
  }
  return pages.length > 0 ? pages : ['暂无内容']
}

function buildContextMenu(): MenuContainerProperty {
  return new MenuContainerProperty({
    menuItems: [
      ...CATEGORIES.map(
        (c) => new MenuItemProperty({ itemID: c.menuId, itemName: c.menuLabel }),
      ),
      new MenuItemProperty({ itemID: MENU_REFRESH_ID, itemName: '刷新新闻' }),
    ],
  })
}

/**
 * Flicker-free Even G2 Interactive News Reader.
 *
 * Uses a single permanent 3-container startup page (invisible full-screen event layer +
 * dimmed header + bright main viewport) and updates ONLY via `textContainerUpgrade`,
 * avoiding `ListContainerProperty` multi-byte firmware rejections and page-rebuild flicker.
 */
export class G2NewsReader {
  private readonly bridge: EvenAppBridge
  private readonly onRequestRefresh: () => Promise<void>
  private readonly onCategoryChanged: (cat: CategoryKey) => void

  private payload: NewsFeedPayload | null = null
  private category: CategoryKey = 'all'
  private screen: ReaderScreen = 'list'
  /** 0 = channel switcher row, 1..N = news items */
  private cursorIndex = 1
  private detailPages: string[] = []
  private detailPageIndex = 0

  private started = false
  private lastRefreshAt = 0
  private lastTextUpdateAt = 0
  private lastScrollAt = 0
  private lastScrollDir: 'up' | 'down' | null = null
  private lastTapAt = 0

  private renderQueue: Promise<void> = Promise.resolve()
  private unsubscribe: (() => void) | null = null

  constructor(opts: {
    bridge: EvenAppBridge
    initialCategory: CategoryKey
    initialPayload?: NewsFeedPayload | null
    onRequestRefresh: () => Promise<void>
    onCategoryChanged: (cat: CategoryKey) => void
  }) {
    this.bridge = opts.bridge
    this.category = opts.initialCategory
    this.payload = opts.initialPayload ?? null
    this.onRequestRefresh = opts.onRequestRefresh
    this.onCategoryChanged = opts.onCategoryChanged
  }

  start(): void {
    if (this.unsubscribe) return
    this.unsubscribe = this.bridge.onEvenHubEvent((event) => {
      this.handleEvent(event)
    })
    this.enqueueRender(() => this.initStartupPage())
  }

  destroy(): void {
    this.unsubscribe?.()
    this.unsubscribe = null
  }

  setCategory(cat: CategoryKey): void {
    this.category = cat
    this.screen = 'list'
    this.cursorIndex = this.getFilteredItems().length > 0 ? 1 : 0
    this.onCategoryChanged(cat)
    this.enqueueRender(() => this.upgradeCurrentView())
  }

  updateFeed(payload: NewsFeedPayload): void {
    this.payload = payload
    this.lastRefreshAt = Date.now()
    const items = this.getFilteredItems()
    if (this.screen === 'detail') {
      const newsIdx = this.cursorIndex - 1
      if (newsIdx < 0 || newsIdx >= items.length) {
        this.screen = 'list'
        this.cursorIndex = items.length > 0 ? 1 : 0
      } else {
        this.prepareDetailPages(items[newsIdx])
      }
    } else if (this.cursorIndex > items.length) {
      this.cursorIndex = items.length > 0 ? 1 : 0
    } else if (this.cursorIndex === 0 && items.length > 0 && !this.started) {
      this.cursorIndex = 1
    }
    this.enqueueRender(() => this.upgradeCurrentView())
  }

  showError(message: string): void {
    if (this.payload && this.payload.items.length > 0) return
    this.enqueueRender(() => this.upgradeText('热点快讯 · 加载失败', `${message}\n轻点长按菜单可重试刷新`))
  }

  private getFilteredItems(): NewsItem[] {
    if (!this.payload) return []
    if (this.category === 'all') {
      return this.payload.items
    }
    return this.payload.items.filter((item) => item.category === this.category)
  }

  private getCategoryMeta() {
    return CATEGORIES.find((c) => c.key === this.category) ?? CATEGORIES[0]
  }

  private cycleCategory(): void {
    const idx = CATEGORIES.findIndex((c) => c.key === this.category)
    const next = CATEGORIES[(idx + 1) % CATEGORIES.length]
    this.setCategory(next.key)
  }

  private prepareDetailPages(item: NewsItem): void {
    const fullText = `${item.title}\n\n${item.summary}\n\n[下滑翻页 · 轻点下条 · 双击返回]`
    this.detailPages = paginateForG2(fullText, BODY_WIDTH, DETAIL_MAX_LINES)
    this.detailPageIndex = 0
  }

  private openDetailByNewsIndex(newsIdx: number): void {
    const items = this.getFilteredItems()
    if (!items.length) return
    const clamped = ((newsIdx % items.length) + items.length) % items.length
    this.cursorIndex = clamped + 1
    this.screen = 'detail'
    this.prepareDetailPages(items[clamped])
    this.enqueueRender(() => this.upgradeCurrentView())
  }

  private shouldIgnoreScroll(dir: 'up' | 'down'): boolean {
    const now = Date.now()
    if (now - this.lastTextUpdateAt < SCROLL_SUPPRESS_AFTER_TEXT_MS) return true
    if (now - this.lastTapAt < 110) return true
    const threshold =
      dir === this.lastScrollDir ? SAME_DIR_SCROLL_DEBOUNCE_MS : CHANGE_DIR_SCROLL_DEBOUNCE_MS
    if (now - this.lastScrollAt < threshold) return true
    this.lastScrollAt = now
    this.lastScrollDir = dir
    return false
  }

  private shouldIgnoreTap(): boolean {
    const now = Date.now()
    if (now - this.lastTapAt < TAP_COOLDOWN_MS) return true
    this.lastTapAt = now
    return false
  }

  private handleEvent(event: EvenHubEvent): void {
    // 1. Contextual menu (tap then long press)
    if (event.menuItemClickEvent) {
      const id = event.menuItemClickEvent.itemID ?? 0
      if (id === MENU_REFRESH_ID) {
        this.enqueueRender(() => this.upgradeText('热点快讯 · 刷新中', '正在拉取最新热点...'))
        void this.onRequestRefresh()
        return
      }
      const matched = CATEGORIES.find((c) => c.menuId === id)
      if (matched) {
        this.setCategory(matched.key)
      }
      return
    }

    // 2. Scroll events from invisible full-screen text capture layer
    if (event.textEvent) {
      const evType = event.textEvent.eventType ?? 0
      if (evType === 2) {
        if (this.shouldIgnoreScroll('down')) return
        this.handleScroll(1)
      } else if (evType === 1) {
        if (this.shouldIgnoreScroll('up')) return
        this.handleScroll(-1)
      }
      return
    }

    // 3. System events (single tap, double tap, lifecycle)
    if (event.sysEvent) {
      const evType = event.sysEvent.eventType ?? 0
      if (evType === 4) {
        if (Date.now() - this.lastRefreshAt > 5 * 60 * 1000) {
          void this.onRequestRefresh()
        }
        return
      }
      if (evType === 3) {
        if (this.shouldIgnoreTap()) return
        if (this.screen === 'detail') {
          this.screen = 'list'
          this.enqueueRender(() => this.upgradeCurrentView())
        } else {
          this.enqueueRender(async () => {
            await withTimeout(this.bridge.shutDownPageContainer(1), 'shutdown')
          })
        }
        return
      }
      if (evType === 0) {
        if (this.shouldIgnoreTap()) return
        this.handleSingleTap()
      }
    }
  }

  private handleScroll(delta: 1 | -1): void {
    const items = this.getFilteredItems()
    if (!items.length) return

    if (this.screen === 'list') {
      const totalRows = items.length + 1 // row 0 = channel switcher, 1..N = news items
      const next = Math.max(0, Math.min(totalRows - 1, this.cursorIndex + delta))
      if (next !== this.cursorIndex) {
        this.cursorIndex = next
        this.enqueueRender(() => this.upgradeCurrentView())
      }
      return
    }

    // Detail View: turn page, or move to adjacent news item
    const nextPage = this.detailPageIndex + delta
    if (nextPage >= 0 && nextPage < this.detailPages.length) {
      this.detailPageIndex = nextPage
      this.enqueueRender(() => this.upgradeCurrentView())
    } else {
      this.openDetailByNewsIndex(this.cursorIndex - 1 + delta)
    }
  }

  private handleSingleTap(): void {
    const items = this.getFilteredItems()
    if (!items.length) {
      void this.onRequestRefresh()
      return
    }
    if (this.screen === 'list') {
      if (this.cursorIndex === 0) {
        this.cycleCategory()
      } else {
        this.openDetailByNewsIndex(this.cursorIndex - 1)
      }
      return
    }
    // Detail View: next page, or jump to next news item
    const nextPage = this.detailPageIndex + 1
    if (nextPage < this.detailPages.length) {
      this.detailPageIndex = nextPage
      this.enqueueRender(() => this.upgradeCurrentView())
    } else {
      this.openDetailByNewsIndex(this.cursorIndex)
    }
  }

  private buildCurrentStrings(): { header: string; body: string } {
    const items = this.getFilteredItems()
    const meta = this.getCategoryMeta()

    if (!this.payload || !items.length) {
      return {
        header: `${meta.label}`,
        body: this.payload ? '当前频道暂无新闻' : '正在加载热点快讯...',
      }
    }

    if (this.screen === 'detail') {
      const newsIdx = Math.max(0, Math.min(items.length - 1, this.cursorIndex - 1))
      const item = items[newsIdx]
      const header = pxTruncate(
        `${item.source} · ${item.publishedAt}   第${newsIdx + 1}/${items.length}条  ${this.detailPageIndex + 1}/${this.detailPages.length}页`,
        BODY_WIDTH,
      )
      const body = (this.detailPages[this.detailPageIndex] ?? item.summary).slice(0, 1800)
      return { header, body }
    }

    // List View
    const nextCatIdx = (CATEGORIES.findIndex((c) => c.key === this.category) + 1) % CATEGORIES.length
    const allRows: string[] = [
      `频道：${meta.short}（轻点切到 ${CATEGORIES[nextCatIdx].short}）`,
      ...items.map((it) => it.title),
    ]

    const total = allRows.length
    const half = Math.floor(VISIBLE_LIST_ROWS / 2)
    const start = Math.max(0, Math.min(this.cursorIndex - half, Math.max(0, total - VISIBLE_LIST_ROWS)))
    const end = Math.min(total, start + VISIBLE_LIST_ROWS)

    const lines: string[] = []
    for (let i = start; i < end; i++) {
      const selected = i === this.cursorIndex
      const prefix = selected ? '▸ ' : '  '
      lines.push(pxTruncate(`${prefix}${allRows[i]}`, BODY_WIDTH))
    }

    const moreUp = start > 0 ? '▲' : ''
    const moreDown = end < total ? '▼' : ''
    const posStr =
      this.cursorIndex === 0
        ? `切频道`
        : `${this.cursorIndex}/${items.length}`
    const header = pxTruncate(
      `${meta.label} · ${posStr} ${moreUp}${moreDown}   轻点看摘要`,
      BODY_WIDTH,
    )

    return {
      header,
      body: lines.join('\n'),
    }
  }

  private enqueueRender(task: () => Promise<void>): void {
    this.renderQueue = this.renderQueue
      .then(task)
      .catch((err) => {
        console.warn('[G2NewsReader] render error:', err)
      })
  }

  private async initStartupPage(): Promise<void> {
    if (this.started) return
    const { header, body } = this.buildCurrentStrings()

    const eventLayer = new TextContainerProperty({
      xPosition: 0,
      yPosition: 0,
      width: 576,
      height: 288,
      borderWidth: 0,
      borderColor: 0,
      paddingLength: 0,
      containerID: 1,
      containerName: 'ev',
      content: ' ',
      isEventCapture: 1,
      zOrderIndex: 1,
    })

    const headerBox = new TextContainerProperty({
      xPosition: 12,
      yPosition: 2,
      width: BODY_WIDTH,
      height: 30,
      borderWidth: 0,
      borderColor: 0,
      paddingLength: 0,
      containerID: 2,
      containerName: 'hdr',
      content: header,
      textColor: 2,
      isEventCapture: 0,
      zOrderIndex: 2,
    })

    const bodyBox = new TextContainerProperty({
      xPosition: 12,
      yPosition: 36,
      width: BODY_WIDTH,
      height: 248,
      borderWidth: 0,
      borderColor: 0,
      paddingLength: 0,
      containerID: 3,
      containerName: 'body',
      content: body.slice(0, 950),
      textColor: 4,
      isEventCapture: 0,
      zOrderIndex: 3,
    })

    const rawRes = await withTimeout(
      this.bridge.createStartUpPageContainer(
        new CreateStartUpPageContainer({
          containerTotalNum: 3,
          textObject: [eventLayer, headerBox, bodyBox],
          menuObject: buildContextMenu(),
        }),
      ),
      'createStartUpPageContainer',
    )
    const normalized = StartUpPageCreateResult.normalize(rawRes)
    if (normalized === StartUpPageCreateResult.success) {
      this.started = true
      this.lastTextUpdateAt = Date.now()
    }
  }

  private async upgradeCurrentView(): Promise<void> {
    if (!this.started) {
      await this.initStartupPage()
      return
    }
    const { header, body } = this.buildCurrentStrings()
    await this.upgradeText(header, body)
  }

  private async upgradeText(header: string, body: string): Promise<void> {
    if (!this.started) {
      await this.initStartupPage()
      return
    }
    await withTimeout(
      this.bridge.textContainerUpgrade(
        new TextContainerUpgrade({
          containerID: 2,
          containerName: 'hdr',
          content: header.slice(0, 400),
          contentOffset: 0,
          contentLength: 0,
        }),
      ),
      'upgrade hdr',
    )
    await withTimeout(
      this.bridge.textContainerUpgrade(
        new TextContainerUpgrade({
          containerID: 3,
          containerName: 'body',
          content: body.slice(0, 1900),
          contentOffset: 0,
          contentLength: 0,
        }),
      ),
      'upgrade body',
    )
    this.lastTextUpdateAt = Date.now()
  }
}

import {
  CreateStartUpPageContainer,
  MenuContainerProperty,
  MenuItemProperty,
  RebuildPageContainer,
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

// Inner pixel dimensions accounting for paddingLength + borderWidth on both sides
const LIST_FOCUS_INNER_W = 548 // 568 - 2*(6+2) - safety
const LIST_SUB_INNER_W = 550   // 568 - 2*(6+1) - safety
const DETAIL_TITLE_INNER_W = 550
const DETAIL_BODY_INNER_W = 546 // 568 - 2*(8+1) - safety
const DETAIL_BODY_MAX_LINES = 5 // 5 * 27px = 135px inside 150px inner height
const BLE_CALL_TIMEOUT_MS = 5000

// Hardware gesture debounce tuned for G2 temple touchpad & R1 ring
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
 * Wrap text into exact LVGL lines matching @evenrealities/pretext metrics.
 */
function wrapLines(text: string, maxWidth: number): string[] {
  const normalized = text.replace(/\r\n/g, '\n').trim()
  if (!normalized) return []
  const paragraphs = normalized.split('\n')
  const out: string[] = []

  for (const para of paragraphs) {
    if (!para.trim()) {
      out.push('')
      continue
    }
    let rest = para
    while (rest.length > 0) {
      if (measureTextWrap(rest, maxWidth).lineCount <= 1) {
        out.push(rest)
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
      out.push(rest.slice(0, lo))
      rest = rest.slice(lo).trimStart()
    }
  }
  return out
}

function fitToLines(text: string, maxWidth: number, maxLines: number): string {
  const lines = wrapLines(text, maxWidth)
  if (lines.length <= maxLines) {
    return lines.join('\n') || ' '
  }
  const kept = lines.slice(0, maxLines)
  kept[maxLines - 1] = pxTruncate(`${kept[maxLines - 1]}…`, maxWidth)
  return kept.join('\n')
}

function paginateForG2(text: string, maxWidth: number, maxLines: number): string[] {
  const lines = wrapLines(text, maxWidth)
  if (!lines.length) return ['暂无摘要']
  const pages: string[] = []
  for (let i = 0; i < lines.length; i += maxLines) {
    const chunk = lines.slice(i, i + maxLines).join('\n').trim()
    if (chunk) pages.push(chunk)
  }
  return pages.length > 0 ? pages : ['暂无摘要']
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

function pad2(n: number): string {
  return String(n).padStart(2, '0')
}

/**
 * Even G2 Bordered-Card Editorial News Reader
 *
 * - List View: 3 distinct rounded-border cards (fixed top-focus architecture).
 *   Card 1 has a bright 2px focus frame; Cards 2 & 3 sit below with subtle dim frames.
 *   Swiping updates only via `textContainerUpgrade` (zero rebuild flicker).
 * - Detail View: split into a dedicated bright Title box + dedicated Summary box.
 *   Swiping turns pages (or switches article if single-page); single tap advances to
 *   the next article; double tap returns cleanly to the list.
 * - Source switching lives in the native G2 contextual menu (tap then long press).
 */
export class G2NewsReader {
  private readonly bridge: EvenAppBridge
  private readonly onRequestRefresh: () => Promise<void>
  private readonly onCategoryChanged: (cat: CategoryKey) => void

  private payload: NewsFeedPayload | null = null
  private category: CategoryKey = 'all'
  private screen: ReaderScreen = 'list'
  private renderedScreen: ReaderScreen | null = null
  private selectedIndex = 0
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
    this.enqueueRender(() => this.renderCurrentScreen())
  }

  destroy(): void {
    this.unsubscribe?.()
    this.unsubscribe = null
  }

  setCategory(cat: CategoryKey): void {
    this.category = cat
    this.screen = 'list'
    this.selectedIndex = 0
    this.onCategoryChanged(cat)
    this.enqueueRender(() => this.renderCurrentScreen())
  }

  updateFeed(payload: NewsFeedPayload): void {
    this.payload = payload
    this.lastRefreshAt = Date.now()
    const items = this.getFilteredItems()
    if (this.selectedIndex >= items.length) {
      this.selectedIndex = 0
    }
    if (this.screen === 'detail') {
      if (!items.length) {
        this.screen = 'list'
      } else {
        this.prepareDetailPages(items[this.selectedIndex])
      }
    }
    this.enqueueRender(() => this.renderCurrentScreen())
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

  private prepareDetailPages(item: NewsItem): void {
    this.detailPages = paginateForG2(item.summary, DETAIL_BODY_INNER_W, DETAIL_BODY_MAX_LINES)
    this.detailPageIndex = 0
  }

  private openDetail(index: number): void {
    const items = this.getFilteredItems()
    if (!items.length) return
    const clamped = ((index % items.length) + items.length) % items.length
    this.selectedIndex = clamped
    this.screen = 'detail'
    this.prepareDetailPages(items[clamped])
    this.enqueueRender(() => this.renderCurrentScreen())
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
    // 1. Native G2 contextual menu (tap then long press): switch source or refresh
    if (event.menuItemClickEvent) {
      const id = event.menuItemClickEvent.itemID ?? 0
      if (id === MENU_REFRESH_ID) {
        void this.onRequestRefresh()
        return
      }
      const matched = CATEGORIES.find((c) => c.menuId === id)
      if (matched) {
        this.setCategory(matched.key)
      }
      return
    }

    // 2. Scroll gestures (temple swipe up/down or R1 ring)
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

    // 3. System events (single tap, double tap, foreground)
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
          this.enqueueRender(() => this.renderCurrentScreen())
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
      const next = Math.max(0, Math.min(items.length - 1, this.selectedIndex + delta))
      if (next !== this.selectedIndex) {
        this.selectedIndex = next
        this.enqueueRender(() => this.renderCurrentScreen())
      }
      return
    }

    // Detail View: turn summary pages when multi-page; switch article when single-page
    if (this.detailPages.length > 1) {
      const nextPage = Math.max(0, Math.min(this.detailPages.length - 1, this.detailPageIndex + delta))
      if (nextPage !== this.detailPageIndex) {
        this.detailPageIndex = nextPage
        this.enqueueRender(() => this.renderCurrentScreen())
      }
    } else {
      this.openDetail(this.selectedIndex + delta)
    }
  }

  private handleSingleTap(): void {
    const items = this.getFilteredItems()
    if (!items.length) {
      void this.onRequestRefresh()
      return
    }
    if (this.screen === 'list') {
      this.openDetail(this.selectedIndex)
      return
    }
    // Detail View: effortless single-tap to read the next article's summary
    this.openDetail(this.selectedIndex + 1)
  }

  private enqueueRender(task: () => Promise<void>): void {
    this.renderQueue = this.renderQueue
      .then(task)
      .catch((err) => {
        console.warn('[G2NewsReader] render error:', err)
      })
  }

  private getListSlotContents(): { hdr: string; c1: string; c2: string; c3: string } {
    const items = this.getFilteredItems()
    const meta = this.getCategoryMeta()
    if (!items.length) {
      return {
        hdr: pxTruncate(`${meta.label}   ·   长按菜单刷新`, 556),
        c1: this.payload ? '当前频道暂无深度文章' : '正在加载深度资讯...',
        c2: ' ',
        c3: ' ',
      }
    }

    const idx = Math.max(0, Math.min(items.length - 1, this.selectedIndex))
    const cur = items[idx]
    const next1 = items[idx + 1]
    const next2 = items[idx + 2]

    const hdr = pxTruncate(
      `${meta.label} · ${pad2(idx + 1)}/${pad2(items.length)} · ${cur.source}    轻点摘要 · 长按切源`,
      556,
    )
    const c1 = fitToLines(cur.title, LIST_FOCUS_INNER_W, 2)
    const c2 = next1 ? fitToLines(next1.title, LIST_SUB_INNER_W, 2) : '— 已到底部 —'
    const c3 = next2 ? fitToLines(next2.title, LIST_SUB_INNER_W, 2) : ' '
    return { hdr, c1, c2, c3 }
  }

  private getDetailSlotContents(): { hdr: string; title: string; body: string } {
    const items = this.getFilteredItems()
    const idx = Math.max(0, Math.min(items.length - 1, this.selectedIndex))
    const item = items[idx]
    if (!item) {
      return { hdr: '深度阅读', title: '暂无内容', body: '双击返回列表' }
    }
    const pagePart =
      this.detailPages.length > 1
        ? `第${this.detailPageIndex + 1}/${this.detailPages.length}页 · 滑翻页`
        : `轻点下篇 · 双击返回`
    const hdr = pxTruncate(
      `${item.source} · ${pad2(idx + 1)}/${pad2(items.length)}   ${pagePart}`,
      556,
    )
    const title = fitToLines(item.title, DETAIL_TITLE_INNER_W, 2)
    const body = (this.detailPages[this.detailPageIndex] ?? item.summary).slice(0, 1500) || ' '
    return { hdr, title, body }
  }

  private async renderCurrentScreen(): Promise<void> {
    if (this.screen === 'detail') {
      await this.renderDetailScreen()
    } else {
      await this.renderListScreen()
    }
  }

  private async upgrade(containerID: number, containerName: string, content: string): Promise<void> {
    await withTimeout(
      this.bridge.textContainerUpgrade(
        new TextContainerUpgrade({
          containerID,
          containerName,
          content: content || ' ',
          contentOffset: 0,
          contentLength: 0,
        }),
      ),
      `upgrade ${containerName}`,
    )
  }

  private async renderListScreen(): Promise<void> {
    const { hdr, c1, c2, c3 } = this.getListSlotContents()

    if (this.started && this.renderedScreen === 'list') {
      await this.upgrade(2, 'lhdr', hdr)
      await this.upgrade(3, 'lc1', c1)
      await this.upgrade(4, 'lc2', c2)
      await this.upgrade(5, 'lc3', c3)
      this.lastTextUpdateAt = Date.now()
      return
    }

    const containers: TextContainerProperty[] = [
      new TextContainerProperty({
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
      }),
      new TextContainerProperty({
        xPosition: 8,
        yPosition: 0,
        width: 560,
        height: 28,
        borderWidth: 0,
        borderColor: 0,
        paddingLength: 0,
        containerID: 2,
        containerName: 'lhdr',
        content: hdr,
        textColor: 2,
        isEventCapture: 0,
        zOrderIndex: 2,
      }),
      new TextContainerProperty({
        xPosition: 4,
        yPosition: 32,
        width: 568,
        height: 80,
        borderWidth: 2,
        borderColor: 15,
        borderRadius: 6,
        paddingLength: 6,
        containerID: 3,
        containerName: 'lc1',
        content: c1,
        textColor: 4,
        isEventCapture: 0,
        zOrderIndex: 3,
      }),
      new TextContainerProperty({
        xPosition: 4,
        yPosition: 120,
        width: 568,
        height: 76,
        borderWidth: 1,
        borderColor: 5,
        borderRadius: 6,
        paddingLength: 6,
        containerID: 4,
        containerName: 'lc2',
        content: c2,
        textColor: 2,
        isEventCapture: 0,
        zOrderIndex: 4,
      }),
      new TextContainerProperty({
        xPosition: 4,
        yPosition: 204,
        width: 568,
        height: 76,
        borderWidth: 1,
        borderColor: 3,
        borderRadius: 6,
        paddingLength: 6,
        containerID: 5,
        containerName: 'lc3',
        content: c3,
        textColor: 2,
        isEventCapture: 0,
        zOrderIndex: 5,
      }),
    ]

    await this.pushFullLayout(containers, 'list')
  }

  private async renderDetailScreen(): Promise<void> {
    const { hdr, title, body } = this.getDetailSlotContents()

    if (this.started && this.renderedScreen === 'detail') {
      await this.upgrade(2, 'dhdr', hdr)
      await this.upgrade(3, 'dtitle', title)
      await this.upgrade(4, 'dbody', body)
      this.lastTextUpdateAt = Date.now()
      return
    }

    const containers: TextContainerProperty[] = [
      new TextContainerProperty({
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
      }),
      new TextContainerProperty({
        xPosition: 8,
        yPosition: 0,
        width: 560,
        height: 28,
        borderWidth: 0,
        borderColor: 0,
        paddingLength: 0,
        containerID: 2,
        containerName: 'dhdr',
        content: hdr,
        textColor: 2,
        isEventCapture: 0,
        zOrderIndex: 2,
      }),
      new TextContainerProperty({
        xPosition: 4,
        yPosition: 32,
        width: 568,
        height: 74,
        borderWidth: 1,
        borderColor: 12,
        borderRadius: 6,
        paddingLength: 6,
        containerID: 3,
        containerName: 'dtitle',
        content: title,
        textColor: 4,
        isEventCapture: 0,
        zOrderIndex: 3,
      }),
      new TextContainerProperty({
        xPosition: 4,
        yPosition: 114,
        width: 568,
        height: 168,
        borderWidth: 1,
        borderColor: 5,
        borderRadius: 6,
        paddingLength: 8,
        containerID: 4,
        containerName: 'dbody',
        content: body,
        textColor: 4,
        isEventCapture: 0,
        zOrderIndex: 4,
      }),
    ]

    await this.pushFullLayout(containers, 'detail')
  }

  private async pushFullLayout(
    textObject: TextContainerProperty[],
    targetScreen: ReaderScreen,
  ): Promise<void> {
    const payload = {
      containerTotalNum: textObject.length,
      textObject,
      menuObject: buildContextMenu(),
    }

    if (!this.started) {
      const rawRes = await withTimeout(
        this.bridge.createStartUpPageContainer(new CreateStartUpPageContainer(payload)),
        'createStartUpPageContainer',
      )
      if (StartUpPageCreateResult.normalize(rawRes) === StartUpPageCreateResult.success) {
        this.started = true
        this.renderedScreen = targetScreen
        this.lastTextUpdateAt = Date.now()
      }
      return
    }

    const ok = await withTimeout(
      this.bridge.rebuildPageContainer(new RebuildPageContainer(payload)),
      `rebuild ${targetScreen}`,
    )
    if (ok) {
      this.renderedScreen = targetScreen
      this.lastTextUpdateAt = Date.now()
    }
  }
}

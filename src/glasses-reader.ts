import {
  CreateStartUpPageContainer,
  MenuContainerProperty,
  MenuItemProperty,
  OsEventTypeList,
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

const BODY_WIDTH = 556 // 576 - 2*10 margins
const BODY_MAX_LINES = 9 // 9 * 27px = 243px inside 250px container (zero overflow)
const LIST_ITEM_MAX_LINES = 2
const BLE_CALL_TIMEOUT_MS = 5000

// Hardware gesture debouncing tuned for G2 temple touchpad & R1 ring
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
 * Wrap text into pixel-accurate LVGL lines matching @evenrealities/pretext.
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

/**
 * Compute a pixel-exact single-line horizontal divider rule (`───...`) that spans
 * BODY_WIDTH cleanly without ever wrapping onto a second line.
 */
let cachedDivider: string | null = null
function getDividerRule(): string {
  if (cachedDivider) return cachedDivider
  let lo = 8
  let hi = 80
  while (lo < hi) {
    const mid = Math.ceil((lo + hi) / 2)
    if (measureTextWrap('─'.repeat(mid), BODY_WIDTH - 4).lineCount <= 1) {
      lo = mid
    } else {
      hi = mid - 1
    }
  }
  cachedDivider = '─'.repeat(Math.max(8, lo))
  return cachedDivider
}

/**
 * Format a single list headline to naturally take 1 line when short or 2 lines when long.
 */
function formatListItemLines(title: string, selected: boolean): string[] {
  const firstPrefix = selected ? '> ' : '  '
  const contPrefix = '  '
  const prefixW = measureTextWrap('> ', BODY_WIDTH).lineWidths[0] ?? 20
  const innerW = BODY_WIDTH - prefixW - 4

  const wrapped = wrapLines(title, innerW)
  if (!wrapped.length) return [`${firstPrefix}(无标题)`]

  if (wrapped.length <= LIST_ITEM_MAX_LINES) {
    return wrapped.map((line, i) => `${i === 0 ? firstPrefix : contPrefix}${line}`)
  }

  const kept = wrapped.slice(0, LIST_ITEM_MAX_LINES)
  kept[LIST_ITEM_MAX_LINES - 1] = pxTruncate(`${kept[LIST_ITEM_MAX_LINES - 1]}…`, innerW)
  return kept.map((line, i) => `${i === 0 ? firstPrefix : contPrefix}${line}`)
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
 * Adaptive Divider-Separated Editorial News Reader for Even G2
 *
 * - Single permanent 3-container page (`ev` + `hdr` + `body`) shared by BOTH
 *   List View and Detail View -> ZERO `rebuildPageContainer`, ZERO screen flicker!
 * - List View: Titles naturally occupy 1 line (if short) or 2 lines (if long),
 *   separated by clean hairline `───` dividers. Swiping moves the `> ` cursor
 *   item-by-item within the current viewport and only scrolls the list when the
 *   cursor reaches the top/bottom edge.
 * - Detail View: Adaptive 1-or-2-line title immediately followed by `───` divider
 *   and summary body (automatically giving 1-line titles an extra line of summary!).
 */
export class G2NewsReader {
  private readonly bridge: EvenAppBridge
  private readonly onRequestRefresh: () => Promise<void>
  private readonly onCategoryChanged: (cat: CategoryKey) => void

  private payload: NewsFeedPayload | null = null
  private category: CategoryKey = 'all'
  private screen: ReaderScreen = 'list'
  private selectedIndex = 0
  private viewportStart = 0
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
    this.selectedIndex = 0
    this.viewportStart = 0
    this.onCategoryChanged(cat)
    this.enqueueRender(() => this.upgradeCurrentView())
  }

  updateFeed(payload: NewsFeedPayload): void {
    this.payload = payload
    this.lastRefreshAt = Date.now()
    const items = this.getFilteredItems()
    if (this.selectedIndex >= items.length) {
      this.selectedIndex = 0
      this.viewportStart = 0
    }
    if (this.screen === 'detail') {
      if (!items.length) {
        this.screen = 'list'
      } else {
        this.prepareDetailPages(items[this.selectedIndex])
      }
    }
    this.enqueueRender(() => this.upgradeCurrentView())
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

  /**
   * Paginate Detail View with adaptive title lines:
   * Page 1 starts with [Title (1 or 2 lines), Divider (1 line), Summary...].
   * Subsequent pages (if summary is long) get all 9 lines for summary text.
   */
  private prepareDetailPages(item: NewsItem): void {
    const titleLines = wrapLines(item.title, BODY_WIDTH).slice(0, 2)
    if (titleLines.length === 2 && wrapLines(item.title, BODY_WIDTH).length > 2) {
      titleLines[1] = pxTruncate(`${titleLines[1]}…`, BODY_WIDTH)
    }
    const divider = getDividerRule()
    const summaryLines = wrapLines(item.summary, BODY_WIDTH)

    const firstPagePrefix = [...titleLines, divider]
    const firstPageSummarySlots = Math.max(1, BODY_MAX_LINES - firstPagePrefix.length)

    const pages: string[] = []
    if (summaryLines.length <= firstPageSummarySlots) {
      pages.push([...firstPagePrefix, ...summaryLines].join('\n'))
    } else {
      pages.push([...firstPagePrefix, ...summaryLines.slice(0, firstPageSummarySlots)].join('\n'))
      let offset = firstPageSummarySlots
      while (offset < summaryLines.length) {
        pages.push(summaryLines.slice(offset, offset + BODY_MAX_LINES).join('\n'))
        offset += BODY_MAX_LINES
      }
    }

    this.detailPages = pages.length ? pages : [item.title]
    this.detailPageIndex = 0
  }

  private openDetail(index: number): void {
    const items = this.getFilteredItems()
    if (!items.length) return
    const clamped = ((index % items.length) + items.length) % items.length
    this.selectedIndex = clamped
    this.ensureSelectedVisible(items)
    this.screen = 'detail'
    this.prepareDetailPages(items[clamped])
    this.enqueueRender(() => this.upgradeCurrentView())
  }

  private itemLineCount(item: NewsItem): number {
    return formatListItemLines(item.title, false).length
  }

  /**
   * Compute how many consecutive items starting from `start` fit inside BODY_MAX_LINES
   * when separated by 1-line hairline dividers.
   */
  private computeVisibleEnd(items: NewsItem[], start: number): number {
    let used = 0
    let idx = start
    while (idx < items.length) {
      const need = this.itemLineCount(items[idx]) + (idx > start ? 1 : 0)
      if (used + need > BODY_MAX_LINES) {
        if (idx === start) {
          // Always show at least 1 item even if unexpectedly tall
          idx++
        }
        break
      }
      used += need
      idx++
    }
    return idx // exclusive
  }

  /**
   * Keep viewport rock-steady while `selectedIndex` moves between already-visible items;
   * only shift `viewportStart` minimally when the cursor moves past the top or bottom edge.
   */
  private ensureSelectedVisible(items: NewsItem[]): void {
    if (!items.length) {
      this.viewportStart = 0
      return
    }
    this.viewportStart = Math.max(0, Math.min(this.viewportStart, items.length - 1))
    if (this.selectedIndex < this.viewportStart) {
      this.viewportStart = this.selectedIndex
      return
    }
    while (this.viewportStart < this.selectedIndex) {
      const end = this.computeVisibleEnd(items, this.viewportStart)
      if (this.selectedIndex < end) {
        return
      }
      this.viewportStart++
    }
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

    // 2. Unified gesture routing (handles both textEvent and sysEvent seamlessly)
    const ev = event.textEvent ?? event.sysEvent
    if (!ev) return
    const evType = ev.eventType ?? OsEventTypeList.CLICK_EVENT

    if (evType === OsEventTypeList.FOREGROUND_ENTER_EVENT) {
      if (Date.now() - this.lastRefreshAt > 5 * 60 * 1000) {
        void this.onRequestRefresh()
      }
      return
    }

    if (evType === OsEventTypeList.SCROLL_BOTTOM_EVENT) {
      if (this.shouldIgnoreScroll('down')) return
      this.handleScroll(1)
      return
    }

    if (evType === OsEventTypeList.SCROLL_TOP_EVENT) {
      if (this.shouldIgnoreScroll('up')) return
      this.handleScroll(-1)
      return
    }

    if (evType === OsEventTypeList.DOUBLE_CLICK_EVENT) {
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

    if (evType === OsEventTypeList.CLICK_EVENT) {
      if (this.shouldIgnoreTap()) return
      this.handleSingleTap()
    }
  }

  private handleScroll(delta: 1 | -1): void {
    const items = this.getFilteredItems()
    if (!items.length) return

    if (this.screen === 'list') {
      const next = Math.max(0, Math.min(items.length - 1, this.selectedIndex + delta))
      if (next !== this.selectedIndex) {
        this.selectedIndex = next
        this.ensureSelectedVisible(items)
        this.enqueueRender(() => this.upgradeCurrentView())
      }
      return
    }

    // Detail View: turn pages if multi-page; switch article if single-page
    if (this.detailPages.length > 1) {
      const nextPage = Math.max(0, Math.min(this.detailPages.length - 1, this.detailPageIndex + delta))
      if (nextPage !== this.detailPageIndex) {
        this.detailPageIndex = nextPage
        this.enqueueRender(() => this.upgradeCurrentView())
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
    // Detail View: single tap jumps straight to the next article's summary
    this.openDetail(this.selectedIndex + 1)
  }

  private buildCurrentStrings(): { header: string; body: string } {
    const items = this.getFilteredItems()
    const meta = this.getCategoryMeta()

    if (!items.length) {
      return {
        header: pxTruncate(`${meta.label}   长按菜单刷新`, BODY_WIDTH),
        body: this.payload ? '当前频道暂无深度文章' : '正在加载深度资讯...',
      }
    }

    const idx = Math.max(0, Math.min(items.length - 1, this.selectedIndex))
    const cur = items[idx]

    if (this.screen === 'detail') {
      const pageHint =
        this.detailPages.length > 1
          ? `第${this.detailPageIndex + 1}/${this.detailPages.length}页 · 滑翻页`
          : `轻点下篇 · 双击返回`
      const header = pxTruncate(
        `${cur.source} · ${pad2(idx + 1)}/${pad2(items.length)}   ${pageHint}`,
        BODY_WIDTH,
      )
      const body = (this.detailPages[this.detailPageIndex] ?? cur.summary).slice(0, 1800)
      return { header, body }
    }

    // List View: adaptive 1-or-2-line items separated by hairline dividers
    this.ensureSelectedVisible(items)
    const end = this.computeVisibleEnd(items, this.viewportStart)
    const divider = getDividerRule()

    const lines: string[] = []
    for (let i = this.viewportStart; i < end; i++) {
      if (i > this.viewportStart) {
        lines.push(divider)
      }
      lines.push(...formatListItemLines(items[i].title, i === idx))
    }

    const arrows = `${this.viewportStart > 0 ? '▲' : ''}${end < items.length ? '▼' : ''}`
    const header = pxTruncate(
      `${meta.label} · ${pad2(idx + 1)}/${pad2(items.length)} · ${cur.source} ${arrows}  轻点摘要`,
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
        xPosition: 10,
        yPosition: 2,
        width: BODY_WIDTH,
        height: 28,
        borderWidth: 0,
        borderColor: 0,
        paddingLength: 0,
        containerID: 2,
        containerName: 'hdr',
        content: header,
        textColor: 2,
        isEventCapture: 0,
        zOrderIndex: 2,
      }),
      new TextContainerProperty({
        xPosition: 10,
        yPosition: 36,
        width: BODY_WIDTH,
        height: 250,
        borderWidth: 0,
        borderColor: 0,
        paddingLength: 0,
        containerID: 3,
        containerName: 'body',
        content: body.slice(0, 950),
        textColor: 4,
        isEventCapture: 0,
        zOrderIndex: 3,
      }),
    ]

    const rawRes = await withTimeout(
      this.bridge.createStartUpPageContainer(
        new CreateStartUpPageContainer({
          containerTotalNum: 3,
          textObject: containers,
          menuObject: buildContextMenu(),
        }),
      ),
      'createStartUpPageContainer',
    )
    if (StartUpPageCreateResult.normalize(rawRes) === StartUpPageCreateResult.success) {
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

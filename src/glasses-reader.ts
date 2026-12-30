import {
  CreateStartUpPageContainer,
  ListContainerProperty,
  ListItemContainerProperty,
  MenuContainerProperty,
  MenuItemProperty,
  RebuildPageContainer,
  StartUpPageCreateResult,
  TextContainerProperty,
  type EvenAppBridge,
  type EvenHubEvent,
} from '@evenrealities/even_hub_sdk'
import { measureTextWrap, pxTruncate } from '@evenrealities/pretext'
import { CATEGORIES, MENU_REFRESH_ID, categoryShortTag } from './config'
import type { CategoryKey, NewsFeedPayload, NewsItem } from './types'

type ReaderScreen = 'list' | 'detail'

const LIST_MAX_ITEMS = 19 // +1 channel switch row = 20 max list items
const DETAIL_INNER_WIDTH = 556 // 568 - 2*6 padding
const DETAIL_MAX_LINES = 8 // 8 * 27px = 216px, cleanly inside 236px inner height
const BLE_CALL_TIMEOUT_MS = 6000

function withTimeout<T>(promise: Promise<T>, label: string): Promise<T> {
  return Promise.race([
    promise,
    new Promise<never>((_, reject) => {
      setTimeout(() => reject(new Error(`BLE timeout: ${label}`)), BLE_CALL_TIMEOUT_MS)
    }),
  ])
}

/**
 * Split long CJK/mixed text into pixel-accurate pages using @evenrealities/pretext
 * so every page fits cleanly inside the G2 detail text container with zero clipping.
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
      const m = measureTextWrap(rest, maxWidth)
      if (m.lineCount <= 1) {
        wrappedLines.push(rest)
        break
      }
      // Binary search longest prefix that fits on 1 line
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
  const items = [
    ...CATEGORIES.map(
      (c) => new MenuItemProperty({ itemID: c.menuId, itemName: c.menuLabel }),
    ),
    new MenuItemProperty({ itemID: MENU_REFRESH_ID, itemName: '刷新新闻' }),
  ]
  return new MenuContainerProperty({ menuItems: items })
}

export class G2NewsReader {
  private readonly bridge: EvenAppBridge
  private readonly onRequestRefresh: () => Promise<void>
  private readonly onCategoryChanged: (cat: CategoryKey) => void

  private payload: NewsFeedPayload | null = null
  private category: CategoryKey = 'all'
  private screen: ReaderScreen = 'list'
  private selectedIndex = 0
  private detailPages: string[] = []
  private detailPageIndex = 0
  private started = false
  private lastRefreshAt = 0
  private renderQueue: Promise<void> = Promise.resolve()
  private unsubscribe: (() => void) | null = null

  constructor(opts: {
    bridge: EvenAppBridge
    initialCategory: CategoryKey
    onRequestRefresh: () => Promise<void>
    onCategoryChanged: (cat: CategoryKey) => void
  }) {
    this.bridge = opts.bridge
    this.category = opts.initialCategory
    this.onRequestRefresh = opts.onRequestRefresh
    this.onCategoryChanged = opts.onCategoryChanged
  }

  start(): void {
    if (this.unsubscribe) return
    this.unsubscribe = this.bridge.onEvenHubEvent((event) => {
      this.handleEvent(event)
    })
    this.enqueueRender(() => this.renderLoading('正在加载热点快讯...'))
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
    if (this.payload) {
      this.enqueueRender(() => this.renderCurrentScreen())
    }
  }

  updateFeed(payload: NewsFeedPayload): void {
    this.payload = payload
    this.lastRefreshAt = Date.now()
    if (this.screen === 'detail') {
      const items = this.getFilteredItems()
      if (this.selectedIndex >= items.length) {
        this.screen = 'list'
        this.selectedIndex = 0
      } else {
        this.prepareDetailPages(items[this.selectedIndex])
      }
    }
    this.enqueueRender(() => this.renderCurrentScreen())
  }

  showError(message: string): void {
    if (this.payload) return // Keep showing last good data if available
    this.enqueueRender(() => this.renderLoading(`加载失败：${message}\n请检查网络后刷新`))
  }

  private getFilteredItems(): NewsItem[] {
    if (!this.payload) return []
    if (this.category === 'all') {
      return this.payload.items.slice(0, LIST_MAX_ITEMS)
    }
    return this.payload.items
      .filter((item) => item.category === this.category)
      .slice(0, LIST_MAX_ITEMS)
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
    const fullText = `${item.title}\n\n${item.summary}\n\n[下滑翻页 · 单击下条 · 双击返回]`
    this.detailPages = paginateForG2(fullText, DETAIL_INNER_WIDTH, DETAIL_MAX_LINES)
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

  private handleEvent(event: EvenHubEvent): void {
    // 1. Contextual menu click (works from any screen)
    if (event.menuItemClickEvent) {
      const id = event.menuItemClickEvent.itemID ?? 0
      if (id === MENU_REFRESH_ID) {
        this.enqueueRender(() => this.renderLoading('正在刷新最新热点...'))
        void this.onRequestRefresh()
        return
      }
      const matched = CATEGORIES.find((c) => c.menuId === id)
      if (matched) {
        this.setCategory(matched.key)
      }
      return
    }

    // 2. List click event (List View)
    if (event.listEvent && this.screen === 'list') {
      const idx = event.listEvent.currentSelectItemIndex ?? 0
      if (idx === 0) {
        this.cycleCategory()
      } else {
        this.openDetail(idx - 1)
      }
      return
    }

    // 3. Text scroll event (Detail View)
    if (event.textEvent && this.screen === 'detail') {
      const evType = event.textEvent.eventType ?? 0
      if (evType === 2) {
        // Swipe down -> next page or next item
        this.advanceDetail(1)
      } else if (evType === 1) {
        // Swipe up -> prev page or prev item
        this.advanceDetail(-1)
      }
      return
    }

    // 4. System events (click, double click, lifecycle)
    if (event.sysEvent) {
      const evType = event.sysEvent.eventType ?? 0
      if (evType === 4) {
        // FOREGROUND_ENTER_EVENT: refresh if stale (> 5 min)
        if (Date.now() - this.lastRefreshAt > 5 * 60 * 1000) {
          void this.onRequestRefresh()
        }
        return
      }
      if (evType === 3) {
        // DOUBLE_CLICK_EVENT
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
      if (evType === 0 && this.screen === 'detail') {
        // Single press on Detail View -> next page or next news item
        this.advanceDetail(1)
      }
    }
  }

  private advanceDetail(delta: 1 | -1): void {
    const items = this.getFilteredItems()
    if (!items.length) return
    const nextPage = this.detailPageIndex + delta
    if (nextPage >= 0 && nextPage < this.detailPages.length) {
      this.detailPageIndex = nextPage
      this.enqueueRender(() => this.renderCurrentScreen())
    } else {
      this.openDetail(this.selectedIndex + delta)
    }
  }

  private enqueueRender(task: () => Promise<void>): void {
    this.renderQueue = this.renderQueue
      .then(task)
      .catch((err) => {
        console.warn('[G2NewsReader] render error:', err)
      })
  }

  private async pushPage(payload: {
    containerTotalNum: number
    textObject?: TextContainerProperty[]
    listObject?: ListContainerProperty[]
    menuObject?: MenuContainerProperty
  }): Promise<void> {
    if (!this.started) {
      const res = await withTimeout(
        this.bridge.createStartUpPageContainer(new CreateStartUpPageContainer(payload)),
        'createStartUpPageContainer',
      )
      if (res === StartUpPageCreateResult.success || res === 0) {
        this.started = true
      }
    } else {
      await withTimeout(
        this.bridge.rebuildPageContainer(new RebuildPageContainer(payload)),
        'rebuildPageContainer',
      )
    }
  }

  private async renderLoading(message: string): Promise<void> {
    const box = new TextContainerProperty({
      xPosition: 12,
      yPosition: 16,
      width: 552,
      height: 256,
      borderWidth: 0,
      borderColor: 0,
      paddingLength: 8,
      containerID: 1,
      containerName: 'loading',
      content: message,
      textColor: 4,
      isEventCapture: 1,
    })
    await this.pushPage({
      containerTotalNum: 1,
      textObject: [box],
      menuObject: buildContextMenu(),
    })
  }

  private async renderCurrentScreen(): Promise<void> {
    if (!this.payload) {
      await this.renderLoading('暂无新闻数据')
      return
    }
    if (this.screen === 'detail') {
      await this.renderDetailView()
    } else {
      await this.renderListView()
    }
  }

  private async renderListView(): Promise<void> {
    const items = this.getFilteredItems()
    const meta = this.getCategoryMeta()
    const updated = this.payload?.updatedTime ?? '--:--'

    const headerText = pxTruncate(
      `${meta.label} (${items.length}) · ${updated}   轻点读摘要`,
      556,
    )

    const header = new TextContainerProperty({
      xPosition: 10,
      yPosition: 2,
      width: 556,
      height: 32,
      borderWidth: 0,
      borderColor: 0,
      paddingLength: 0,
      containerID: 1,
      containerName: 'hdr',
      content: headerText,
      textColor: 2,
      isEventCapture: 0,
    })

    const nextIdx = (CATEGORIES.findIndex((c) => c.key === this.category) + 1) % CATEGORIES.length
    const switchRow = pxTruncate(
      `▶ 频道：${meta.short}（点此切到 ${CATEGORIES[nextIdx].short}）`,
      540,
    )

    const itemNames: string[] = [switchRow]
    for (const item of items) {
      const prefix =
        this.category === 'all'
          ? `[${categoryShortTag(item.category)}] `
          : `[${item.badge || item.source}] `
      const truncated = pxTruncate(`${prefix}${item.title}`, 540).slice(0, 62)
      itemNames.push(truncated)
    }

    const list = new ListContainerProperty({
      xPosition: 0,
      yPosition: 38,
      width: 576,
      height: 250,
      borderWidth: 0,
      borderColor: 0,
      paddingLength: 0,
      containerID: 2,
      containerName: 'newsList',
      isEventCapture: 1,
      itemContainer: new ListItemContainerProperty({
        itemCount: itemNames.length,
        itemWidth: 576,
        isItemSelectBorderEn: 1,
        itemName: itemNames,
      }),
    })

    await this.pushPage({
      containerTotalNum: 2,
      textObject: [header],
      listObject: [list],
      menuObject: buildContextMenu(),
    })
  }

  private async renderDetailView(): Promise<void> {
    const items = this.getFilteredItems()
    const item = items[this.selectedIndex]
    if (!item) {
      this.screen = 'list'
      await this.renderListView()
      return
    }

    const pageInfo = `${this.detailPageIndex + 1}/${this.detailPages.length}`
    const posInfo = `${this.selectedIndex + 1}/${items.length}`
    const headerText = pxTruncate(
      `[${item.categoryLabel}·${item.source}·${item.badge}] ${item.publishedAt}  条${posInfo} 页${pageInfo}`,
      556,
    )

    const header = new TextContainerProperty({
      xPosition: 10,
      yPosition: 2,
      width: 556,
      height: 32,
      borderWidth: 0,
      borderColor: 0,
      paddingLength: 0,
      containerID: 1,
      containerName: 'dhdr',
      content: headerText,
      textColor: 2,
      isEventCapture: 0,
    })

    const bodyContent = (this.detailPages[this.detailPageIndex] ?? item.summary).slice(0, 980)
    const body = new TextContainerProperty({
      xPosition: 4,
      yPosition: 36,
      width: 568,
      height: 250,
      borderWidth: 1,
      borderColor: 4,
      borderRadius: 4,
      paddingLength: 6,
      containerID: 2,
      containerName: 'dbody',
      content: bodyContent,
      textColor: 4,
      isEventCapture: 1,
    })

    await this.pushPage({
      containerTotalNum: 2,
      textObject: [header, body],
      menuObject: buildContextMenu(),
    })
  }
}

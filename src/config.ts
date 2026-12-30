import type { CategoryKey } from './types'

export const DEFAULT_FEED_URL = 'https://leonliangr.github.io/even-g2-news/news.json'

export const STORAGE_KEY_FEED_URL = 'customNewsFeedUrl'
export const STORAGE_KEY_CATEGORY = 'customNewsCategory'

export const CATEGORIES: ReadonlyArray<{
  key: CategoryKey
  label: string
  short: string
  code: string
  menuLabel: string
  menuId: number
}> = [
  { key: 'all', label: '全部深度', short: '全部', code: 'ALL', menuLabel: '全部深度', menuId: 1 },
  { key: '36kr', label: '36氪', short: '36氪', code: '36KR', menuLabel: '36氪', menuId: 2 },
  { key: 'sspai', label: '少数派', short: '少数派', code: 'SSPAI', menuLabel: '少数派', menuId: 3 },
  { key: 'huxiu', label: '虎嗅', short: '虎嗅', code: 'HUXIU', menuLabel: '虎嗅', menuId: 4 },
  { key: 'ft', label: 'FT中文网', short: 'FT中文', code: 'FT', menuLabel: 'FT中文', menuId: 5 },
]

export const MENU_REFRESH_ID = 6

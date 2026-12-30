import type { CategoryKey } from './types'

export const DEFAULT_FEED_URL = 'https://leonliangr.github.io/even-g2-news/news.json'

export const STORAGE_KEY_FEED_URL = 'customNewsFeedUrl'
export const STORAGE_KEY_CATEGORY = 'customNewsCategory'

// Total menu items = 8 categories + 1 refresh = 9 (strictly <= Even G2 10-item limit; each <= 32 UTF-8 bytes)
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
  { key: 'thepaper', label: '澎湃新闻', short: '澎湃', code: 'PAPER', menuLabel: '澎湃新闻', menuId: 6 },
  { key: 'geekpark', label: '极客公园', short: '极客公园', code: 'GEEK', menuLabel: '极客公园', menuId: 7 },
  { key: 'gcores', label: '机核', short: '机核', code: 'GCORES', menuLabel: '机核', menuId: 8 },
]

export const MENU_REFRESH_ID = 9

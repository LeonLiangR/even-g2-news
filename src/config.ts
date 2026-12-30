import type { CategoryKey } from './types'

// Run `python3 scripts/configure_repo.py <github_username> even-g2-news` to fill this automatically.
export const DEFAULT_FEED_URL = 'https://leonliangr.github.io/even-g2-news/news.json'

export const STORAGE_KEY_FEED_URL = 'customNewsFeedUrl'
export const STORAGE_KEY_CATEGORY = 'customNewsCategory'

export const CATEGORIES: ReadonlyArray<{
  key: CategoryKey
  label: string
  short: string
  menuLabel: string
  menuId: number
}> = [
  { key: 'all', label: '全部热点', short: '全部', menuLabel: '全部热点', menuId: 1 },
  { key: 'tech', label: '科技 · 36氪', short: '科技', menuLabel: '科技·36氪', menuId: 2 },
  { key: 'finance', label: '金融 · 要闻', short: '金融', menuLabel: '金融要闻', menuId: 3 },
  { key: 'sports', label: '体育 · 热门', short: '体育', menuLabel: '体育热门', menuId: 4 },
]

export const MENU_REFRESH_ID = 5

export function categoryShortTag(cat: Exclude<CategoryKey, 'all'>): string {
  switch (cat) {
    case 'tech':
      return '科'
    case 'finance':
      return '金'
    case 'sports':
      return '体'
  }
}

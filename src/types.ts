export type CategoryKey = 'all' | 'tech' | 'finance' | 'sports'

export interface NewsItem {
  id: string
  category: Exclude<CategoryKey, 'all'>
  categoryLabel: string
  source: string
  badge: string
  isImportant: boolean
  score: number
  title: string
  summary: string
  publishedAt: string
  timestamp: number
  url: string
}

export interface WidgetTextPayload {
  cardHeader: string
  cardTech: string
  cardFinance: string
  cardSports: string
  cardExtra: string
  expHeader: string
  expTech: string
  expFinance: string
  expSports: string
}

export interface SourceStatus {
  ok: boolean
  count: number
  error?: string
}

export interface NewsFeedPayload {
  version: number
  updatedAt: string
  updatedTime: string
  sources: Record<string, SourceStatus>
  widget: WidgetTextPayload
  items: NewsItem[]
}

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
  cardBody: string
  exp1: string
  exp2: string
  exp3: string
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

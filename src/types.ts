export type CategoryKey =
  | 'all'
  | '36kr'
  | 'sspai'
  | 'huxiu'
  | 'ft'
  | 'thepaper'
  | 'geekpark'
  | 'gcores'

export interface NewsItem {
  id: string
  category: Exclude<CategoryKey, 'all'>
  source: string
  sourceCode: string
  cardBrief?: string
  expandedBrief?: string
  title: string
  originalTitle?: string
  oneLiner?: string
  summary: string
  aiSummarized?: boolean
  publishedAt: string
  timestamp: number
  url: string
}

export interface WidgetTextPayload {
  card1: string
  card2: string
  card3: string
  card4: string
  exp1: string
  exp2: string
  exp3: string
  exp4: string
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

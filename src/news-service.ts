import { DEFAULT_FEED_URL } from './config'
import fallbackNewsJson from './fallback-news.json'
import type { NewsFeedPayload } from './types'

const BUNDLED_FALLBACK = fallbackNewsJson as unknown as NewsFeedPayload

function isPlaceholderUrl(url: string): boolean {
  return !url || url.includes('YOUR_GITHUB_USERNAME')
}

export function getBundledFallbackFeed(): NewsFeedPayload {
  return BUNDLED_FALLBACK
}

export async function fetchNewsFeed(customUrl?: string): Promise<{
  payload: NewsFeedPayload
  usedUrl: string
  isFallback: boolean
  errorDetail?: string
}> {
  const candidates: string[] = []
  const trimmed = (customUrl ?? '').trim()
  if (trimmed && !isPlaceholderUrl(trimmed)) {
    candidates.push(trimmed)
  }
  if (!isPlaceholderUrl(DEFAULT_FEED_URL) && !candidates.includes(DEFAULT_FEED_URL)) {
    candidates.push(DEFAULT_FEED_URL)
  }

  let lastErrorMsg = ''
  for (const base of candidates) {
    const sep = base.includes('?') ? '&' : '?'
    const reqUrl = `${base}${sep}t=${Date.now()}`
    try {
      const controller = new AbortController()
      const timer = setTimeout(() => controller.abort(), 8000)
      const resp = await fetch(reqUrl, {
        cache: 'no-store',
        signal: controller.signal,
      })
      clearTimeout(timer)
      if (!resp.ok) {
        throw new Error(`HTTP ${resp.status}`)
      }
      const data = (await resp.json()) as NewsFeedPayload
      if (!data || !Array.isArray(data.items) || !data.widget) {
        throw new Error('JSON格式不匹配')
      }
      return { payload: data, usedUrl: base, isFallback: false }
    } catch (err) {
      lastErrorMsg = err instanceof Error ? err.message : String(err)
    }
  }

  return {
    payload: BUNDLED_FALLBACK,
    usedUrl: 'bundled-cache',
    isFallback: true,
    errorDetail: lastErrorMsg || '网络不可用，已显示离线缓存',
  }
}

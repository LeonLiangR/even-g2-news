import { DEFAULT_FEED_URL } from './config'
import type { NewsFeedPayload } from './types'

function isPlaceholderUrl(url: string): boolean {
  return !url || url.includes('YOUR_GITHUB_USERNAME')
}

export async function fetchNewsFeed(customUrl?: string): Promise<{
  payload: NewsFeedPayload
  usedUrl: string
}> {
  const candidates: string[] = []
  const trimmed = (customUrl ?? '').trim()
  if (trimmed && !isPlaceholderUrl(trimmed)) {
    candidates.push(trimmed)
  }
  if (!isPlaceholderUrl(DEFAULT_FEED_URL) && !candidates.includes(DEFAULT_FEED_URL)) {
    candidates.push(DEFAULT_FEED_URL)
  }
  // Always include bundled/local news.json as fallback for local dev or offline preview
  candidates.push('./news.json')

  let lastError: unknown = null
  for (const base of candidates) {
    const sep = base.includes('?') ? '&' : '?'
    const reqUrl = `${base}${sep}t=${Date.now()}`
    try {
      const controller = new AbortController()
      const timer = setTimeout(() => controller.abort(), 12_000)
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
        throw new Error('Invalid news.json format')
      }
      return { payload: data, usedUrl: base }
    } catch (err) {
      lastError = err
    }
  }

  throw lastError instanceof Error ? lastError : new Error('Failed to load news feed')
}

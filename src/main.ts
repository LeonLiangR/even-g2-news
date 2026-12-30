import './styles.css'
import { waitForEvenAppBridge, type EvenAppBridge } from '@evenrealities/even_hub_sdk'
import { STORAGE_KEY_CATEGORY, STORAGE_KEY_FEED_URL } from './config'
import { G2NewsReader } from './glasses-reader'
import { fetchNewsFeed, getBundledFallbackFeed } from './news-service'
import { PhoneUI } from './phone-ui'
import type { CategoryKey } from './types'

async function tryConnectEvenBridge(timeoutMs = 1500): Promise<EvenAppBridge | null> {
  const w = window as unknown as Record<string, unknown>
  const hasHost = Boolean(w.flutter_inappwebview || w.EvenAppBridge)
  if (!hasHost) return null
  try {
    return await Promise.race([
      waitForEvenAppBridge(),
      new Promise<null>((resolve) => setTimeout(() => resolve(null), timeoutMs)),
    ])
  } catch {
    return null
  }
}

async function readStored(bridge: EvenAppBridge | null, key: string): Promise<string> {
  if (bridge) {
    try {
      const val = await Promise.race([
        bridge.getLocalStorage(key),
        new Promise<string>((resolve) => setTimeout(() => resolve(''), 1200)),
      ])
      if (val) return val
    } catch {
      // Fallback to browser localStorage
    }
  }
  try {
    return window.localStorage.getItem(key) ?? ''
  } catch {
    return ''
  }
}

async function writeStored(bridge: EvenAppBridge | null, key: string, value: string): Promise<void> {
  try {
    window.localStorage.setItem(key, value)
  } catch {
    // Ignore storage quota errors
  }
  if (bridge) {
    try {
      await Promise.race([
        bridge.setLocalStorage(key, value),
        new Promise<boolean>((resolve) => setTimeout(() => resolve(false), 1500)),
      ])
    } catch {
      // Ignore bridge storage error
    }
  }
}

function parseCategory(raw: string): CategoryKey {
  if (
    raw === '36kr' ||
    raw === 'sspai' ||
    raw === 'huxiu' ||
    raw === 'ft' ||
    raw === 'thepaper' ||
    raw === 'geekpark' ||
    raw === 'gcores'
  ) {
    return raw
  }
  return 'all'
}

async function bootstrap(): Promise<void> {
  const root = document.getElementById('app')
  if (!root) return

  const bridge = await tryConnectEvenBridge()
  const savedUrl = await readStored(bridge, STORAGE_KEY_FEED_URL)
  const savedCatRaw = await readStored(bridge, STORAGE_KEY_CATEGORY)
  let currentCategory: CategoryKey = parseCategory(savedCatRaw)
  let currentFeedUrl = savedUrl

  const initialPayload = getBundledFallbackFeed()
  let reader: G2NewsReader | null = null

  const refresh = async (): Promise<void> => {
    ui.setState({ loading: true, statusMsg: 'SYNCING' })
    const result = await fetchNewsFeed(currentFeedUrl)
    const status = result.isFallback ? 'CACHED' : 'LIVE'
    ui.setState({
      payload: result.payload,
      loading: false,
      statusMsg: status,
    })
    reader?.updateFeed(result.payload)
  }

  const ui = new PhoneUI(root, {
    onRefresh: refresh,
    onSelectCategory: (cat) => {
      currentCategory = cat
      void writeStored(bridge, STORAGE_KEY_CATEGORY, cat)
      ui.setState({ category: cat })
      reader?.setCategory(cat)
    },
    onSaveFeedUrl: async (url) => {
      currentFeedUrl = url
      await writeStored(bridge, STORAGE_KEY_FEED_URL, url)
      ui.setState({ feedUrl: url })
      await refresh()
    },
  })

  ui.setState({
    payload: initialPayload,
    category: currentCategory,
    feedUrl: currentFeedUrl,
    glassesConnected: Boolean(bridge),
    loading: true,
    statusMsg: 'SYNCING',
  })

  if (bridge) {
    reader = new G2NewsReader({
      bridge,
      initialCategory: currentCategory,
      initialPayload,
      onRequestRefresh: refresh,
      onCategoryChanged: (cat) => {
        currentCategory = cat
        void writeStored(bridge, STORAGE_KEY_CATEGORY, cat)
        ui.setState({ category: cat })
      },
    })
    reader.start()
  }

  await refresh()
}

void bootstrap()

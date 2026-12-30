import './styles.css'
import { waitForEvenAppBridge, type EvenAppBridge } from '@evenrealities/even_hub_sdk'
import { STORAGE_KEY_CATEGORY, STORAGE_KEY_FEED_URL } from './config'
import { G2NewsReader } from './glasses-reader'
import { fetchNewsFeed } from './news-service'
import { PhoneUI } from './phone-ui'
import type { CategoryKey } from './types'

async function tryConnectEvenBridge(timeoutMs = 1500): Promise<EvenAppBridge | null> {
  // Detect Even App WebView host before waiting indefinitely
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
      const val = await bridge.getLocalStorage(key)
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
      await bridge.setLocalStorage(key, value)
    } catch {
      // Ignore bridge storage error
    }
  }
}

async function bootstrap(): Promise<void> {
  const root = document.getElementById('app')
  if (!root) return

  const bridge = await tryConnectEvenBridge()
  const savedUrl = await readStored(bridge, STORAGE_KEY_FEED_URL)
  const savedCatRaw = await readStored(bridge, STORAGE_KEY_CATEGORY)
  let currentCategory: CategoryKey =
    savedCatRaw === 'tech' || savedCatRaw === 'finance' || savedCatRaw === 'sports'
      ? savedCatRaw
      : 'all'
  let currentFeedUrl = savedUrl

  let reader: G2NewsReader | null = null

  const refresh = async (): Promise<void> => {
    ui.setState({ loading: true, statusMsg: '正在拉取最新热点...' })
    try {
      const { payload } = await fetchNewsFeed(currentFeedUrl)
      ui.setState({ payload, loading: false, statusMsg: '' })
      reader?.updateFeed(payload)
    } catch (err) {
      const msg = err instanceof Error ? err.message : '网络异常'
      ui.setState({ loading: false, statusMsg: `加载失败：${msg}` })
      reader?.showError(msg)
    }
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
    category: currentCategory,
    feedUrl: currentFeedUrl,
    glassesConnected: Boolean(bridge),
    loading: true,
  })

  if (bridge) {
    reader = new G2NewsReader({
      bridge,
      initialCategory: currentCategory,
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

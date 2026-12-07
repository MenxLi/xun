<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Code2, LayoutPanelTop, Maximize2, Minimize2 } from 'lucide-vue-next'
import { useSettingsStore } from '../stores/settings'
import type { UiPayload } from '../types'

const props = defineProps<{ ui: UiPayload; filesAvailable: boolean }>()
const emit = defineEmits<{ send: [text: string]; draft: [text: string]; openFile: [path: string, dir: boolean] }>()

const { t } = useI18n()
const settings = useSettingsStore()

const MIN_HEIGHT = 96
const MAX_HEIGHT = 4000
const SEND_COOLDOWN_MS = 500
const MAX_SEND_CHARS = 16000

const frameRef = ref<HTMLIFrameElement | null>(null)
const height = ref(240)
const showSource = ref(false)
const expanded = ref(false)
let lastSentAt = 0

function normalizeWorkspacePath(raw: string): string | null {
  let decoded = raw
  try { decoded = decodeURIComponent(raw) } catch { /* keep raw */ }
  const trimmed = decoded.replace(/^(\.\/)+|^\/+|\/+$/g, '')
  if (!trimmed || trimmed.split('/').some(part => !part || part === '.' || part === '..')) return null
  return trimmed
}

function readThemeVars(): Record<string, string> {
  const style = getComputedStyle(document.documentElement)
  const get = (name: string) => style.getPropertyValue(name).trim()
  return {
    '--xun-bg': get('--paper') || '#ffffff',
    '--xun-panel': get('--panel') || '#f7f8f5',
    '--xun-fg': get('--ink') || '#222925',
    '--xun-muted': get('--muted') || '#6d7771',
    '--xun-border': get('--line') || '#d7ddd9',
    '--xun-accent': get('--accent') || '#176c62',
    '--xun-danger': get('--danger') || '#b3423d',
    'color-scheme': style.colorScheme || 'light',
  }
}

function buildBootstrap(): string {
  const vars = readThemeVars()
  const cssVars = Object.entries(vars)
    .map(([key, value]) => `${key}: ${value};`)
    .join(' ')
  return `<style id="xun-host-theme">
:root { ${cssVars} font-family: system-ui, -apple-system, sans-serif; font-size: 13px; line-height: 1.5; }
html { margin: 0; padding: 0; background: transparent; color: var(--xun-fg); box-sizing: border-box; scrollbar-width: thin; }
body { margin: 0; padding: 2px 0; background: transparent; color: inherit; }
*, *::before, *::after { box-sizing: inherit; }
h1, h2, h3, h4 { margin: 0 0 8px; line-height: 1.3; }
h1 { font-size: 1.35em; } h2 { font-size: 1.18em; } h3 { font-size: 1.05em; }
p { margin: 0 0 8px; }
button, input, select, textarea { font: inherit; }
#xun-runtime-error { margin-top: 10px; padding: 8px 10px; border: 1px solid var(--xun-danger); border-radius: 6px; color: var(--xun-danger); font: 12px/1.4 ui-monospace, SFMono-Regular, Menlo, monospace; white-space: pre-wrap; }
</style>
<script>
(function () {
  window.xun = Object.freeze({
    send: function (text) {
      if (typeof text !== 'string' || !text.trim()) return;
      parent.postMessage({ type: 'xun:send', text: text.trim() }, '*');
    },
    draft: function (text) {
      if (typeof text !== 'string') return;
      parent.postMessage({ type: 'xun:draft', text: text }, '*');
    },
    openFile: function (path) {
      if (typeof path !== 'string' || !path.trim()) return;
      parent.postMessage({ type: 'xun:openFile', path: path.trim() }, '*');
    }
  });
  function reportHeight() {
    var body = document.body;
    if (!body) return;
    var h = Math.max(body.getBoundingClientRect().height, body.scrollHeight);
    if (h > 0) parent.postMessage({ type: 'xun:resize', height: Math.ceil(h) }, '*');
  }
  function showError(msg) {
    if (!document.body) return;
    var el = document.getElementById('xun-runtime-error');
    if (!el) {
      el = document.createElement('div');
      el.id = 'xun-runtime-error';
      document.body.appendChild(el);
    }
    el.textContent = String(msg || 'Script error');
    reportHeight();
  }
  window.addEventListener('error', function (e) { showError(e.message); });
  window.addEventListener('unhandledrejection', function (e) {
    var reason = e.reason;
    showError(reason && reason.message ? reason.message : reason);
  });
  window.addEventListener('message', function (e) {
    var data = e.data;
    if (!data || data.type !== 'xun:theme' || !data.vars) return;
    var style = document.documentElement.style;
    Object.keys(data.vars).forEach(function (k) { style.setProperty(k, data.vars[k]); });
  });
  function initResize() {
    reportHeight();
    if (typeof ResizeObserver !== 'undefined' && document.body) {
      new ResizeObserver(reportHeight).observe(document.body);
    }
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initResize, { once: true });
  } else {
    initResize();
  }
  window.addEventListener('load', reportHeight);
})();
<\/script>`
}

function wrapHtml(raw: string): string {
  const bootstrap = buildBootstrap()
  if (/<head[\s>]/i.test(raw)) {
    return raw.replace(/<head[^>]*>/i, match => `${match}\n${bootstrap}`)
  }
  if (/<html[\s>]/i.test(raw)) {
    return raw.replace(/<html[^>]*>/i, match => `${match}\n<head><meta charset="utf-8">${bootstrap}</head>`)
  }
  return `<!doctype html><html><head><meta charset="utf-8">${bootstrap}</head><body>${raw}</body></html>`
}

const srcdoc = computed(() => wrapHtml(props.ui.html))

function syncTheme() {
  const win = frameRef.value?.contentWindow
  if (!win) return
  win.postMessage({ type: 'xun:theme', vars: readThemeVars() }, '*')
}

function onMessage(event: MessageEvent) {
  if (event.source !== frameRef.value?.contentWindow) return
  const data = event.data
  if (!data || typeof data !== 'object') return

  if (data.type === 'xun:resize' && typeof data.height === 'number' && Number.isFinite(data.height)) {
    height.value = Math.min(Math.max(Math.ceil(data.height), MIN_HEIGHT), MAX_HEIGHT)
  } else if (data.type === 'xun:send' && typeof data.text === 'string') {
    const text = data.text.trim().slice(0, MAX_SEND_CHARS)
    const now = Date.now()
    if (!text || now - lastSentAt < SEND_COOLDOWN_MS) return
    lastSentAt = now
    emit('send', text)
  } else if (data.type === 'xun:draft' && typeof data.text === 'string') {
    emit('draft', data.text.slice(0, MAX_SEND_CHARS))
  } else if (data.type === 'xun:openFile' && typeof data.path === 'string' && props.filesAvailable) {
    const raw = data.path.trim()
    const isDir = raw.endsWith('/')
    const clean = normalizeWorkspacePath(raw)
    if (clean) {
      expanded.value = false
      emit('openFile', clean, isDir)
    }
  }
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && expanded.value) expanded.value = false
}

const mediaQuery = typeof window !== 'undefined' ? window.matchMedia('(prefers-color-scheme: dark)') : null

watch(() => settings.theme, () => {
  requestAnimationFrame(syncTheme)
})

onMounted(() => {
  window.addEventListener('message', onMessage)
  window.addEventListener('keydown', onKeydown)
  mediaQuery?.addEventListener('change', syncTheme)
})

onBeforeUnmount(() => {
  window.removeEventListener('message', onMessage)
  window.removeEventListener('keydown', onKeydown)
  mediaQuery?.removeEventListener('change', syncTheme)
})
</script>

<template>
  <section class="ui-frame" :class="{ expanded }">
    <header class="ui-frame-header">
      <span class="ui-frame-title">
        <LayoutPanelTop :size="13" />
        <span>{{ ui.title || t('ui.defaultTitle') }}</span>
      </span>
      <span class="ui-frame-actions">
        <button
          type="button"
          class="icon-button"
          :class="{ active: showSource }"
          :title="showSource ? t('ui.hideSource') : t('ui.showSource')"
          :aria-label="showSource ? t('ui.hideSource') : t('ui.showSource')"
          @click="showSource = !showSource"
        >
          <Code2 :size="14" />
        </button>
        <button
          type="button"
          class="icon-button"
          :title="expanded ? t('ui.collapse') : t('ui.expand')"
          :aria-label="expanded ? t('ui.collapse') : t('ui.expand')"
          @click="expanded = !expanded"
        >
          <Minimize2 v-if="expanded" :size="14" />
          <Maximize2 v-else :size="14" />
        </button>
      </span>
    </header>
    <pre v-if="showSource" class="ui-frame-source"><code>{{ ui.html }}</code></pre>
    <iframe
      v-else
      ref="frameRef"
      class="ui-frame-view"
      :srcdoc="srcdoc"
      :style="expanded ? undefined : { height: `${height}px` }"
      :title="ui.title || t('ui.defaultTitle')"
      sandbox="allow-scripts allow-forms allow-popups"
      referrerpolicy="no-referrer"
      @load="syncTheme"
    />
  </section>
</template>

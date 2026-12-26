<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Check, Clock, Copy, ExternalLink, Network, RotateCw, Square } from 'lucide-vue-next'
import { api, errorMessage } from '../api'
import { copyText } from '../clipboard'
import type { PortProxy } from '../types'

const props = defineProps<{ open: boolean }>()
const emit = defineEmits<{ toggle: []; close: [] }>()

const { t } = useI18n()
const portField = ref<HTMLInputElement | null>(null)
const proxies = ref<PortProxy[]>([])
const portInput = ref('')
const ttlSeconds = ref(1800)
const busy = ref(false)
const error = ref('')
const copiedId = ref('')
const now = ref(Date.now())
let pollTimer: number | undefined
let tickTimer: number | undefined

const ttlOptions = [
  { value: 600, minutes: 10 },
  { value: 1800, minutes: 30 },
  { value: 3600, minutes: 60 },
]

const activeProxies = computed(() => proxies.value.filter(proxy => proxy.expires_at * 1000 > now.value))
const activePortsText = computed(() => activeProxies.value.map(proxy => `:${proxy.port}`).join(', '))
const buttonTitle = computed(() => activeProxies.value.length
  ? t('proxy.activeTitle', { ports: activePortsText.value })
  : t('proxy.title'),
)

async function loadProxies() {
  try {
    const listing = await api.proxies()
    proxies.value = listing.proxies
  } catch {
    // keep previous state on transient network hiccups
  }
}

async function startProxy() {
  const parsed = Number(portInput.value.trim())
  if (!Number.isInteger(parsed) || parsed < 1 || parsed > 65535) {
    error.value = t('proxy.invalidPort')
    return
  }
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    const created = await api.startProxy(parsed, ttlSeconds.value)
    proxies.value = [...proxies.value.filter(item => item.id !== created.id), created].sort((a, b) => a.port - b.port)
    portInput.value = ''
  } catch (reason) {
    error.value = errorMessage(reason, t('proxy.startFailed'))
  } finally {
    busy.value = false
  }
}

async function renewProxy(proxy: PortProxy) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    const updated = await api.renewProxy(proxy.id, proxy.ttl)
    proxies.value = proxies.value.map(item => item.id === updated.id ? updated : item)
  } catch (reason) {
    error.value = errorMessage(reason, t('proxy.renewFailed'))
    void loadProxies()
  } finally {
    busy.value = false
  }
}

async function stopProxy(proxy: PortProxy) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await api.stopProxy(proxy.id)
    proxies.value = proxies.value.filter(item => item.id !== proxy.id)
  } catch (reason) {
    error.value = errorMessage(reason, t('proxy.stopFailed'))
    void loadProxies()
  } finally {
    busy.value = false
  }
}

async function copyProxyUrl(proxy: PortProxy) {
  await copyText(api.proxyHref(proxy))
  copiedId.value = proxy.id
  window.setTimeout(() => { if (copiedId.value === proxy.id) copiedId.value = '' }, 2000)
}

function remaining(proxy: PortProxy): string {
  const seconds = Math.max(0, Math.round(proxy.expires_at - now.value / 1000))
  const minutes = Math.floor(seconds / 60)
  const remSeconds = seconds % 60
  return minutes > 0 ? `${minutes}m` : `${remSeconds}s`
}

function handleKeydown(event: KeyboardEvent) {
  if (props.open && event.key === 'Escape') emit('close')
}

watch(() => props.open, isOpen => {
  error.value = ''
  window.clearInterval(tickTimer)
  if (isOpen) {
    now.value = Date.now()
    void loadProxies()
    tickTimer = window.setInterval(() => { now.value = Date.now() }, 1000)
    void nextTick(() => portField.value?.focus())
  }
})

onMounted(() => {
  void loadProxies()
  pollTimer = window.setInterval(() => {
    now.value = Date.now()
    void loadProxies()
  }, 15_000)
  document.addEventListener('keydown', handleKeydown)
})

onBeforeUnmount(() => {
  window.clearInterval(pollTimer)
  window.clearInterval(tickTimer)
  document.removeEventListener('keydown', handleKeydown)
})
</script>

<template>
  <div class="proxy-wrap">
    <button
      class="icon-button proxy-trigger"
      :class="{ active: activeProxies.length > 0 }"
      :title="buttonTitle"
      :aria-label="buttonTitle"
      :aria-expanded="open"
      @click="emit('toggle')"
    >
      <Network :size="16" />
      <span v-if="activeProxies.length" class="proxy-count">{{ activeProxies.length }}</span>
    </button>

    <div v-if="open" class="settings-menu proxy-menu">
      <div class="proxy-header">
        <span class="settings-label">{{ t('proxy.title') }}</span>
        <span v-if="activeProxies.length" class="proxy-active-ports">{{ activePortsText }}</span>
      </div>
      <p class="proxy-hint">{{ t('proxy.hint') }}</p>

      <form class="proxy-form" @submit.prevent="startProxy">
        <input
          ref="portField"
          v-model="portInput"
          type="text"
          inputmode="numeric"
          pattern="[0-9]*"
          :placeholder="t('proxy.portPlaceholder')"
          :disabled="busy"
        >
        <select v-model.number="ttlSeconds" :disabled="busy" :aria-label="t('proxy.title')">
          <option v-for="option in ttlOptions" :key="option.value" :value="option.value">
            {{ t('proxy.minutes', { n: option.minutes }) }}
          </option>
        </select>
        <button type="submit" class="proxy-submit" :disabled="busy || !portInput.trim()">
          {{ t('proxy.start') }}
        </button>
      </form>

      <p v-if="error" class="proxy-error">{{ error }}</p>

      <div v-if="activeProxies.length" class="proxy-list">
        <div v-for="proxy in activeProxies" :key="proxy.id" class="proxy-row">
          <a
            class="proxy-link"
            :href="api.proxyHref(proxy)"
            target="_blank"
            rel="noopener"
            :title="`${t('proxy.open')} — ${api.proxyHref(proxy)}`"
          >
            <span class="proxy-port">:{{ proxy.port }}</span>
            <ExternalLink :size="11" />
          </a>
          <span
            class="proxy-expiry"
            :class="{ soon: proxy.expires_at * 1000 - now < 600_000 }"
            :title="t('proxy.expires', { time: remaining(proxy) })"
          >
            <Clock :size="10" />{{ remaining(proxy) }}
          </span>
          <button class="icon-button" :title="copiedId === proxy.id ? t('proxy.copied') : t('proxy.copy')" @click="copyProxyUrl(proxy)">
            <Check v-if="copiedId === proxy.id" :size="13" />
            <Copy v-else :size="13" />
          </button>
          <button class="icon-button" :disabled="busy" :title="t('proxy.renew', { minutes: Math.round(proxy.ttl / 60) })" @click="renewProxy(proxy)">
            <RotateCw :size="13" />
          </button>
          <button class="icon-button danger" :disabled="busy" :title="t('proxy.stop')" @click="stopProxy(proxy)">
            <Square :size="12" />
          </button>
        </div>
      </div>
      <p v-else class="proxy-empty">{{ t('proxy.empty') }}</p>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Check, Clock, Copy, Globe, Square } from 'lucide-vue-next'
import { api, errorMessage } from '../../api'
import { copyText } from '../../clipboard'
import type { ServeServer } from '../../types'

const props = defineProps<{ agentId: string; available: boolean | null }>()
const emit = defineEmits<{ error: [message: string] }>()

const { t } = useI18n()

const servers = ref<ServeServer[]>([])
const busy = ref(false)
const copiedKey = ref('')
const freshKey = ref('')
const now = ref(Date.now())
let timer: number | undefined

const activeServers = computed(() => servers.value.filter(server => server.expires_at * 1000 > now.value))
const isServing = (target: string) => activeServers.value.some(server => server.path === target)

async function load() {
  if (!props.available || !props.agentId) {
    servers.value = []
    return
  }
  const agentId = props.agentId
  try {
    const listing = await api.serveServers(agentId)
    if (props.agentId === agentId) servers.value = listing.servers
  } catch {
    servers.value = []
  }
}

async function serve(target: string) {
  if (busy.value || isServing(target)) return
  const agentId = props.agentId
  busy.value = true
  emit('error', '')
  try {
    const server = await api.startServe(agentId, target)
    if (props.agentId !== agentId) return
    servers.value = [...servers.value, server]
    now.value = Date.now()
    freshKey.value = server.key
    window.setTimeout(() => { if (freshKey.value === server.key) freshKey.value = '' }, 4000)
  } catch (reason) {
    if (props.agentId === agentId) emit('error', errorMessage(reason, t('files.serveFailed')))
  } finally {
    busy.value = false
  }
}

async function stop(server: ServeServer) {
  const agentId = props.agentId
  try {
    await api.stopServe(agentId, server.key)
    if (props.agentId === agentId) servers.value = servers.value.filter(item => item.key !== server.key)
  } catch (reason) {
    if (props.agentId === agentId) emit('error', errorMessage(reason, t('files.serveStopFailed')))
  }
}

async function stopForPath(target: string) {
  await Promise.all(servers.value.filter(server => server.path === target).map(stop))
}

async function copyUrl(server: ServeServer) {
  await copyText(api.serveHref(server))
  copiedKey.value = server.key
  window.setTimeout(() => { if (copiedKey.value === server.key) copiedKey.value = '' }, 2000)
}

function remaining(server: ServeServer): string {
  const seconds = Math.max(0, Math.round(server.expires_at - now.value / 1000))
  const minutes = Math.ceil(seconds / 60)
  return minutes >= 60 ? `${Math.floor(minutes / 60)}h ${minutes % 60}m` : minutes <= 1 ? '<1m' : `${minutes}m`
}

watch([() => props.agentId, () => props.available], () => { void load() }, { immediate: true })
onMounted(() => { timer = window.setInterval(() => { now.value = Date.now(); void load() }, 30_000) })
onBeforeUnmount(() => { window.clearInterval(timer) })

defineExpose({ serve, stopForPath, isServing, busy })
</script>

<template>
  <div v-if="activeServers.length" class="serve-strip">
    <div v-for="server in activeServers" :key="server.key" class="serve-row" :class="{ fresh: server.key === freshKey }">
      <Globe :size="13" />
      <a class="serve-path" :href="api.serveHref(server)" target="_blank" rel="noopener" :title="`${server.path || '/'} — ${api.serveHref(server)}`">{{ server.path || '/' }}</a>
      <span class="serve-expiry" :class="{ soon: server.expires_at * 1000 - now < 600_000 }" :title="t('files.serveExpires', { time: remaining(server) })">
        <Clock :size="10" />{{ remaining(server) }}
      </span>
      <button class="icon-button" :title="copiedKey === server.key ? t('files.serveCopied') : t('files.serveCopy')" @click="copyUrl(server)">
        <Check v-if="copiedKey === server.key" :size="13" />
        <Copy v-else :size="13" />
      </button>
      <button class="icon-button danger" :title="t('files.serveStop')" @click="stop(server)"><Square :size="12" /></button>
    </div>
  </div>
</template>

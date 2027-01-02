<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ArrowUp, Check, ChevronRight, CircleAlert, Clock3, Copy, Ellipsis, Info, Link, Puzzle, Terminal, TriangleAlert, Unlink, Wrench } from 'lucide-vue-next'
import MarkdownText from './MarkdownText.vue'
import CollapsibleMessage from './CollapsibleMessage.vue'
import HtmlText from './HtmlText.vue'
import ToolCalls from './ToolCalls.vue'
import ConfirmPill from './ConfirmPill.vue'
import ActivityPreview from './ActivityPreview.vue'
import ArtifactRefCard from './ArtifactRefCard.vue'
import UiFrame from './UiFrame.vue'
import { streamScrollKey } from './StickyScroll.vue'
import TurnScrollbar, { type TurnTick } from './TurnScrollbar.vue'
import { eventTime, formatTokens, fullEventTime } from '../api'
import { copyText } from '../clipboard'
import { artifactRefsOf, uiPayloadOf } from '../types'
import { canThumb } from './preview/preview'
import type { AgentInfo, ConfirmDisplayEvent, DisplayEvent, ModelMessageDisplayEvent, ToolCallDisplayEvent, ToolItem } from '../types'

const props = defineProps<{ events: DisplayEvent[]; markdown: boolean; runningAgents: Set<string>; selectedAgentId: string; filesAvailable: boolean }>()
const emit = defineEmits<{ previewArtifact: [path: string, dir: boolean]; genUiSend: [text: string]; genUiDraft: [text: string] }>()
const { t } = useI18n()

type TurnStep =
  | { kind: 'reason'; key: string; event: ModelMessageDisplayEvent }
  | { kind: 'tools'; key: string; tools: ToolItem[] }
  | { kind: 'confirm'; key: string; event: ConfirmDisplayEvent }

type ActivityPreview = { key: string; agentId: string; agent: string; text: string }
type AgentActivity = { key: string; agent: AgentInfo; steps: TurnStep[]; tokens: number | null; autoApprovals: number; toolErrors: number; last: DisplayEvent; lastTool: string | null; working: boolean }
type BatchItem = { kind: 'batch'; key: string; agents: AgentActivity[]; previews: ActivityPreview[]; last: DisplayEvent }
type ToolOwner = { activity: AgentActivity; batch: BatchItem; name: string; preview: ActivityPreview | null }

type StreamItem =
  | { kind: 'event'; key: string; data: DisplayEvent }
  | BatchItem

const items = computed<StreamItem[]>(() => {
  const output: StreamItem[] = []
  const toolItems = new Map<string, ToolItem>()
  const toolOwners = new Map<string, ToolOwner>()
  const latestActivities = new Map<string, AgentActivity>()
  let batch: BatchItem | null = null

  function pushPreview(target: BatchItem, preview: ActivityPreview) {
    target.previews.push(preview)
    if (target.previews.length > 3) target.previews.shift()
  }

  function addPreview(target: BatchItem, data: DisplayEvent, index: number, text: string) {
    const detail = text.replace(/\s+/g, ' ').trim().slice(0, 160)
    if (!detail) return null
    const preview = { key: `preview-${index}`, agentId: data.agent.identifier, agent: data.agent.name, text: detail }
    pushPreview(target, preview)
    return preview
  }

  function ensureActivity(data: DisplayEvent, index: number): AgentActivity {
    if (!batch) {
      batch = { kind: 'batch', key: `batch-${index}`, agents: [], previews: [], last: data }
      output.push(batch)
    }
    batch.last = data
    let activity = batch.agents.find(item => item.agent.identifier === data.agent.identifier)
    if (!activity) {
      activity = { key: `${batch.key}-${data.agent.identifier}`, agent: data.agent, steps: [], tokens: null, autoApprovals: 0, toolErrors: 0, last: data, lastTool: null, working: false }
      batch.agents.push(activity)
    }
    activity.lastTool = null
    activity.tokens = data.agent.total_tokens ?? activity.tokens
    latestActivities.set(data.agent.identifier, activity)
    return activity
  }

  props.events.forEach((data, index) => {
    if (data.name === 'CustomEvent') return // extension-defined payloads, not rendered here
    if (data.name === 'UserMessageEvent' || data.name === 'UserCommandEvent') {
      batch = null
      latestActivities.clear()
      output.push({ kind: 'event', key: `${data.name}-${index}`, data })
    } else if (data.name === 'ToolResultEvent') {
      // Results attach to their call in place; they never appear as their own item.
      const tool = toolItems.get(data.payload.tool_call_id)
      if (!tool) return
      tool.result = data
      const owner = toolOwners.get(data.payload.tool_call_id)
      if (owner && data.payload.is_error) owner.activity.toolErrors += 1
      if (owner) {
        owner.activity.last = data
        owner.activity.lastTool = owner.name
        owner.batch.last = data
        if (owner.preview) {
          const previewIndex = owner.batch.previews.indexOf(owner.preview)
          if (previewIndex >= 0) owner.batch.previews.splice(previewIndex, 1)
          owner.preview.text = `${owner.name} · ${t(data.payload.is_error ? 'stream.failed' : 'stream.completed')}`
          pushPreview(owner.batch, owner.preview)
        }
      }
    } else if (data.name === 'ModelWorkingEvent') {
      const current = ensureActivity(data, index)
      current.last = data
    } else if (data.name === 'ModelMessageEvent' && (data.span.parent !== null || (!data.payload.content.trim() && !uiPayloadOf(data)))) {
      const hasContent = !!data.payload.content.trim() || !!uiPayloadOf(data)
      if (data.payload.reasoning?.trim()) {
        const current = ensureActivity(data, index)
        current.last = data
        current.steps.push({ kind: 'reason', key: `reason-${index}`, event: data })
        addPreview(batch!, data, index, data.payload.reasoning)
      }
      if (hasContent) {
        batch = null
        latestActivities.delete(data.agent.identifier)
        output.push({ kind: 'event', key: `${data.name}-${index}`, data })
      }
    } else if (data.name === 'ToolCallEvent') {
      const item: ToolItem = { key: data.payload.tool_call_id || `tool-${index}`, call: data }
      if (data.payload.tool_call_id) toolItems.set(data.payload.tool_call_id, item)
      const current = ensureActivity(data, index)
      current.lastTool = toolSummary(data)
      const preview = addPreview(batch!, data, index, current.lastTool)
      if (data.payload.tool_call_id) toolOwners.set(data.payload.tool_call_id, { activity: current, batch: batch!, name: current.lastTool, preview })
      const last = current.steps.at(-1)
      if (last?.kind === 'tools') last.tools.push(item)
      else current.steps.push({ kind: 'tools', key: `steps-${item.key}`, tools: [item] })
      current.last = data
    } else if (data.name === 'ConfirmEvent') {
      const current = ensureActivity(data, index)
      // Auto-confirms keep the header count and render as a collapsed pill inside the batch.
      if (data.payload.source === 'auto') current.autoApprovals += 1
      current.steps.push({ kind: 'confirm', key: `confirm-${index}`, event: data })
      current.last = data
      addPreview(batch!, data, index, data.payload.prompt)
    } else {
      batch = null
      latestActivities.delete(data.agent.identifier)
      output.push({ kind: 'event', key: `${data.name}-${index}`, data })
    }
  })

  latestActivities.forEach(activity => { activity.working = props.runningAgents.has(activity.agent.identifier) })
  output.forEach(item => {
    if (item.kind === 'batch') {
      item.agents = item.agents.filter(activity => activity.steps.length || activity.autoApprovals || activity.working)
      const visibleAgents = new Set(item.agents.map(activity => activity.agent.identifier))
      item.previews = item.previews.filter(preview => visibleAgents.has(preview.agentId))
    }
  })
  return output.filter(item => item.kind !== 'batch' || item.agents.length)
})

function toolSummary(event: ToolCallDisplayEvent): string {
  const detail = Object.values(event.payload.args).find(value => typeof value === 'string' && value.trim())
  if (typeof detail !== 'string') return event.payload.tool_name
  return `${event.payload.tool_name} · ${detail.replace(/\s+/g, ' ').trim().slice(0, 120)}`
}

function detailCount(activity: AgentActivity): number {
  return activity.steps.reduce((total, step) => total + (step.kind === 'tools' ? step.tools.length : 1), 0)
}

function batchDetailCount(batch: BatchItem): number {
  return batch.agents.reduce((total, agent) => total + detailCount(agent), 0)
}

function batchErrorCount(batch: BatchItem): number {
  return batch.agents.reduce((total, agent) => total + agent.toolErrors, 0)
}

const previewBatchKey = computed(() => {
  const last = items.value.at(-1)
  return last?.kind === 'batch' ? last.key : null
})

// Render only a trailing window: mounting thousands of message components at
// once is what made long sessions crawl.
const INITIAL_WINDOW = 80
const EARLIER_BATCH = 120

const rendered = ref(INITIAL_WINDOW)
const totalItems = computed(() => items.value.length)
const startIndex = computed(() => Math.max(0, totalItems.value - rendered.value))
const visibleItems = computed(() => items.value.slice(startIndex.value))
const hasEarlier = computed(() => startIndex.value > 0)

watch(totalItems, (total, previous) => {
  if (previous === undefined) return
  // Keep an explicitly expanded history visible as live placeholders come and go.
  const minimum = Math.min(INITIAL_WINDOW, total)
  rendered.value = Math.min(total, Math.max(minimum, rendered.value + total - previous))
})

const root = ref<HTMLElement>()
const streamScroll = inject(streamScrollKey, null)

async function showEarlier() {
  const container = streamScroll?.container.value ?? root.value?.closest<HTMLElement>('.conversation') ?? null
  const previousHeight = container?.scrollHeight ?? 0
  const previousTop = container?.scrollTop ?? 0
  rendered.value = Math.min(totalItems.value, rendered.value + EARLIER_BATCH)
  await nextTick()
  // Compensate scrollTop so prepended items don't shift the view.
  if (container) container.scrollTop = container.scrollHeight - previousHeight + previousTop
}

function plainSnippet(raw: string): string {
  return raw
    .replace(/```[^\n]*\n?([\s\S]*?)```/g, ' $1 ')
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/(^|\n)\s{0,3}(?:#{1,6}\s+|>\s*|[-*+]\s+)/g, '$1')
    .replace(/[`*_~]/g, '')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 200)
}

const turnTicks = computed<TurnTick[]>(() => {
  const ticks: TurnTick[] = []
  for (const item of visibleItems.value) {
    if (item.kind !== 'event') continue
    if (isUser(item.data)) {
      const prompt = displayText(item.data).replace(/\s+/g, ' ').trim()
        || (item.data.name === 'UserMessageEvent' && item.data.payload.images.length ? `[${t('stream.attachedImage')}]` : '')
      if (!prompt) continue
      ticks.push({ key: item.key, prompt, reply: '', timestamp: item.data.timestamp })
    } else if (ticks.length && item.data.name === 'ModelMessageEvent' && item.data.payload.conclusive) {
      const raw = item.data.payload.content || uiPayloadOf(item.data)?.title || ''
      const snippet = plainSnippet(raw)
      if (snippet) ticks[ticks.length - 1].reply = snippet
    }
  }
  return ticks
})

const showTurnScrollbar = computed(() => turnTicks.value.length > 1 || (turnTicks.value.length === 1 && hasEarlier.value))

type NoticeEvent = Extract<DisplayEvent, { name: 'InfoEvent' | 'WarningEvent' | 'ErrorEvent' }>

function isPlainTextEvent(event: DisplayEvent): event is NoticeEvent {
  return event.name === 'InfoEvent' || event.name === 'WarningEvent' || event.name === 'ErrorEvent'
}

function text(event: DisplayEvent): string {
  if (event.name === 'UserMessageEvent') return event.payload.content
  if (event.name === 'ModelMessageEvent') return event.payload.content
  if (event.name === 'HTMLInfoEvent') return event.payload.html
  if (isPlainTextEvent(event)) return event.payload.message
  return JSON.stringify(event.payload, null, 2)
}

function label(event: DisplayEvent): string {
  if (event.name === 'ModelMessageEvent') return event.agent.name
  if (event.name === 'UserCommandEvent') return t('stream.command')
  if (event.name === 'InfoEvent') return t('stream.info')
  if (event.name === 'HTMLInfoEvent') return event.payload.title || t('stream.info')
  if (event.name === 'WarningEvent') return t('stream.warning')
  if (event.name === 'ErrorEvent') return t('stream.error')
  return event.name.replace(/Event$/, '').replace(/([a-z])([A-Z])/g, '$1 $2')
}

function isUser(event: DisplayEvent): boolean {
  return event.name === 'UserMessageEvent' || (event.name === 'InfoEvent' && event.payload.message.startsWith('[user] '))
}

function isIntermediate(event: DisplayEvent): boolean {
  return event.name === 'ModelMessageEvent' && !event.payload.conclusive
}

function displayText(event: DisplayEvent): string {
  const value = text(event)
  return event.name === 'InfoEvent' && isUser(event) ? value.slice(7) : value
}

function artifactRefs(event: DisplayEvent) {
  return event.name === 'ModelMessageEvent' ? artifactRefsOf(event) : []
}

// gallery banners only when the whole row can show thumbnails; mixed rows go compact
function artifactsBig(refs: ReturnType<typeof artifactRefs>) {
  return props.filesAvailable && refs.every(ref => ref.dir !== true && canThumb(ref.path))
}

const copiedKey = ref('')
let copyTimer = 0

async function copyMessage(key: string, event: DisplayEvent) {
  await copyText(uiPayloadOf(event)?.html ?? displayText(event))
  copiedKey.value = key
  window.clearTimeout(copyTimer)
  copyTimer = window.setTimeout(() => { copiedKey.value = '' }, 1600)
}

onBeforeUnmount(() => window.clearTimeout(copyTimer))

</script>

<template>
  <div ref="root" class="stream">
    <div v-if="hasEarlier" class="stream-earlier">
      <button type="button" @click="showEarlier">
        <ArrowUp :size="13" />
        {{ t('stream.loadEarlier') }}
        <em>{{ t('stream.hiddenCount', { n: startIndex }) }}</em>
      </button>
    </div>
    <template v-for="item in visibleItems" :key="item.key">
      <details v-if="item.kind === 'batch'" class="activity-batch" :class="{ 'single-agent': item.agents.length === 1, 'has-preview': item.key === previewBatchKey && !!item.previews.length }">
        <summary class="batch-header">
          <span class="batch-heading">
            <ChevronRight :size="12" class="chevron" />
            <span class="batch-title">{{ item.agents.length === 1 ? item.agents[0].agent.name : t('stream.agentActivity') }}</span>
            <span v-if="item.agents.some(agent => agent.working)" class="tool-state">
              <Clock3 :size="12" />
              {{ t('stream.running') }}
            </span>
            <span v-if="item.agents.length > 1" class="batch-meta">· {{ t('stream.agents', { n: item.agents.length }) }}</span>
            <span v-if="batchDetailCount(item)" class="batch-meta">· {{ t('stream.details', { n: batchDetailCount(item) }) }}</span>
            <span v-if="item.agents.length === 1 && item.agents[0].autoApprovals" class="turn-approvals" :title="t('confirm.autoConfirmed')">· <Check :size="11" /> {{ item.agents[0].autoApprovals }}</span>
            <span v-if="batchErrorCount(item)" class="batch-errors" :title="t('stream.toolErrors', { n: batchErrorCount(item) })">· <TriangleAlert :size="11" /> {{ batchErrorCount(item) }}</span>
            <span v-if="item.agents.length === 1 && item.agents[0].tokens !== null" class="token-usage" :title="t('stream.tokensTitle')">· {{ formatTokens(item.agents[0].tokens!) }} {{ t('app.tokens') }}</span>
            <time :title="fullEventTime(item.last)">{{ eventTime(item.last) }}</time>
          </span>
          <ActivityPreview v-if="item.key === previewBatchKey && item.previews.length" :previews="item.previews" :single="item.agents.length === 1" />
        </summary>
        <div class="batch-agents" :class="{ single: item.agents.length === 1 }">
          <component :is="item.agents.length > 1 ? 'details' : 'div'" v-for="agent in item.agents" :key="agent.key" class="turn">
            <summary v-if="item.agents.length > 1" class="turn-header">
              <ChevronRight :size="12" class="chevron" />
              <span class="turn-agent">{{ agent.agent.name }}</span>
              <span v-if="agent.working" class="tool-state"><Clock3 :size="12" />{{ t('stream.running') }}</span>
              <span v-if="detailCount(agent)">· {{ t('stream.details', { n: detailCount(agent) }) }}</span>
              <span v-if="agent.autoApprovals" class="turn-approvals" :title="t('confirm.autoConfirmed')">· <Check :size="11" /> {{ agent.autoApprovals }}</span>
              <span v-if="agent.toolErrors" class="batch-errors" :title="t('stream.toolErrors', { n: agent.toolErrors })">· <TriangleAlert :size="11" /> {{ agent.toolErrors }}</span>
              <span v-if="agent.tokens !== null" class="token-usage" :title="t('stream.tokensTitle')">· {{ formatTokens(agent.tokens) }} {{ t('app.tokens') }}</span>
              <time :title="fullEventTime(agent.last)">{{ eventTime(agent.last) }}</time>
            </summary>
            <div class="turn-steps">
              <template v-for="step in agent.steps" :key="step.key">
                <details v-if="step.kind === 'reason'" class="reasoning">
                  <summary><ChevronRight :size="11" class="chevron" />{{ t('stream.reasoning') }}</summary>
                  <MarkdownText :content="step.event.payload.reasoning!" :enabled="markdown" />
                </details>
                <ToolCalls v-else-if="step.kind === 'tools'" :tools="step.tools" />
                <ConfirmPill v-else :event="step.event" />
              </template>
            </div>
          </component>
        </div>
      </details>

      <template v-else>
        <div
          v-if="item.data.name === 'AgentBindEvent' || item.data.name === 'AgentUnbindEvent'"
          class="agent-lifecycle"
          :class="{ bound: item.data.name === 'AgentBindEvent' }"
          role="note"
        >
          <Link v-if="item.data.name === 'AgentBindEvent'" :size="12" />
          <Unlink v-else :size="12" />
          <span>{{ t(item.data.name === 'AgentBindEvent' ? 'stream.agentBound' : 'stream.agentUnbound', { agent: item.data.agent.name }) }}</span>
          <time :title="fullEventTime(item.data)">{{ eventTime(item.data) }}</time>
        </div>

        <section v-else-if="item.data.name === 'ShowHelpEvent'" class="command-result">
          <header><Terminal :size="15" /> {{ t('stream.availableCommands') }}</header>
          <div v-for="command in item.data.payload.commands" :key="command.name" class="command-line">
            <code>/{{ command.name }}</code><span>{{ command.description }}</span>
          </div>
        </section>

        <section v-else-if="item.data.name === 'ShowToolsEvent'" class="tools-result">
          <header><Wrench :size="15" /> {{ t('stream.tools') }} <span>{{ item.data.payload.tools.length }}</span></header>
          <div v-if="!item.data.payload.tools.length" class="tools-empty">{{ t('stream.noTools') }}</div>
          <div v-for="tool in item.data.payload.tools" v-else :key="tool.name" class="tool-listing">
            <div class="tool-listing-name">
              <code>{{ tool.name }}</code>
              <span v-for="capability in tool.required_capabilities" :key="capability" class="capability-chip">{{ capability }}</span>
            </div>
            <p>{{ tool.description || t('stream.noDescription') }}</p>
          </div>
        </section>

        <section v-else-if="item.data.name === 'ShowExtensionsEvent'" class="extensions-result">
          <header><Puzzle :size="15" /> {{ item.data.payload.title || t('stream.extensions') }} <span>{{ item.data.payload.extensions.length }}</span></header>
          <div v-if="!item.data.payload.extensions.length" class="tools-empty">{{ item.data.payload.title ? t('stream.noListedItems') : t('stream.noExtensions') }}</div>
          <div v-for="ext in item.data.payload.extensions" v-else :key="ext.name" class="tool-listing">
            <div class="tool-listing-name">
              <code>{{ ext.name }}</code>
              <span class="extension-chip" :class="ext.status">{{ ext.status }}</span>
            </div>
            <div>
              <p>{{ ext.description || t('stream.noDescription') }}</p>
              <p v-if="ext.reason" class="extension-reason" :class="ext.status">{{ ext.reason }}</p>
            </div>
          </div>
        </section>

        <section v-else-if="item.data.name === 'ShowHistoryEvent'" class="history-result">
          <header>{{ t('stream.conversationHistory') }}</header>
          <div v-for="(message, index) in item.data.payload.history" :key="index" class="history-line">
            <span>{{ message.role }}</span>
            <pre>{{ typeof message.content === 'string' ? message.content : JSON.stringify(message.content, null, 2) }}</pre>
          </div>
        </section>

        <div v-else-if="item.data.name === 'UserCommandEvent'" class="command-invocation">
          <Terminal :size="13" /><span>/{{ item.data.payload.name }}<template v-if="item.data.payload.arguments">{{ ' ' + item.data.payload.arguments }}</template></span>
        </div>

        <section v-else-if="item.data.name === 'HTMLInfoEvent'" class="html-info-result">
          <header v-if="item.data.payload.title">{{ item.data.payload.title }}</header>
          <HtmlText :content="item.data.payload.html" />
        </section>

        <div
          v-else-if="isPlainTextEvent(item.data) && !isUser(item.data)"
          class="stream-notice"
          :class="{ warning: item.data.name === 'WarningEvent', error: item.data.name === 'ErrorEvent' }"
          role="note"
          :aria-label="label(item.data)"
          :title="t('stream.fromAgent', { agent: item.data.agent.name })"
        >
          <Info v-if="item.data.name === 'InfoEvent'" :size="13" />
          <TriangleAlert v-else-if="item.data.name === 'WarningEvent'" :size="13" />
          <CircleAlert v-else :size="13" />
          <div class="notice-content">
            <span class="notice-meta">
              <button
                type="button"
                class="message-copy"
                :title="t('stream.copyMessage')"
                :class="{ copied: copiedKey === item.key }"
                @click="copyMessage(item.key, item.data)"
              >
                <Copy v-if="copiedKey !== item.key" :size="12" />
                <Check v-else :size="12" />
              </button>
              <time :title="fullEventTime(item.data)">{{ eventTime(item.data) }}</time>
            </span>
            <MarkdownText :content="displayText(item.data)" :enabled="markdown" plain />
          </div>
        </div>

        <article v-else class="message" :data-turn-key="isUser(item.data) ? item.key : undefined" :class="{
          user: isUser(item.data),
          intermediate: isIntermediate(item.data),
        }">
          <div class="message-label">
            {{ isUser(item.data) ? t('stream.you') : label(item.data) }}
            <template v-if="item.data.name === 'UserMessageEvent'">
              <span class="message-recipient">{{ t('stream.to') }}</span> {{ item.data.agent.name }}
            </template>
            <template v-if="item.data.name === 'ModelMessageEvent'">
              <Ellipsis v-if="isIntermediate(item.data)" :size="11" />
              <span v-else class="message-recipient">·</span>
              <span v-if="item.data.agent.total_tokens != null" class="token-usage" :title="t('stream.tokensTitle')">{{ formatTokens(item.data.agent.total_tokens) }} {{ t('app.tokens') }}</span>
            </template>
            <span class="message-meta">
              <button
                type="button"
                class="message-copy"
                :title="t('stream.copyMessage')"
                :class="{ copied: copiedKey === item.key }"
                @click="copyMessage(item.key, item.data)"
              >
                <Copy v-if="copiedKey !== item.key" :size="12" />
                <Check v-else :size="12" />
              </button>
              <time :title="fullEventTime(item.data)">{{ eventTime(item.data) }}</time>
            </span>
          </div>
          <details v-if="item.data.name === 'ModelMessageEvent' && item.data.payload.reasoning" class="reasoning">
            <summary><ChevronRight :size="11" class="chevron" />{{ t('stream.reasoning') }}</summary>
            <MarkdownText :content="item.data.payload.reasoning" :enabled="markdown" />
          </details>
          <UiFrame
            v-if="uiPayloadOf(item.data)"
            :ui="uiPayloadOf(item.data)!"
            :files-available="filesAvailable"
            @send="emit('genUiSend', $event)"
            @draft="emit('genUiDraft', $event)"
            @open-file="(path, dir) => emit('previewArtifact', path, dir)"
          />
          <CollapsibleMessage v-else-if="item.data.name === 'ModelMessageEvent' && displayText(item.data)" :collapsible="!!selectedAgentId && item.data.agent.identifier !== selectedAgentId">
            <MarkdownText :content="displayText(item.data)" :enabled="markdown" />
          </CollapsibleMessage>
          <MarkdownText v-else-if="displayText(item.data)" :content="displayText(item.data)" :enabled="markdown" :plain="isPlainTextEvent(item.data)" />
          <div v-if="artifactRefs(item.data).length" class="artifact-refs">
            <ArtifactRefCard
              v-for="ref in artifactRefs(item.data)"
              :key="ref.path"
              :artifact="ref"
              :agent-id="item.data.agent.identifier"
              :preview-enabled="filesAvailable"
              :big="artifactsBig(artifactRefs(item.data))"
              @activate="emit('previewArtifact', ref.path, ref.dir === true)"
            />
          </div>
          <div v-if="item.data.name === 'UserMessageEvent' && item.data.payload.images.length" class="message-images">
            <a v-for="image in item.data.payload.images" :key="image.value" :href="image.value" target="_blank" rel="noopener noreferrer">
              <img :src="image.value" :alt="t('stream.attachedImage')">
            </a>
          </div>
        </article>
      </template>
    </template>
    <Teleport v-if="showTurnScrollbar && streamScroll?.area.value" :to="streamScroll.area.value">
      <TurnScrollbar
        :ticks="turnTicks"
        :has-earlier="hasEarlier"
        :container="streamScroll.container.value ?? null"
        @load-earlier="showEarlier"
      />
    </Teleport>
  </div>
</template>

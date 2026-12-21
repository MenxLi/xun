<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

export interface TurnTick {
  key: string
  prompt: string
  reply: string
  timestamp: number
}

const props = defineProps<{
  ticks: TurnTick[]
  hasEarlier: boolean
  container: HTMLElement | null
}>()

const emit = defineEmits<{ loadEarlier: [] }>()
const { t } = useI18n()

const root = ref<HTMLElement>()
const rail = ref<HTMLElement>()
const activeKey = ref('')
const hoveredIndex = ref<number | null>(null)
const popoverTop = ref(0)

const hoveredTick = computed(() => (hoveredIndex.value === null ? null : props.ticks[hoveredIndex.value] ?? null))

const timeFormatter = new Intl.DateTimeFormat(undefined, {
  month: 'short',
  day: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
})

function formatTurnTime(timestamp: number): string {
  return timeFormatter.format(timestamp * 1000)
}

function tickWidth(index: number, key: string): number {
  const base = key === activeKey.value ? 11 : 8
  if (hoveredIndex.value === null) return base
  const distance = Math.abs(index - hoveredIndex.value)
  const wave = [15, 12, 10, 9][distance] ?? 8
  return Math.max(base, wave)
}

let rafId = 0

function syncActive() {
  const el = props.container
  if (!el || !props.ticks.length) {
    activeKey.value = ''
    return
  }
  const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight <= 8
  if (nearBottom) {
    activeKey.value = props.ticks[props.ticks.length - 1].key
    return
  }
  const containerTop = el.getBoundingClientRect().top
  const threshold = Math.min(120, el.clientHeight * 0.25)
  let current = props.ticks[0].key
  for (const node of el.querySelectorAll<HTMLElement>('[data-turn-key]')) {
    const key = node.dataset.turnKey
    if (!key) continue
    if (node.getBoundingClientRect().top - containerTop <= threshold) current = key
    else break
  }
  activeKey.value = current
}

function scheduleSync() {
  if (rafId) return
  rafId = window.requestAnimationFrame(() => {
    rafId = 0
    syncActive()
  })
}

function onHover(index: number, event: MouseEvent | FocusEvent) {
  hoveredIndex.value = index
  const target = event.currentTarget as HTMLElement | null
  const host = root.value
  if (!target || !host) return
  const hostRect = host.getBoundingClientRect()
  const targetRect = target.getBoundingClientRect()
  const center = targetRect.top - hostRect.top + targetRect.height / 2
  const pad = Math.min(28, hostRect.height / 2)
  popoverTop.value = Math.max(pad, Math.min(hostRect.height - pad, center))
}

function clearHover() {
  hoveredIndex.value = null
}

function jumpTo(key: string) {
  const el = props.container
  if (!el) return
  const target = el.querySelector<HTMLElement>(`[data-turn-key="${CSS.escape(key)}"]`)
  if (!target) return
  const top = target.getBoundingClientRect().top - el.getBoundingClientRect().top + el.scrollTop - 24
  activeKey.value = key
  el.scrollTo({ top: Math.max(0, top), behavior: 'smooth' })
}

watch(() => props.container, (el, _, onCleanup) => {
  if (!el) return
  el.addEventListener('scroll', scheduleSync, { passive: true })
  const observer = new ResizeObserver(scheduleSync)
  observer.observe(el)
  nextTick(syncActive)
  onCleanup(() => {
    el.removeEventListener('scroll', scheduleSync)
    observer.disconnect()
  })
}, { immediate: true })

watch(() => props.ticks, () => nextTick(syncActive))

watch(activeKey, key => {
  if (!key || !rail.value) return
  rail.value.querySelector<HTMLElement>(`[data-tick-key="${CSS.escape(key)}"]`)?.scrollIntoView({ block: 'nearest' })
})

onBeforeUnmount(() => {
  if (rafId) window.cancelAnimationFrame(rafId)
})
</script>

<template>
  <nav
    ref="root"
    class="turn-scrollbar"
    :aria-label="t('stream.turnNavigation')"
    @mouseleave="clearHover"
  >
    <div ref="rail" class="turn-rail" :class="{ 'has-earlier': hasEarlier }">
      <button
        v-if="hasEarlier"
        type="button"
        class="turn-earlier-fade"
        :title="t('stream.loadEarlier')"
        :aria-label="t('stream.loadEarlier')"
        @click="emit('loadEarlier')"
        @mouseenter="clearHover"
      >
        <span /><span /><span />
      </button>
      <button
        v-for="(tick, index) in ticks"
        :key="tick.key"
        type="button"
        class="turn-tick"
        :class="{ active: tick.key === activeKey, hovered: hoveredIndex === index }"
        :data-tick-key="tick.key"
        :aria-label="tick.prompt"
        :aria-current="tick.key === activeKey ? 'location' : undefined"
        @mouseenter="onHover(index, $event)"
        @focus="onHover(index, $event)"
        @blur="clearHover"
        @click="jumpTo(tick.key)"
      >
        <span class="turn-tick-bar" :style="{ width: `${tickWidth(index, tick.key)}px` }" />
      </button>
    </div>

    <Transition name="turn-popover-fade">
      <div
        v-if="hoveredTick"
        class="turn-popover"
        :style="{ top: `${popoverTop}px` }"
        role="tooltip"
      >
        <div class="turn-popover-prompt">{{ hoveredTick.prompt }}</div>
        <div v-if="hoveredTick.reply" class="turn-popover-reply">{{ hoveredTick.reply }}</div>
        <time class="turn-popover-time">{{ formatTurnTime(hoveredTick.timestamp) }}</time>
      </div>
    </Transition>
  </nav>
</template>

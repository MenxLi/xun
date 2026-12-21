<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'

defineOptions({ inheritAttrs: false })
defineProps<{ tag?: string }>()

const scroller = ref<HTMLElement>()
const overflow = ref(false)
const thumbHeight = ref(0)
const thumbTop = ref(0)
const shown = ref(false)
const dragging = ref(false)

let hovering = false
let hideTimer = 0
let dragStartY = 0
let dragStartTop = 0
let resizeObserver: ResizeObserver | null = null
let mutationObserver: MutationObserver | null = null

const TRACK_PAD = 4

function sync() {
  const el = scroller.value
  if (!el) return
  const { clientHeight, scrollHeight, scrollTop } = el
  const maxScroll = scrollHeight - clientHeight
  if (maxScroll <= 1) {
    overflow.value = false
    return
  }
  overflow.value = true
  const track = Math.max(1, clientHeight - TRACK_PAD * 2)
  const height = Math.max(24, Math.min(track, (clientHeight / scrollHeight) * track))
  thumbHeight.value = height
  thumbTop.value = TRACK_PAD + (scrollTop / maxScroll) * Math.max(0, track - height)
}

function scheduleHide(delay = 800) {
  window.clearTimeout(hideTimer)
  hideTimer = window.setTimeout(() => {
    if (!hovering && !dragging.value) shown.value = false
  }, delay)
}

function onScroll() {
  sync()
  shown.value = true
  scheduleHide(800)
}

function onEnter() {
  hovering = true
  sync()
  shown.value = true
  window.clearTimeout(hideTimer)
}

function onLeave() {
  hovering = false
  scheduleHide(400)
}

function startDrag(event: PointerEvent) {
  const el = scroller.value
  const target = event.currentTarget as HTMLElement | null
  if (!el || !target) return
  dragging.value = true
  shown.value = true
  dragStartY = event.clientY
  dragStartTop = el.scrollTop
  target.setPointerCapture(event.pointerId)
}

function onDrag(event: PointerEvent) {
  const el = scroller.value
  if (!dragging.value || !el) return
  const track = Math.max(1, el.clientHeight - TRACK_PAD * 2 - thumbHeight.value)
  const maxScroll = el.scrollHeight - el.clientHeight
  el.scrollTop = dragStartTop + ((event.clientY - dragStartY) / track) * maxScroll
}

function endDrag(event: PointerEvent) {
  if (!dragging.value) return
  dragging.value = false
  const target = event.currentTarget as HTMLElement | null
  if (target?.hasPointerCapture(event.pointerId)) target.releasePointerCapture(event.pointerId)
  scheduleHide(500)
}

onMounted(() => {
  const el = scroller.value
  if (!el) return
  sync()
  resizeObserver = new ResizeObserver(sync)
  resizeObserver.observe(el)
  mutationObserver = new MutationObserver(sync)
  mutationObserver.observe(el, { childList: true })
})

onBeforeUnmount(() => {
  window.clearTimeout(hideTimer)
  resizeObserver?.disconnect()
  mutationObserver?.disconnect()
})

defineExpose({ el: scroller })
</script>

<template>
  <div class="overlay-scroll" @mouseenter="onEnter" @mouseleave="onLeave">
    <component :is="tag ?? 'div'" ref="scroller" v-bind="$attrs" class="overlay-scroll-body" @scroll.passive="onScroll">
      <slot />
    </component>
    <div
      v-if="overflow"
      class="overlay-scroll-thumb"
      :class="{ visible: shown || dragging, dragging }"
      :style="{ height: `${thumbHeight}px`, transform: `translateY(${thumbTop}px)` }"
      aria-hidden="true"
      @pointerdown.prevent="startDrag"
      @pointermove="onDrag"
      @pointerup="endDrag"
      @pointercancel="endDrag"
    />
  </div>
</template>

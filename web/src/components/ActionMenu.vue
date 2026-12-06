<script lang="ts">
let closeActiveMenu: (() => void) | null = null
</script>

<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'

const props = defineProps<{ anchor: HTMLElement | null }>()
const emit = defineEmits<{ close: [] }>()

const menuEl = ref<HTMLElement>()
const style = ref<Record<string, string>>({})
let listening = false

function close() {
  if (closeActiveMenu === close) closeActiveMenu = null
  emit('close')
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') close()
}

function onScroll(event: Event) {
  if (!menuEl.value?.contains(event.target as Node)) close()
}

function setListeners(active: boolean) {
  if (active === listening) return
  listening = active
  if (active) {
    document.addEventListener('click', close)
    document.addEventListener('keydown', onKeydown)
    window.addEventListener('resize', close)
    window.addEventListener('scroll', onScroll, true)
  } else {
    document.removeEventListener('click', close)
    document.removeEventListener('keydown', onKeydown)
    window.removeEventListener('resize', close)
    window.removeEventListener('scroll', onScroll, true)
  }
}

async function place(anchor: HTMLElement) {
  style.value = { visibility: 'hidden' }
  await nextTick()
  if (props.anchor !== anchor || !menuEl.value) return
  const rect = anchor.getBoundingClientRect()
  const margin = 6
  const width = menuEl.value.offsetWidth || 176
  const height = menuEl.value.offsetHeight || 74
  const top = rect.bottom + 4 + height <= window.innerHeight - margin
    ? rect.bottom + 4
    : rect.top - height - 4
  style.value = {
    top: `${Math.max(margin, Math.min(top, window.innerHeight - height - margin))}px`,
    left: `${Math.max(margin, Math.min(rect.right - width, window.innerWidth - width - margin))}px`,
  }
}

watch(() => props.anchor, anchor => {
  if (anchor) {
    if (closeActiveMenu && closeActiveMenu !== close) closeActiveMenu()
    closeActiveMenu = close
    setListeners(true)
    void place(anchor)
  } else {
    if (closeActiveMenu === close) closeActiveMenu = null
    setListeners(false)
  }
}, { immediate: true })

onBeforeUnmount(() => {
  setListeners(false)
  if (closeActiveMenu === close) closeActiveMenu = null
})
</script>

<template>
  <Teleport to="body">
    <div v-if="anchor" ref="menuEl" class="action-menu" :style="style" @click.stop>
      <slot />
    </div>
  </Teleport>
</template>

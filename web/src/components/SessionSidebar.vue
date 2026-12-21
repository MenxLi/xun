<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { GitBranch, LoaderCircle, LogOut, MoreHorizontal, Pencil, Plus, Search, Trash2, X } from 'lucide-vue-next'
import ActionMenu from './ActionMenu.vue'
import AppDialog from './AppDialog.vue'
import OverlayScroll from './OverlayScroll.vue'
import ResizeHandle from './ResizeHandle.vue'
import { logout } from '../api'
import { useSettingsStore } from '../stores/settings'
import type { SessionInfo } from '../types'

const props = defineProps<{
  sessions: SessionInfo[]
  currentPath: string
  canManage: boolean
  canFork: boolean
  busy: boolean
  error: string
}>()
const emit = defineEmits<{
  close: []
  create: []
  rename: [session: SessionInfo, name: string]
  fork: [session: SessionInfo]
  remove: [session: SessionInfo]
  reorder: [paths: string[]]
  select: [path: string]
}>()

const settings = useSettingsStore()
const { t } = useI18n()
const query = ref('')
const visibleSessions = computed(() => {
  const q = query.value.trim().toLowerCase()
  return q ? props.sessions.filter((s) => s.name.toLowerCase().includes(q)) : props.sessions
})
const renamingPath = ref<string | null>(null)
const renameName = ref('')
const renameInput = ref<HTMLInputElement>()
const listRef = ref<InstanceType<typeof OverlayScroll> | null>(null)
const draggingPath = ref<string | null>(null)
const dropGap = ref<number | null>(null)
let cleanupDrag: (() => void) | null = null

const canReorder = computed(() =>
  props.canManage && !props.busy && props.sessions.length > 1 && !query.value.trim() && renamingPath.value === null,
)

// v-for string refs bind as arrays, so the inline-edit input uses a function ref
function setRenameInput(el: unknown, path: string) {
  if (el && path === renamingPath.value) renameInput.value = el as HTMLInputElement
}

function computeDropGap(clientY: number): number | null {
  const container = listRef.value?.el
  if (!container || !draggingPath.value) return null
  const rows = container.querySelectorAll<HTMLElement>('.session-row')
  if (!rows.length) return null
  let gap = rows.length
  for (let i = 0; i < rows.length; i++) {
    const rect = rows[i].getBoundingClientRect()
    if (clientY < rect.top + rect.height / 2) {
      gap = i
      break
    }
  }
  const fromIndex = props.sessions.findIndex(s => s.path === draggingPath.value)
  if (fromIndex === -1 || gap === fromIndex || gap === fromIndex + 1) return null
  return gap
}

function cancelDrag() {
  cleanupDrag?.()
}

function onRowPointerDown(session: SessionInfo, event: PointerEvent) {
  if (!canReorder.value || event.button !== 0 || event.pointerType !== 'mouse') return
  if ((event.target as HTMLElement | null)?.closest('.session-actions, input')) return

  cancelDrag()
  const startY = event.clientY
  const pointerId = event.pointerId
  const controller = new AbortController()
  const { signal } = controller
  let active = false

  const stop = (commit: boolean) => {
    const movedPath = draggingPath.value
    const gap = dropGap.value
    controller.abort()
    document.body.classList.remove('reordering-sessions')
    draggingPath.value = null
    dropGap.value = null
    cleanupDrag = null
    if (!active) return
    const blockClick = (e: MouseEvent) => {
      e.stopPropagation()
      e.preventDefault()
    }
    window.addEventListener('click', blockClick, { capture: true, once: true })
    window.setTimeout(() => window.removeEventListener('click', blockClick, { capture: true }), 0)
    if (!commit || !movedPath || gap === null) return
    const next = props.sessions.map(s => s.path)
    const fromIndex = next.indexOf(movedPath)
    if (fromIndex === -1) return
    next.splice(fromIndex, 1)
    next.splice(gap > fromIndex ? gap - 1 : gap, 0, movedPath)
    emit('reorder', next)
  }

  const move = (next: PointerEvent) => {
    if (next.pointerId !== pointerId) return
    if (!active) {
      if (Math.abs(next.clientY - startY) < 5) return
      active = true
      closeMenu()
      window.getSelection()?.removeAllRanges()
      draggingPath.value = session.path
      document.body.classList.add('reordering-sessions')
    }
    next.preventDefault()
    const container = listRef.value?.el
    if (container && container.scrollHeight > container.clientHeight) {
      const rect = container.getBoundingClientRect()
      if (next.clientY < rect.top + 28) container.scrollTop -= 8
      else if (next.clientY > rect.bottom - 28) container.scrollTop += 8
    }
    dropGap.value = computeDropGap(next.clientY)
  }

  cleanupDrag = () => stop(false)
  window.addEventListener('pointermove', move, { signal })
  window.addEventListener('pointerup', e => { if (e.pointerId === pointerId) stop(true) }, { signal })
  window.addEventListener('pointercancel', e => { if (e.pointerId === pointerId) stop(false) }, { signal })
  window.addEventListener('blur', () => stop(false), { signal })
  window.addEventListener('keydown', e => {
    if (e.key === 'Escape') {
      e.preventDefault()
      stop(false)
    }
  }, { signal })
}

watch(canReorder, ok => { if (!ok) cancelDrag() })
onBeforeUnmount(cancelDrag)

const removing = ref<SessionInfo | null>(null)
const logoutOpen = ref(false)
const activeSession = ref<SessionInfo | null>(null)
const menuAnchor = ref<HTMLElement | null>(null)

function toggleMenu(session: SessionInfo, event: MouseEvent) {
  if (activeSession.value?.path === session.path) {
    closeMenu()
    return
  }
  activeSession.value = session
  menuAnchor.value = event.currentTarget as HTMLElement
}

function closeMenu() {
  activeSession.value = null
  menuAnchor.value = null
}

function confirmFork(session: SessionInfo) {
  closeMenu()
  if (!props.busy) emit('fork', session)
}

function beginRename(session: SessionInfo) {
  closeMenu()
  if (!props.canManage || props.busy) return
  renamingPath.value = session.path
  renameName.value = session.name
  void nextTick(() => {
    renameInput.value?.focus()
    renameInput.value?.select()
  })
}

function cancelRename() {
  renamingPath.value = null
  renameName.value = ''
}

function submitRename(session: SessionInfo) {
  if (renamingPath.value !== session.path) return
  const nextName = renameName.value.trim()
  cancelRename()
  if (nextName && nextName !== session.name) {
    emit('rename', session, nextName)
  }
}

function confirmRemove(session: SessionInfo) {
  closeMenu()
  if (!props.busy && props.sessions.length > 1) removing.value = session
}

function remove() {
  if (!removing.value || props.busy) return
  emit('remove', removing.value)
  removing.value = null
}

const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value))

function resizeWidth(delta: number) {
  // keep the chat pane usable
  const max = Math.min(420, Math.max(180, window.innerWidth * 0.45))
  settings.sessionsWidth = clamp(settings.sessionsWidth + delta, 180, max)
}
</script>

<template>
  <aside class="session-sidebar" :style="{ '--sidebar-w': `${settings.sessionsWidth}px` }">
    <ResizeHandle class="edge-right" orientation="horizontal" @drag="resizeWidth" @reset="settings.sessionsWidth = 216" />
    <header class="session-header">
      <div>
        <span class="eyebrow">Xun</span>
        <strong>{{ t('sessions.title') }}</strong>
      </div>
      <div class="session-header-actions">
        <button v-if="canManage" class="icon-button" :title="t('sessions.newSession')" :disabled="busy" @click="emit('create')">
          <LoaderCircle v-if="busy && !removing" :size="15" class="spinning" />
          <Plus v-else :size="16" />
        </button>
        <button class="icon-button mobile-close" :title="t('sessions.closeSessions')" @click="emit('close')"><X :size="17" /></button>
      </div>
    </header>

    <div class="session-search sidebar-search">
      <Search :size="13" />
      <input v-model="query" type="search" :placeholder="t('sessions.searchSessions')" :aria-label="t('sessions.searchSessions')">
      <button v-if="query" class="icon-button" @click="query = ''"><X :size="12" /></button>
    </div>

    <div v-if="error" class="session-error">{{ error }}</div>
    <OverlayScroll ref="listRef" tag="nav" class="session-list" :aria-label="t('sessions.title')">
      <div v-if="!visibleSessions.length" class="session-empty">{{ t('sessions.noSessionsFound') }}</div>
      <div
        v-for="(session, index) in visibleSessions"
        :key="session.path"
        class="session-row"
        :class="{
          active: session.path === currentPath,
          dragging: draggingPath === session.path,
          'drop-before': dropGap === index,
          'drop-after': dropGap === visibleSessions.length && index === visibleSessions.length - 1,
        }"
        @pointerdown="onRowPointerDown(session, $event)"
      >
        <div v-if="renamingPath === session.path" class="session-select session-inline-edit">
          <i class="session-status" :class="session.status" />
          <input
            :ref="(el) => setRenameInput(el, session.path)"
            v-model="renameName"
            maxlength="80"
            :aria-label="t('sessions.sessionName')"
            @keydown.enter.prevent="submitRename(session)"
            @keydown.esc.prevent.stop="cancelRename"
            @blur="submitRename(session)"
          >
        </div>
        <template v-else>
          <button
            class="session-select"
            type="button"
            :title="`${session.name} · ${t(`sessions.${session.status}`)}`"
            :aria-current="session.path === currentPath ? 'page' : undefined"
            @click="emit('select', session.path)"
            @dblclick="beginRename(session)"
          >
            <i class="session-status" :class="session.status" :aria-label="t(`sessions.${session.status}`)" />
            <span class="session-name">{{ session.name }}</span>
          </button>
          <div v-if="canManage" class="session-actions" :class="{ open: activeSession?.path === session.path }" @click.stop>
            <button class="icon-button" type="button" :title="t('sessions.sessionActions')" :disabled="busy" :aria-expanded="activeSession?.path === session.path" @click="toggleMenu(session, $event)"><MoreHorizontal :size="14" /></button>
          </div>
        </template>
      </div>
    </OverlayScroll>

    <footer class="session-footer">
      <button class="session-logout" type="button" :title="t('sessions.logout')" @click="logoutOpen = true">
        <LogOut :size="14" /><span>{{ t('sessions.logout') }}</span>
      </button>
    </footer>

    <ActionMenu :anchor="menuAnchor" @close="closeMenu">
      <template v-if="activeSession">
        <button @click="beginRename(activeSession)"><Pencil :size="14" /><span>{{ t('sessions.renameSession') }}</span></button>
        <button v-if="canFork" :title="busy ? t('sessions.busyCannotFork') : undefined" :disabled="busy" @click="confirmFork(activeSession)"><GitBranch :size="14" /><span>{{ t('sessions.forkSession') }}</span></button>
        <button class="danger" :title="sessions.length === 1 ? t('sessions.lastCannotRemove') : undefined" :disabled="busy || sessions.length === 1" @click="confirmRemove(activeSession)"><Trash2 :size="14" /><span>{{ t('sessions.removeSession') }}</span></button>
      </template>
    </ActionMenu>

    <AppDialog :open="removing !== null" :title="t('sessions.removeSession')" :confirm-label="t('common.remove')" danger :busy="busy" @close="removing = null" @confirm="remove">
      <i18n-t keypath="sessions.removeConfirm" scope="global" tag="p">
        <template #name><strong>{{ removing?.name }}</strong></template>
      </i18n-t>
    </AppDialog>

    <AppDialog :open="logoutOpen" :title="t('sessions.logout')" :confirm-label="t('sessions.logout')" danger @close="logoutOpen = false" @confirm="void logout()">
      <p>{{ t('sessions.logoutConfirm') }}</p>
    </AppDialog>
  </aside>
</template>

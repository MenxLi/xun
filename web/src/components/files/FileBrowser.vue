<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { ComponentPublicInstance } from 'vue'
import { useI18n } from 'vue-i18n'
import { Bot, ChevronRight, ChevronsDownUp, Download, File, FilePlus, Folder, FolderArchive, FolderPlus, FolderUp, GitBranch, Globe, Info, LoaderCircle, MoreHorizontal, Pencil, RefreshCw, Search, Trash2, Upload, X } from 'lucide-vue-next'
import ActionMenu from '../ActionMenu.vue'
import FilePreview from '../preview/FilePreview.vue'
import FileInfoDialog from './FileInfoDialog.vue'
import GitChangesPanel from './GitChangesPanel.vue'
import ServeStrip from './ServeStrip.vue'
import AppDialog from '../AppDialog.vue'
import OverlayScroll from '../OverlayScroll.vue'
import ResizeHandle from '../ResizeHandle.vue'
import UploadNotice from './UploadNotice.vue'
import { api, errorMessage } from '../../api'
import { useFileUpload } from './upload'
import { parentOf, resolveRelative, useFileTree } from './useFileTree'
import { asFileInfo } from '../preview/preview'
import type { AgentInfo, FileEntry, FileInfo, PathInfo, SavedFile } from '../../types'
import { useSettingsStore } from '../../stores/settings'
import type { BrowserState } from '../../stores/sessionBuffers'

const props = defineProps<{ agents: AgentInfo[]; agentId: string; available: boolean | null; sessionKey: string }>()
const state = defineModel<BrowserState>('state', { required: true })
const emit = defineEmits<{ close: [] }>()

const settings = useSettingsStore()
const { t } = useI18n()

const path = computed({
  get: () => state.value.path,
  set: value => { state.value.path = value },
})

const search = ref('')
const previewEntry = ref<FileInfo | null>(null)
const infoEntry = ref<PathInfo | null>(null)
const gitChangesDir = ref<string | null>(null)
const gitRefreshKey = ref(0)
const dialog = ref<'delete' | null>(null)
const dialogEntry = ref<FileEntry | null>(null)
const dialogError = ref('')
const dialogBusy = ref(false)
const previewDirty = ref(false)
const pendingPreviewDrop = ref<(() => void) | null>(null)
const inlineAction = ref<'create' | 'createFile' | 'move' | null>(null)
const inlineEntry = ref<FileEntry | null>(null)
const inlineParent = ref('')
const inlineValue = ref('')
const inlineBusy = ref(false)
const inlineError = ref('')
const inlineInput = ref<HTMLInputElement>()
const activeMenu = ref<'toolbar' | 'entry' | null>(null)
const activeEntry = ref<FileEntry | null>(null)
const menuAnchor = ref<HTMLElement | null>(null)
const error = ref('')
const serveStrip = ref<InstanceType<typeof ServeStrip> | null>(null)
let metadataRequest = 0

const currentAgent = computed(() => props.agents.find(agent => agent.identifier === props.agentId))

const {
  expanded, loadingDirs, loading, gitBranch, gitRepos, gitStatus, gitBadges, gitChangeCount,
  isIgnored, rootLoaded, rootEmpty, treeRows,
  reset: resetTree, revealPath, pruneDirCache, toggleDir, collapseAll: collapseTree, refresh, loadGitStatus,
} = useFileTree({
  agentId: () => props.agentId,
  available: () => props.available,
  search: () => search.value,
  inline: () => ({
    action: inlineAction.value,
    parent: inlineParent.value,
    editingPath: inlineAction.value === 'move' ? inlineEntry.value?.path : undefined,
  }),
  onError: message => { error.value = message },
  loadErrorFallback: () => t('files.loadError'),
})

const {
  setFileInput, browse, uploading, dragActive,
  notice: uploadNotice, onPick, onDrop, onDragEnter, onDragLeave,
} = useFileUpload({
  agentId: () => props.agentId,
  currentDir: () => path.value,
  enabled: () => !!props.available && !!props.agentId,
  onError: message => { error.value = message },
  onUploaded: () => refresh(),
})

const fileIcon = (entry: FileEntry) => entry.name.toLowerCase() === 'agents.md' ? Bot : File

const archiveName = (target: string) => `${target.split('/').pop() || 'workspace'}.zip`
const isServing = (target: string) => Boolean(serveStrip.value?.isServing(target))

function toggleMenu(kind: 'toolbar' | 'entry', event: MouseEvent, entry?: FileEntry) {
  if (activeMenu.value === kind && (kind === 'toolbar' || activeEntry.value?.path === entry?.path)) {
    closeMenu()
    return
  }
  activeMenu.value = kind
  activeEntry.value = entry ?? null
  menuAnchor.value = event.currentTarget as HTMLElement
}

function closeMenu() {
  activeMenu.value = null
  activeEntry.value = null
  menuAnchor.value = null
}

const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value))

function resizeWidth(delta: number) {
  // keep the chat pane usable; CSS caps .file-browser at 50vw too
  const max = Math.max(220, window.innerWidth * 0.5)
  settings.filesWidth = clamp(settings.filesWidth - delta, 220, max)
}

function resizePreview(delta: number) {
  settings.previewHeight = clamp(settings.previewHeight - delta, 120, window.innerHeight - 220)
}

function setPreview(entry: FileInfo | null, fullscreen = false) {
  const current = previewEntry.value
  if (entry && current?.path === entry.path && current.modified_at === entry.modified_at) {
    if (fullscreen) settings.previewFullscreen = true
    return
  }
  const apply = () => {
    previewEntry.value = entry
    previewDirty.value = false
    state.value.previewPath = entry?.path ?? null
    if (entry && fullscreen) settings.previewFullscreen = true
  }
  if (current && previewDirty.value) {
    pendingPreviewDrop.value = apply
    return
  }
  apply()
}

function resolveUnsaved() {
  const pending = pendingPreviewDrop.value
  pendingPreviewDrop.value = null
  pending?.()
}

function onPreviewDirty(value: boolean) {
  if (previewEntry.value) previewDirty.value = value
}

async function restoreBrowserState() {
  const sessionKey = props.sessionKey
  const agentId = props.agentId
  const previewPath = state.value.previewPath
  const initialDir = state.value.path
  metadataRequest += 1
  search.value = ''
  closeMenu()
  cancelInlineEdit(true)
  resetTree()
  previewEntry.value = null
  previewDirty.value = false
  pendingPreviewDrop.value = null
  infoEntry.value = null
  gitChangesDir.value = null
  await refresh()
  if (sessionKey !== props.sessionKey || agentId !== props.agentId) return
  if (initialDir) void revealPath(initialDir, true)
  if (!previewPath || !props.available || !agentId) return
  void revealPath(previewPath, false)
  const request = ++metadataRequest
  try {
    const file = asFileInfo(await api.fileInfo(agentId, previewPath))
    if (request === metadataRequest && sessionKey === props.sessionKey && agentId === props.agentId && file) setPreview(file)
  } catch {
    if (request === metadataRequest && sessionKey === props.sessionKey && agentId === props.agentId) state.value.previewPath = null
  }
}

watch([() => props.sessionKey, () => props.agentId, () => props.available],
  ([sessionKey, agentId], [previousSessionKey, previousAgentId]) => {
    if (sessionKey === previousSessionKey && agentId !== previousAgentId) {
      state.value.path = ''
      state.value.previewPath = null
    }
    void restoreBrowserState()
  },
  { immediate: true },
)

defineExpose({ refresh, openPath, openDir })

// Open a workspace file in the preview pane from outside the listing (e.g. a
// file reference in a message), maximized since there is no listing context.
async function openPath(target: string) {
  void revealPath(target, false)
  await open({ name: target.split('/').pop() || target, path: target, kind: 'file' }, true)
}

// Reveal and expand a folder referenced from outside the listing (e.g. a message card).
async function openDir(target: string) {
  path.value = target
  await revealPath(target, true)
}

function collapseAll() {
  cancelInlineEdit(true)
  collapseTree()
  path.value = ''
}

function pruneDirectory(prefix: string) {
  pruneDirCache(prefix)
  if (path.value === prefix || path.value.startsWith(`${prefix}/`)) path.value = parentOf(prefix)
}

async function open(entry: FileEntry, fullscreen = false) {
  if (entry.kind === 'directory') {
    cancelInlineEdit(true)
    path.value = entry.path
    toggleDir(entry.path)
  } else {
    path.value = parentOf(entry.path)
    const request = ++metadataRequest
    try {
      const file = asFileInfo(await api.fileInfo(props.agentId, entry.path))
      if (request === metadataRequest) setPreview(file, fullscreen)
    } catch (reason) {
      if (request === metadataRequest) error.value = errorMessage(reason, t('files.inspectFileError'))
    }
  }
}

async function showInfo(entry: FileEntry) {
  closeMenu()
  const request = ++metadataRequest
  error.value = ''
  try {
    const info = await api.fileInfo(props.agentId, entry.path)
    if (request === metadataRequest) infoEntry.value = info
  } catch (reason) {
    if (request === metadataRequest) error.value = errorMessage(reason, t('files.inspectPathError'))
  }
}

function closeDialog() {
  if (dialogBusy.value) return
  dialog.value = null
  dialogEntry.value = null
  dialogError.value = ''
}

function openDeleteDialog(entry: FileEntry) {
  closeMenu()
  dialogEntry.value = entry
  dialogError.value = ''
  dialog.value = 'delete'
}

async function submitDelete() {
  const entry = dialogEntry.value
  if (!entry) return
  dialogBusy.value = true
  dialogError.value = ''
  try {
    await api.remove(props.agentId, entry.path)
    if (previewEntry.value?.path === entry.path) setPreview(null)
    // a server whose directory was just deleted can only 404; retire it
    if (entry.kind === 'directory') {
      pruneDirectory(entry.path)
      await serveStrip.value?.stopForPath(entry.path)
    }
    dialogBusy.value = false
    closeDialog()
    await refresh()
  } catch (reason) {
    dialogError.value = errorMessage(reason, t('files.deleteFailed'))
  } finally {
    dialogBusy.value = false
  }
}

function onPreviewChanged(saved: SavedFile) {
  if (previewEntry.value?.path === saved.path) {
    previewEntry.value = { ...previewEntry.value, size: saved.size, modified_at: saved.modified_at }
  }
  gitRefreshKey.value += 1
  void refresh()
}

function cancelInlineEdit(force = false) {
  if (inlineBusy.value && !force) return
  inlineAction.value = null
  inlineEntry.value = null
  inlineValue.value = ''
  inlineError.value = ''
}

function setInlineInput(element: Element | ComponentPublicInstance | null) {
  inlineInput.value = element instanceof HTMLInputElement ? element : undefined
}

async function startInlineEdit(action: 'create' | 'createFile' | 'move', entry: FileEntry | null = null, parentOverride?: string) {
  closeMenu()
  const parent = action === 'move' && entry ? parentOf(entry.path) : (parentOverride ?? path.value)
  inlineParent.value = parent
  if (action !== 'move' && parent) await revealPath(parent, true)
  inlineAction.value = action
  inlineEntry.value = entry
  inlineValue.value = action === 'create' ? t('files.newFolder')
    : action === 'createFile' ? t('files.newFileName') : entry?.name ?? ''
  inlineError.value = ''
  error.value = ''
  void nextTick(() => {
    const input = inlineInput.value
    if (!input) return
    input.focus()
    const extension = action === 'move' && entry?.kind === 'file' ? input.value.lastIndexOf('.') : -1
    input.setSelectionRange(0, extension > 0 ? extension : input.value.length)
  })
}

async function submitInlineEdit() {
  const action = inlineAction.value
  const entry = inlineEntry.value
  const parent = inlineParent.value
  const value = inlineValue.value.trim()
  if (!action || inlineBusy.value) return
  if (!value) {
    cancelInlineEdit()
    return
  }

  const target = resolveRelative(value, parent)
  if (action === 'move' && (target === null || target === entry?.path)) {
    cancelInlineEdit()
    return
  }
  if (target === null || !target) {
    inlineError.value = target === null ? t('files.pathEscapes') : t('files.pathRoot')
    error.value = inlineError.value
    void nextTick(() => inlineInput.value?.focus())
    return
  }

  inlineBusy.value = true
  inlineError.value = ''
  error.value = ''
  try {
    if (action === 'create') await api.createDirectory(props.agentId, target)
    if (action === 'createFile') {
      // staged in the editor; mtime 0 marks create-only
      setPreview({
        name: target.split('/').pop() ?? target, path: target, kind: 'file',
        size: 0, media_type: 'text/plain', is_text: true, modified_at: 0,
      }, true)
    }
    if (action === 'move' && entry) {
      await api.move(props.agentId, entry.path, target)
      if (previewEntry.value?.path === entry.path) setPreview(null)
      if (entry.kind === 'directory') {
        pruneDirectory(entry.path)
        await serveStrip.value?.stopForPath(entry.path)
      }
    }
    await revealPath(target, false)
    inlineBusy.value = false
    cancelInlineEdit()
    await refresh()
  } catch (reason) {
    const fallback = action === 'create' ? t('files.createFolderFailed') : t('files.moveFailed')
    inlineError.value = errorMessage(reason, fallback)
    error.value = inlineError.value
    void nextTick(() => inlineInput.value?.focus())
  } finally {
    inlineBusy.value = false
  }
}

function toggleRootGitChanges() {
  gitChangesDir.value = gitChangesDir.value === '' ? null : ''
}

function openFromGitChanges(target: string) {
  void open({ name: target.split('/').pop() || target, path: target, kind: 'file' })
}

function servePath(target: string) {
  closeMenu()
  void serveStrip.value?.serve(target)
}
</script>

<template>
  <aside class="file-browser" :class="{ 'drag-active': dragActive, 'has-fullscreen-preview': previewEntry && settings.previewFullscreen }" :style="{ '--sidebar-w': `${settings.filesWidth}px` }" @dragenter.prevent="onDragEnter" @dragover.prevent @dragleave.prevent="onDragLeave" @drop.prevent="onDrop">
    <ResizeHandle orientation="horizontal" @drag="resizeWidth" @reset="settings.filesWidth = 310" />
    <header class="file-header">
      <div class="file-header-title">
        <span class="eyebrow">{{ t('files.workspace') }}</span>
        <div class="file-header-row">
          <strong>{{ currentAgent?.name || t('files.files') }}</strong>
          <button
            v-if="gitBranch"
            type="button"
            class="git-branch-badge"
            :class="{ active: gitChangesDir === '' }"
            :title="t('files.gitChanges')"
            @click="toggleRootGitChanges"
          >
            <GitBranch :size="11" />
            <span>{{ gitBranch }}</span>
            <span v-if="gitChangeCount" class="git-branch-count">{{ gitChangeCount }}</span>
          </button>
        </div>
      </div>
      <button class="icon-button mobile-close" :title="t('files.closeFiles')" @click="emit('close')"><X :size="18" /></button>
    </header>

    <div class="file-toolbar">
      <div class="crumb" :title="path || currentAgent?.workdir">{{ path || '/' }}</div>
      <button class="icon-button" :title="t('files.newFile')" :disabled="!available || !agentId" @click="startInlineEdit('createFile')"><FilePlus :size="15" /></button>
      <button class="icon-button" :title="t('files.newFolder')" :disabled="!available || !agentId" @click="startInlineEdit('create')"><FolderPlus :size="15" /></button>
      <button class="icon-button" :title="t('files.collapseAll')" :disabled="!expanded.size" @click="collapseAll"><ChevronsDownUp :size="15" /></button>
      <button class="icon-button" :title="t('files.refresh')" :disabled="!available || !agentId" @click="refresh"><RefreshCw :size="15" :class="{ spinning: loading }" /></button>
      <div class="file-menu-wrap" @click.stop>
        <button class="icon-button" :title="t('files.fileActions')" :disabled="!available || !agentId" :aria-expanded="activeMenu === 'toolbar'" @click="toggleMenu('toolbar', $event)"><MoreHorizontal :size="16" /></button>
      </div>
      <input :ref="setFileInput" hidden type="file" multiple @change="onPick">
    </div>

    <div class="file-search sidebar-search">
      <Search :size="14" />
      <input v-model="search" type="search" :placeholder="t('files.searchNames')" :aria-label="t('files.searchNames')" :disabled="!available || !agentId" @keydown.esc.stop="search = ''">
      <button v-if="search" class="icon-button" @click="search = ''"><X :size="13" /></button>
    </div>
    <div v-if="error" class="file-error">{{ error }}</div>
    <ServeStrip ref="serveStrip" :agent-id="agentId" :available="available" @error="message => error = message" />
    <GitChangesPanel
      v-if="gitChangesDir !== null"
      :agent-id="agentId"
      :dir="gitChangesDir"
      :root-branch="gitBranch"
      :root-entries="gitStatus"
      :active-path="state.previewPath"
      :search="search"
      :refresh-key="gitRefreshKey"
      @close="gitChangesDir = null"
      @open-file="openFromGitChanges"
      @refresh-root="loadGitStatus()"
    />
    <OverlayScroll v-else class="file-list" :aria-busy="loading || uploading" @click.self="path = ''">
      <div v-if="available === false" class="file-empty">{{ t('files.accessDisabled') }}</div>
      <div v-else-if="available && agentId && !loading && rootEmpty && inlineAction === null" class="file-empty">{{ t('files.emptyFolder') }}</div>
      <div v-else-if="available && agentId && !loading && rootLoaded && !treeRows.length && inlineAction === null" class="file-empty">{{ t('files.noMatches') }}</div>
      <div
        v-for="row in treeRows"
        :key="row.key"
        class="file-row"
        :class="row.kind === 'create'
          ? { editing: true }
          : { active: state.previewPath === row.entry.path, selected: row.entry.kind === 'directory' && path === row.entry.path, ignored: isIgnored(row.entry.path) }"
        :style="{ '--depth': row.depth }"
      >
        <div v-if="row.kind === 'create' || (inlineAction === 'move' && inlineEntry?.path === row.entry.path)" class="file-name inline-name">
          <span class="tree-icon">
            <ChevronRight v-if="row.kind === 'entry' && row.entry.kind === 'directory'" :size="14" :class="{ open: expanded.has(row.entry.path) }" class="tree-chevron" />
            <Folder v-else-if="row.kind === 'create' && row.action === 'create'" :size="14" />
            <component :is="row.kind === 'entry' ? fileIcon(row.entry) : File" v-else :size="14" />
          </span>
          <input :ref="setInlineInput" v-model="inlineValue" :disabled="inlineBusy" :aria-invalid="!!inlineError" :title="inlineError || t('files.pathHint')" @input="inlineError = ''; error = ''" @keydown.enter.prevent="submitInlineEdit" @keydown.esc.prevent.stop="cancelInlineEdit()" @blur="submitInlineEdit">
        </div>
        <template v-else>
          <button class="file-name" :title="row.entry.path" @click="open(row.entry)">
            <span class="tree-icon">
              <template v-if="row.entry.kind === 'directory'">
                <LoaderCircle v-if="loadingDirs.has(row.entry.path)" :size="12" class="spinning" />
                <ChevronRight v-else :size="14" class="tree-chevron" :class="{ open: expanded.has(row.entry.path) }" />
              </template>
              <component :is="fileIcon(row.entry)" v-else :size="14" />
            </span>
            <span>{{ row.entry.name }}</span>
            <span v-if="isServing(row.entry.path)" class="row-serve-badge" :title="t('files.serveRunning')"><Globe :size="11" /></span>
            <i v-if="gitBadges[row.entry.path]" class="row-git-badge" :class="gitBadges[row.entry.path].kind" :title="gitBadges[row.entry.path].title">{{ gitBadges[row.entry.path].label }}</i>
          </button>
          <button
            v-if="row.entry.kind === 'directory' && gitRepos.has(row.entry.path)"
            type="button"
            class="row-git-repo-badge"
            :title="t('files.gitChanges')"
            @click="gitChangesDir = row.entry.path"
          ><GitBranch :size="11" /></button>
          <div class="file-menu-wrap file-actions" :class="{ open: activeMenu === 'entry' && activeEntry?.path === row.entry.path }" @click.stop>
            <button class="icon-button" :title="t('files.fileActions')" :aria-expanded="activeMenu === 'entry' && activeEntry?.path === row.entry.path" @click="toggleMenu('entry', $event, row.entry)"><MoreHorizontal :size="14" /></button>
          </div>
        </template>
      </div>
    </OverlayScroll>

    <ActionMenu :anchor="menuAnchor" @close="closeMenu">
      <template v-if="activeMenu === 'toolbar'">
        <button :disabled="uploading" @click="browse(false); closeMenu()"><Upload :size="14" /><span>{{ t('files.uploadFiles') }}</span></button>
        <button :disabled="uploading" @click="browse(true); closeMenu()"><FolderUp :size="14" /><span>{{ t('files.uploadFolder') }}</span></button>
        <a :href="api.archiveUrl(agentId, path)" :download="archiveName(path)" @click="closeMenu"><FolderArchive :size="14" /><span>{{ t('files.downloadFolder') }}</span></a>
        <button :disabled="serveStrip?.busy || !available || isServing(path)" @click="servePath(path)"><Globe :size="14" /><span>{{ isServing(path) ? t('files.serveRunning') : t('files.serveHere') }}</span></button>
      </template>
      <template v-else-if="activeEntry">
        <template v-if="activeEntry.kind === 'directory'">
          <button @click="startInlineEdit('createFile', null, activeEntry.path)"><FilePlus :size="14" /><span>{{ t('files.newFile') }}</span></button>
          <button @click="startInlineEdit('create', null, activeEntry.path)"><FolderPlus :size="14" /><span>{{ t('files.newFolder') }}</span></button>
        </template>
        <button @click="showInfo(activeEntry)"><Info :size="14" /><span>{{ t('files.info') }}</span></button>
        <button @click="startInlineEdit('move', activeEntry)"><Pencil :size="14" /><span>{{ t('files.renameOrMove') }}</span></button>
        <a v-if="activeEntry.kind === 'file'" :href="api.downloadUrl(agentId, activeEntry.path)" :download="activeEntry.name" @click="closeMenu"><Download :size="14" /><span>{{ t('files.download') }}</span></a>
        <a v-else :href="api.archiveUrl(agentId, activeEntry.path)" :download="archiveName(activeEntry.path)" @click="closeMenu"><FolderArchive :size="14" /><span>{{ t('files.downloadFolder') }}</span></a>
        <button v-if="activeEntry.kind === 'directory'" :disabled="serveStrip?.busy || !available || isServing(activeEntry.path)" @click="servePath(activeEntry.path)"><Globe :size="14" /><span>{{ isServing(activeEntry.path) ? t('files.serveRunning') : t('files.serve') }}</span></button>
        <button class="danger" @click="openDeleteDialog(activeEntry)"><Trash2 :size="14" /><span>{{ t('common.delete') }}</span></button>
      </template>
    </ActionMenu>

    <AppDialog :open="dialog !== null" :title="t('files.deleteTitle')" :confirm-label="t('common.delete')" danger :busy="dialogBusy" :error="dialogError" @close="closeDialog" @confirm="submitDelete">
      <i18n-t keypath="files.deleteConfirm" scope="global" tag="p">
        <template #name><strong>{{ dialogEntry?.name }}</strong></template>
      </i18n-t>
    </AppDialog>
    <FileInfoDialog :entry="infoEntry" @close="infoEntry = null" />

    <UploadNotice v-if="uploadNotice" v-bind="uploadNotice" @dismiss="uploadNotice = null" />

    <AppDialog :open="pendingPreviewDrop !== null" :title="t('preview.unsavedTitle')" :confirm-label="t('preview.discard')" danger @close="pendingPreviewDrop = null" @confirm="resolveUnsaved">
      <p>{{ t('preview.unsavedBody', { name: previewEntry?.name ?? '' }) }}</p>
    </AppDialog>

    <FilePreview
      v-if="previewEntry"
      v-model:fullscreen="settings.previewFullscreen"
      :agent-id="agentId"
      :entry="previewEntry"
      :style="{ height: `${settings.previewHeight}px`, '--sidebar-w': `${settings.filesWidth}px` }"
      @resize="resizePreview"
      @close="setPreview(null)"
      @changed="onPreviewChanged"
      @dirty-change="onPreviewDirty"
    />

    <div v-if="dragActive" class="file-drop-target">
      <Upload :size="28" />
      <strong>{{ t('files.dropToUpload') }}</strong>
      <span>{{ path || '/' }}</span>
    </div>
  </aside>
</template>

<script setup lang="ts">
import { computed, defineAsyncComponent, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BookOpenText, CodeXml, FileQuestion, GitCompareArrows, Maximize2, Minimize2, Pencil, RefreshCw, RotateCcw, Save, X, ZoomIn, ZoomOut } from 'lucide-vue-next'
import ResizeHandle from '../ResizeHandle.vue'
import MarkdownText from '../MarkdownText.vue'
import OfficePreview from './office/OfficePreview.vue'
import PreviewViewport from './PreviewViewport.vue'
import { api, errorMessage, writeConflict } from '../../api'
import { previewKind, renderKind, usesNativeViewer } from './preview'
import { useSettingsStore } from '../../stores/settings'
import type { FileInfo, GitBase, SavedFile } from '../../types'

const CodeEditor = defineAsyncComponent(() => import('./editor/CodeEditor.vue'))

type PreviewView = 'render' | 'source' | 'edit'

defineOptions({ inheritAttrs: false })

const props = defineProps<{ agentId: string; entry: FileInfo; openInEdit?: boolean }>()
const fullscreen = defineModel<boolean>('fullscreen', { default: false })
const emit = defineEmits<{
  resize: [delta: number]
  close: []
  changed: [saved: SavedFile]
  dirtyChange: [dirty: boolean]
}>()
const { t } = useI18n()
const settings = useSettingsStore()

const kind = computed(() => previewKind(props.entry))
const render = computed(() => renderKind(props.entry.media_type, props.entry.path))
const contentUrl = computed(() => api.contentUrl(props.agentId, props.entry.path))
const dirUrl = computed(() => new URL('./', new URL(contentUrl.value, location.origin)).href)

const text = ref('')
const buffer = ref('')
const loading = ref(false)
const error = ref('')
const refreshing = ref(false)
const zoom = ref(100)
const view = ref<PreviewView>('render')
const savedAt = ref(0)
const reloadCount = ref(0)
const saving = ref(false)
const saveError = ref('')
const conflict = ref<'stale' | 'exists' | null>(null)
const gitBase = ref<GitBase | null>(null)
const showDiff = ref(false)
let gitBaseRequest = 0
let textRequest = 0

function fetchGitBase() {
  const request = ++gitBaseRequest
  api.gitBase(props.agentId, props.entry.path)
    .then(value => { if (request === gitBaseRequest) gitBase.value = value })
    .catch(() => { if (request === gitBaseRequest) gitBase.value = null })
}

const dirty = computed(() => buffer.value !== text.value)
const canEdit = computed(() => kind.value === 'text' && !error.value && !loading.value && fullscreen.value)
const documentUrl = computed(() => `${contentUrl.value}${contentUrl.value.includes('?') ? '&' : '?'}v=${savedAt.value}-${reloadCount.value}`)
const saveTitle = computed(() => saving.value ? t('preview.saving') : t('preview.save'))
const DRAFT_GUARD = `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; font-src 'self' data:; script-src 'none'">`
const liveDraft = computed(() => `${DRAFT_GUARD}<base href="${dirUrl.value}">${buffer.value}`)

// except the modified_at our own save echoes back through the parent
watch([() => props.entry.path, () => props.entry.modified_at], ([path, modifiedAt], previous) => {
  if (previous && previous[0] === path && modifiedAt === savedAt.value) return
  const request = ++textRequest
  gitBaseRequest += 1
  error.value = ''
  saveError.value = ''
  conflict.value = null
  saving.value = false
  loading.value = false
  savedAt.value = modifiedAt
  reloadCount.value = 0
  text.value = ''
  buffer.value = ''
  gitBase.value = null
  showDiff.value = false
  view.value = kind.value === 'text' ? (props.openInEdit ? 'edit' : render.value ? 'render' : 'source') : 'render'
  if (view.value === 'edit') fullscreen.value = true
  if (!previous || previous[0] !== path) zoom.value = 100
  if (props.openInEdit || kind.value !== 'text') return  // staged new files and non-text kinds have no disk text to read
  fetchGitBase()
  loading.value = true
  api.textContent(props.agentId, path)
    .then(value => { if (request === textRequest) { text.value = value; buffer.value = value } })
    .catch(reason => { if (request === textRequest) error.value = errorMessage(reason, t('preview.textError')) })
    .finally(() => { if (request === textRequest) loading.value = false })
}, { immediate: true })

watch(fullscreen, active => {
  if (!active && view.value === 'edit') view.value = 'source'
})

watch(dirty, value => emit('dirtyChange', value))

function enterEdit() {
  if (kind.value !== 'text' || error.value || loading.value) return
  fullscreen.value = true
  view.value = 'edit'
}

function onContentDblClick(event: MouseEvent) {
  if ((event.target as Element | null)?.closest?.('a, button')) return
  enterEdit()
}

function onDocumentLoad(event: Event) {
  const frame = event.target as HTMLIFrameElement
  try {
    frame.contentDocument?.addEventListener('dblclick', onContentDblClick)
  } catch {
    // cross-origin
  }
}

async function write(force: boolean): Promise<'saved' | 'conflict' | 'error'> {
  try {
    const saved = await api.writeText(props.agentId, props.entry.path, buffer.value, force ? null : savedAt.value)
    text.value = buffer.value
    savedAt.value = saved.modified_at
    conflict.value = null
    emit('changed', saved)
    return 'saved'
  } catch (reason) {
    const refusal = writeConflict(reason)
    if (refusal) conflict.value = refusal
    else saveError.value = errorMessage(reason, t('preview.saveFailed'))
    return refusal ? 'conflict' : 'error'
  }
}

async function matchesDisk(): Promise<boolean> {
  return await api.textContent(props.agentId, props.entry.path).catch(() => null) === buffer.value
}

// a conflict over unchanged bytes is not worth flagging: force it silently
async function save(force = false) {
  if (saving.value || !dirty.value) return
  saving.value = true
  saveError.value = ''
  try {
    if (await write(force) === 'conflict' && !force && await matchesDisk()) await write(true)
  } finally {
    saving.value = false
  }
}

async function reload() {
  error.value = ''
  saveError.value = ''
  conflict.value = null
  try {
    const [info, fresh] = await Promise.all([
      api.fileInfo(props.agentId, props.entry.path),
      api.textContent(props.agentId, props.entry.path),
    ])
    text.value = fresh
    buffer.value = fresh
    savedAt.value = info.modified_at
    fetchGitBase()
    if (view.value === 'edit') view.value = render.value ? 'render' : 'source'
    emit('changed', { path: info.path, size: info.size ?? 0, modified_at: info.modified_at })
  } catch (reason) {
    saveError.value = errorMessage(reason, t('preview.reloadFailed'))
  }
}

// non-text kinds only refetch metadata so ?v= busts the iframe/media/image cache
async function refresh() {
  if (refreshing.value) return
  refreshing.value = true
  try {
    if (kind.value === 'text') await reload()
    else {
      error.value = ''
      const info = await api.fileInfo(props.agentId, props.entry.path)
      savedAt.value = info.modified_at
      reloadCount.value += 1
      emit('changed', { path: info.path, size: info.size ?? 0, modified_at: info.modified_at })
    }
  } finally {
    refreshing.value = false
  }
}

function discard() {
  buffer.value = text.value
  saveError.value = ''
}
</script>

<template>
  <Teleport to="body" :disabled="!fullscreen">
  <section v-bind="$attrs" class="file-preview" :class="{ 'is-fullscreen': fullscreen }" :style="{ '--preview-zoom': zoom / 100 }">
    <ResizeHandle v-if="!fullscreen" orientation="vertical" @drag="delta => emit('resize', delta)" />
    <header>
      <span>{{ entry.path }}<i v-if="dirty" class="dirty-mark" :title="t('preview.unsaved')"></i></span>
      <div v-if="kind !== 'unsupported' && !usesNativeViewer(kind)" class="render-toggle preview-zoom-toggle" role="group" :aria-label="t('preview.zoom')">
        <button class="icon-button" :title="t('preview.zoomOut')" :disabled="zoom <= 25" @click="zoom = Math.max(25, zoom - 25)"><ZoomOut :size="14" /></button>
        <button class="zoom-reset" :title="t('preview.resetZoom')" @click="zoom = 100">{{ zoom }}%</button>
        <button class="icon-button" :title="t('preview.zoomIn')" :disabled="zoom >= 400" @click="zoom = Math.min(400, zoom + 25)"><ZoomIn :size="14" /></button>
      </div>
      <div class="preview-actions">
        <div v-if="kind === 'text' && !error" class="render-toggle" role="group" :aria-label="t('preview.view')">
          <button v-if="render" :class="{ active: view === 'render' }" :title="t('preview.render')" :aria-pressed="view === 'render'" @click="view = 'render'">
            <BookOpenText :size="13" />
          </button>
          <button :class="{ active: view === 'source' }" :title="t('preview.showSource')" :aria-pressed="view === 'source'" @click="view = 'source'">
            <CodeXml :size="13" />
          </button>
          <button v-if="canEdit" :class="{ active: view === 'edit' }" :title="t('preview.edit')" :aria-pressed="view === 'edit'" @click="view = 'edit'">
            <Pencil :size="13" />
          </button>
        </div>
        <button v-if="(view === 'source' || view === 'edit') && gitBase?.tracked" class="icon-button" :class="{ active: showDiff }" :title="t('preview.diff')" :aria-pressed="showDiff" @mousedown.prevent @click="showDiff = !showDiff">
          <GitCompareArrows :size="14" />
        </button>
        <template v-if="view === 'edit'">
          <button class="icon-button vim-toggle" :class="{ active: settings.vimMode }" :title="t('preview.vim')" :aria-pressed="settings.vimMode" @mousedown.prevent @click="settings.vimMode = !settings.vimMode">VIM</button>
          <button class="icon-button" :title="saveTitle" :disabled="!dirty || saving" @click="save()">
            <Save :size="14" />
          </button>
          <button class="icon-button" :title="t('preview.discard')" :disabled="!dirty || saving" @click="discard">
            <RotateCcw :size="14" />
          </button>
        </template>
        <button v-if="view !== 'edit'" class="icon-button" :title="t('preview.reloadFile')" :disabled="loading || refreshing" @click="refresh">
          <RefreshCw :size="14" :class="{ spinning: refreshing }" />
        </button>
        <button class="icon-button" :title="fullscreen ? t('preview.exitFullscreen') : t('preview.fullscreen')" :aria-pressed="fullscreen" @click="fullscreen = !fullscreen">
          <Minimize2 v-if="fullscreen" :size="14" />
          <Maximize2 v-else :size="14" />
        </button>
        <button class="icon-button" :title="t('preview.closePreview')" @click="emit('close')"><X :size="15" /></button>
      </div>
    </header>

    <template v-if="kind === 'image'">
      <PreviewViewport v-show="!error" :zoom="zoom">
        <img :src="documentUrl" :alt="entry.name" @error="error = t('preview.imageError')">
      </PreviewViewport>
      <div v-if="error" class="preview-error">{{ error }}</div>
    </template>

    <template v-else-if="kind === 'text'">
      <div v-if="error" class="preview-error">{{ error }}</div>
      <template v-else>
        <div v-if="conflict" class="preview-banner">
          <span>{{ t(conflict === 'exists' ? 'preview.existsBody' : 'preview.conflictBody', { name: entry.name }) }}</span>
          <button class="banner-button" @click="reload">{{ t('preview.reloadFile') }}</button>
          <button class="banner-button danger" :disabled="saving" @click="save(true)">{{ t('preview.forceOverwrite') }}</button>
        </div>
        <div v-else-if="saveError" class="preview-banner error">{{ saveError }}</div>
        <template v-if="render && view === 'render'">
          <div v-if="render === 'markdown'" class="preview-viewport">
            <MarkdownText class="preview-rendered" :content="buffer" :enabled="!loading" :base-href="dirUrl" @dblclick="onContentDblClick" />
          </div>
          <PreviewViewport v-else :zoom="zoom">
            <iframe :key="dirty ? 'draft' : 'disk'" class="preview-document" :src="dirty ? undefined : documentUrl" :srcdoc="dirty ? liveDraft : undefined" sandbox="allow-same-origin" :title="t('preview.previewOf', { name: entry.name })" @load="onDocumentLoad" />
          </PreviewViewport>
        </template>
        <pre v-else-if="loading">{{ t('preview.loading') }}</pre>
        <CodeEditor
          v-else
          :key="entry.path"
          v-model="buffer"
          :path="entry.path"
          :git-base="gitBase"
          :show-diff="showDiff"
          :readonly="view !== 'edit'"
          :vim="settings.vimMode"
          :aria-label="t(view === 'edit' ? 'preview.editOf' : 'preview.previewOf', { name: entry.name })"
          @dblclick="view !== 'edit' && enterEdit()"
          @save="save()"
        />
      </template>
    </template>

    <!-- native viewer owns scroll, zoom and search -->
    <iframe v-else-if="kind === 'pdf'" class="preview-document preview-pdf" :src="documentUrl" :title="t('preview.previewOf', { name: entry.name })" />

    <div v-else-if="kind === 'video' || kind === 'audio'" class="preview-viewport media-stage" :class="{ 'audio-stage': kind === 'audio' }">
      <div v-if="error" class="preview-error">{{ error }}</div>
      <component v-else :is="kind" controls preload="metadata" :src="documentUrl" :title="t('preview.previewOf', { name: entry.name })" @error="error = t('preview.mediaError')"></component>
    </div>

    <OfficePreview
      v-else-if="kind !== 'unsupported'"
      :key="entry.path"
      v-model:zoom="zoom"
      :src="documentUrl"
      :format="kind"
      :download-url="api.downloadUrl(agentId, entry.path)"
    />

    <div v-else class="preview-unsupported">
      <FileQuestion :size="20" />
      <span>{{ t('preview.noPreview', { type: entry.media_type || t('preview.noPreviewFallback') }) }}</span>
    </div>
  </section>
  </Teleport>
</template>

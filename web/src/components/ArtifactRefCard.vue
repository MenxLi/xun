<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Download, FileText, Folder, FolderArchive, Info, MoreHorizontal } from 'lucide-vue-next'
import ActionMenu from './ActionMenu.vue'
import FileInfoDialog from './files/FileInfoDialog.vue'
import { api, errorMessage } from '../api'
import { asFileInfo, canThumb, previewKind } from './preview/preview'
import type { ArtifactRef, PathInfo } from '../types'

const { t } = useI18n()

const props = defineProps<{ artifact: ArtifactRef; agentId: string; previewEnabled: boolean; big: boolean }>()
const emit = defineEmits<{ activate: [] }>()

const thumbFailed = ref(false)
const menuAnchor = ref<HTMLElement | null>(null)
const infoEntry = ref<PathInfo | null>(null)
const infoError = ref('')
let infoRequest = 0

const isDir = computed(() => props.artifact.dir === true)
const name = computed(() => props.artifact.path.split('/').pop() || props.artifact.path)
// folders leave the browser as zip archives
const href = computed(() => isDir.value
  ? api.archiveUrl(props.agentId, props.artifact.path)
  : api.downloadUrl(props.agentId, props.artifact.path))
const downloadName = computed(() => isDir.value ? `${name.value}.zip` : name.value)
const thumbUrl = computed(() => api.thumbUrl(props.agentId, props.artifact.path))
const showThumb = computed(() => props.previewEnabled && !isDir.value && canThumb(props.artifact.path) && !thumbFailed.value)
const sub = computed(() => {
  if (props.artifact.note) return props.artifact.note
  const parent = props.artifact.path.split('/').slice(0, -1).join('/')
  return parent ? `${parent}/` : ''
})

function toggleMenu(event: MouseEvent) {
  menuAnchor.value = menuAnchor.value ? null : event.currentTarget as HTMLElement
}

async function showInfo() {
  menuAnchor.value = null
  const request = ++infoRequest
  infoError.value = ''
  try {
    const info = await api.fileInfo(props.agentId, props.artifact.path)
    if (request === infoRequest) infoEntry.value = info
  } catch (reason) {
    if (request === infoRequest) {
      infoEntry.value = null
      infoError.value = errorMessage(reason, t('files.inspectPathError'))
    }
  }
}

function closeInfo() {
  infoRequest += 1
  infoEntry.value = null
  infoError.value = ''
}

// Plain left click: folders open in the file browser, previewable files open the
// preview, anything else downloads; modifier and middle clicks keep native href.
async function onClick(event: MouseEvent) {
  if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
  if (!props.previewEnabled) return
  event.preventDefault()
  if (isDir.value) {
    emit('activate')
    return
  }
  try {
    const file = asFileInfo(await api.fileInfo(props.agentId, props.artifact.path))
    if (file && previewKind(file) !== 'unsupported') {
      emit('activate')
      return
    }
  } catch {
    // inspection failed: fall through to the plain download
  }
  const link = document.createElement('a')
  link.href = href.value
  link.download = downloadName.value
  link.click()
}
</script>

<template>
  <component
    :is="previewEnabled ? 'a' : 'div'"
    class="artifact-card"
    :class="{ static: !previewEnabled, image: big && showThumb }"
    :href="previewEnabled ? href : undefined"
    :download="previewEnabled ? downloadName : undefined"
    :title="artifact.note || artifact.path"
    @click="onClick"
  >
    <span class="artifact-thumb">
      <img v-if="showThumb" :src="thumbUrl" loading="lazy" alt="" @error="thumbFailed = true" />
      <Folder v-else-if="isDir" :size="24" />
      <FileText v-else :size="24" />
    </span>
    <span class="artifact-body">
      <span class="artifact-meta">
        <code class="artifact-name">{{ name }}<template v-if="isDir">/</template></code>
        <span v-if="sub" class="artifact-sub">{{ sub }}</span>
      </span>
      <button
        v-if="previewEnabled"
        type="button"
        class="artifact-menu icon-button"
        :class="{ open: menuAnchor !== null }"
        :title="t('files.fileActions')"
        :aria-expanded="menuAnchor !== null"
        @click.stop.prevent="toggleMenu"
      >
        <MoreHorizontal :size="14" />
      </button>
    </span>
  </component>

  <ActionMenu :anchor="menuAnchor" @close="menuAnchor = null">
    <button type="button" @click="showInfo"><Info :size="14" /><span>{{ t('files.info') }}</span></button>
    <a :href="href" :download="downloadName" @click="menuAnchor = null">
      <FolderArchive v-if="isDir" :size="14" />
      <Download v-else :size="14" />
      <span>{{ t(isDir ? 'files.downloadFolder' : 'files.download') }}</span>
    </a>
  </ActionMenu>

  <FileInfoDialog :entry="infoEntry" :error="infoError" :title="name" @close="closeInfo" />
</template>

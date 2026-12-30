<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ArrowLeft, File, GitBranch, RefreshCw } from 'lucide-vue-next'
import OverlayScroll from '../OverlayScroll.vue'
import { api } from '../../api'
import type { GitStatus } from '../../types'

type StatusItem = {
  fullPath: string
  displayPath: string
  dir: string
  name: string
  badge: string
  kind: 'staged' | 'modified' | 'untracked' | 'deleted'
  deleted: boolean
}

type StatusGroup = {
  key: 'staged' | 'changed' | 'untracked'
  label: string
  items: StatusItem[]
}

const props = defineProps<{
  agentId: string
  dir: string
  rootBranch: string | null
  rootEntries: Record<string, string>
  activePath: string | null
  search: string
  refreshKey: number
}>()

const emit = defineEmits<{
  close: []
  openFile: [path: string]
  refreshRoot: []
}>()

const { t } = useI18n()
const nested = ref<GitStatus | null>(null)
const loading = ref(false)
let requestId = 0

function fetchNested() {
  if (!props.dir || !props.agentId) return
  const req = ++requestId
  loading.value = true
  api.gitStatus(props.agentId, props.dir)
    .then(data => { if (req === requestId) nested.value = data })
    .catch(() => { if (req === requestId) nested.value = { branch: null, entries: {} } })
    .finally(() => { if (req === requestId) loading.value = false })
}

watch([() => props.agentId, () => props.dir], () => {
  requestId += 1
  nested.value = null
  loading.value = false
  if (props.dir) fetchNested()
}, { immediate: true })

watch(() => props.refreshKey, () => {
  if (props.dir) fetchNested()
})

function refresh() {
  if (props.dir) fetchNested()
  else emit('refreshRoot')
}

const branch = computed(() => props.dir ? nested.value?.branch ?? null : props.rootBranch)
const entries = computed(() => props.dir ? nested.value?.entries ?? {} : props.rootEntries)

function splitPath(filePath: string) {
  const slash = filePath.lastIndexOf('/')
  return slash >= 0
    ? { dir: filePath.slice(0, slash + 1), name: filePath.slice(slash + 1) }
    : { dir: '', name: filePath }
}

const allGroups = computed<StatusGroup[]>(() => {
  const staged: StatusItem[] = []
  const changed: StatusItem[] = []
  const untracked: StatusItem[] = []
  const prefix = props.dir ? `${props.dir}/` : ''

  for (const [fullPath, code] of Object.entries(entries.value).sort(([a], [b]) => a.localeCompare(b))) {
    if (code === '!!' || code.length < 2) continue
    const displayPath = prefix && fullPath.startsWith(prefix) ? fullPath.slice(prefix.length) : fullPath
    const { dir, name } = splitPath(displayPath)
    if (code === '??') {
      untracked.push({ fullPath, displayPath, dir, name, badge: 'U', kind: 'untracked', deleted: false })
      continue
    }
    const [x, y] = code
    const missing = y === 'D' || (x === 'D' && y === ' ')
    if (x !== ' ') {
      staged.push({ fullPath, displayPath, dir, name, badge: x, kind: x === 'D' ? 'deleted' : 'staged', deleted: missing })
    }
    if (y !== ' ') {
      changed.push({ fullPath, displayPath, dir, name, badge: y, kind: y === 'D' ? 'deleted' : 'modified', deleted: missing })
    }
  }

  return [
    { key: 'staged' as const, label: t('files.gitStaged'), items: staged },
    { key: 'changed' as const, label: t('files.gitChanged'), items: changed },
    { key: 'untracked' as const, label: t('files.gitUntracked'), items: untracked },
  ].filter(group => group.items.length > 0)
})

const groups = computed<StatusGroup[]>(() => {
  const query = props.search.trim().toLowerCase()
  if (!query) return allGroups.value
  return allGroups.value
    .map(group => ({
      ...group,
      items: group.items.filter(item => item.displayPath.toLowerCase().includes(query)),
    }))
    .filter(group => group.items.length > 0)
})
</script>

<template>
  <div class="git-changes-bar">
    <button type="button" class="icon-button" :title="t('files.gitBackToFiles')" @click="emit('close')">
      <ArrowLeft :size="14" />
    </button>
    <div class="git-changes-scope" :title="dir ? `${dir}${branch ? ` (${branch})` : ''}` : (branch ?? '')">
      <GitBranch :size="12" />
      <span v-if="dir" class="git-changes-repo">{{ dir }}</span>
      <span v-if="branch" class="git-changes-branch">{{ branch }}</span>
    </div>
    <button type="button" class="icon-button" :title="t('files.refresh')" :disabled="loading" @click="refresh">
      <RefreshCw :size="13" :class="{ spinning: loading }" />
    </button>
  </div>
  <OverlayScroll class="file-list git-changes-list" :aria-busy="loading">
    <div v-if="!loading && !allGroups.length" class="file-empty">{{ t('files.gitClean') }}</div>
    <div v-else-if="!loading && !groups.length" class="file-empty">{{ t('files.noMatches') }}</div>
    <section v-for="group in groups" :key="group.key" class="git-changes-group">
      <header class="git-changes-heading">
        <span>{{ group.label }}</span>
        <span class="git-changes-count">{{ group.items.length }}</span>
      </header>
      <button
        v-for="item in group.items"
        :key="`${group.key}:${item.fullPath}`"
        type="button"
        class="file-row git-change-row"
        :class="{ active: activePath === item.fullPath, deleted: item.deleted }"
        :disabled="item.deleted"
        :title="item.fullPath"
        @click="emit('openFile', item.fullPath)"
      >
        <File :size="14" />
        <span class="git-change-path">
          <span v-if="item.dir" class="git-change-dir">{{ item.dir }}</span>{{ item.name }}
        </span>
        <i class="row-git-badge" :class="item.kind">{{ item.badge }}</i>
      </button>
    </section>
  </OverlayScroll>
</template>

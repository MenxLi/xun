<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import AppDialog from '../AppDialog.vue'
import type { PathInfo } from '../../types'

defineProps<{ entry: PathInfo | null; error?: string; title?: string }>()
const emit = defineEmits<{ close: [] }>()

const { t } = useI18n()

function formatSize(size: number | null): string {
  if (size === null) return '—'
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB']
  const unit = Math.min(Math.floor(Math.log(Math.max(size, 1)) / Math.log(1024)), units.length - 1)
  const value = size / 1024 ** unit
  return `${new Intl.NumberFormat(undefined, { maximumFractionDigits: unit === 0 ? 0 : 1 }).format(value)} ${units[unit]}`
}

function formatModified(timestamp: number): string {
  return new Date(timestamp * 1000).toLocaleString()
}
</script>

<template>
  <AppDialog :open="entry !== null || !!error" :title="entry?.name || title || t('files.info')" :error="error" @close="emit('close')">
    <dl v-if="entry" class="file-info">
      <dt>{{ t('files.path') }}</dt><dd>{{ entry.path }}</dd>
      <dt>{{ t('files.type') }}</dt><dd>{{ t(entry.kind === 'directory' ? 'common.kindDirectory' : 'common.kindFile') }}</dd>
      <template v-if="entry.kind === 'file'">
        <dt>{{ t('files.size') }}</dt><dd>{{ formatSize(entry.size) }}</dd>
        <dt>{{ t('files.mediaType') }}</dt><dd>{{ entry.media_type || t('files.unknown') }}</dd>
      </template>
      <dt>{{ t('files.modified') }}</dt><dd>{{ formatModified(entry.modified_at) }}</dd>
    </dl>
  </AppDialog>
</template>

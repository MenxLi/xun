<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { basicSetup } from 'codemirror'
import { unifiedMergeView } from '@codemirror/merge'
import { Compartment, EditorState, type Extension, Prec } from '@codemirror/state'
import { EditorView, keymap } from '@codemirror/view'
import { indentWithTab } from '@codemirror/commands'
import { oneDark } from '@codemirror/theme-one-dark'
import { gitGutterExtension, setGitBase } from './gitGutter'
import { type OverviewMark, selectionMatchesExtension } from './selectionMatches'
import type { GitBase } from '../../../types'

const props = defineProps<{
  modelValue: string
  path: string
  ariaLabel?: string
  gitBase?: GitBase | null
  showDiff?: boolean
  readonly?: boolean
  vim?: boolean
}>()
const emit = defineEmits<{ 'update:modelValue': [value: string]; save: [] }>()

const host = ref<HTMLElement>()
const matchMarks = ref<OverviewMark[]>([])
const langCompartment = new Compartment()
const diffCompartment = new Compartment()
const readonlyCompartment = new Compartment()
const vimCompartment = new Compartment()
let view: EditorView | null = null
let langRequest = 0
let vimRequest = 0

async function applyVim(enabled: boolean) {
  const req = ++vimRequest
  if (!enabled) {
    view?.dispatch({ effects: vimCompartment.reconfigure([]) })
    return
  }
  const { createVimExtension } = await import('./vimMode')
  if (req !== vimRequest || !view) return
  view.dispatch({ effects: vimCompartment.reconfigure(createVimExtension(view, () => emit('save'))) })
}

function readonlyExtension(): Extension {
  return props.readonly ? [EditorState.readOnly.of(true), EditorView.editable.of(false)] : []
}

function diffExtension(): Extension {
  if (!props.showDiff || !props.gitBase?.tracked) return []
  return unifiedMergeView({
    original: props.gitBase.head ?? props.gitBase.index ?? '',
    mergeControls: false,
    highlightChanges: true,
    gutter: false,
  })
}

async function loadLanguage(path: string): Promise<Extension> {
  const ext = path.split('.').pop()?.toLowerCase() ?? ''
  switch (ext) {
    case 'js': case 'mjs': case 'cjs': case 'jsx': case 'ts': case 'mts': case 'cts': case 'tsx':
      return (await import('@codemirror/lang-javascript')).javascript({ jsx: ext.endsWith('x'), typescript: ext.includes('t') })
    case 'py': case 'pyi': return (await import('@codemirror/lang-python')).python()
    case 'json': case 'jsonc': return (await import('@codemirror/lang-json')).json()
    case 'md': case 'markdown': return (await import('@codemirror/lang-markdown')).markdown()
    case 'html': case 'htm': case 'vue': case 'svg': return (await import('@codemirror/lang-html')).html()
    case 'css': case 'scss': case 'less': return (await import('@codemirror/lang-css')).css()
    case 'yml': case 'yaml': return (await import('@codemirror/lang-yaml')).yaml()
    case 'xml': return (await import('@codemirror/lang-xml')).xml()
    case 'sql': return (await import('@codemirror/lang-sql')).sql()
    case 'rs': return (await import('@codemirror/lang-rust')).rust()
    case 'c': case 'h': case 'cpp': case 'hpp': case 'cc': case 'cxx': return (await import('@codemirror/lang-cpp')).cpp()
    case 'go': return (await import('@codemirror/lang-go')).go()
    default: return []
  }
}

async function applyLanguage(path: string) {
  const req = ++langRequest
  const extension = await loadLanguage(path)
  if (req !== langRequest || !view) return
  view.dispatch({ effects: langCompartment.reconfigure(extension) })
}

onMounted(() => {
  if (!host.value) return
  view = new EditorView({
    parent: host.value,
    doc: props.modelValue,
    extensions: [
      Prec.highest(keymap.of([
        { key: 'Mod-s', run: () => { emit('save'); return true } },
        indentWithTab,
      ])),
      vimCompartment.of([]),
      basicSetup,
      oneDark,
      gitGutterExtension(),
      selectionMatchesExtension(marks => { matchMarks.value = marks }),
      readonlyCompartment.of(readonlyExtension()),
      diffCompartment.of(diffExtension()),
      langCompartment.of([]),
      ...(props.ariaLabel ? [EditorView.contentAttributes.of({ 'aria-label': props.ariaLabel })] : []),
      EditorView.updateListener.of(update => {
        if (!update.docChanged) return
        const value = update.state.doc.toString()
        if (value !== props.modelValue) emit('update:modelValue', value)
      }),
    ],
  })
  void applyLanguage(props.path)
  if (props.vim && !props.readonly) void applyVim(true)
  if (props.gitBase) view.dispatch({ effects: setGitBase.of(props.gitBase) })
  if (!props.readonly) view.focus()
})

watch(() => props.readonly, isReadonly => {
  view?.dispatch({ effects: readonlyCompartment.reconfigure(readonlyExtension()) })
  void applyVim(Boolean(props.vim && !isReadonly))
  if (!isReadonly) view?.focus()
})

watch(() => props.vim, enabled => {
  void applyVim(Boolean(enabled && !props.readonly))
})

watch([() => props.gitBase, () => props.showDiff], ([base]) => {
  view?.dispatch({
    effects: [setGitBase.of(base ?? null), diffCompartment.reconfigure(diffExtension())],
  })
})

watch(() => props.modelValue, value => {
  if (!view || value === view.state.doc.toString()) return
  view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: value } })
})

watch(() => props.path, path => { void applyLanguage(path) })

onBeforeUnmount(() => {
  langRequest++
  vimRequest++
  view?.destroy()
  view = null
})
</script>

<template>
  <div ref="host" class="preview-editor">
    <div v-if="matchMarks.length" class="editor-overview-ruler" aria-hidden="true">
      <span
        v-for="mark in matchMarks"
        :key="mark.line"
        class="editor-overview-mark"
        :class="{ current: mark.current }"
        :style="{ top: `calc(${mark.ratio * 100}% - 1px)` }"
      />
    </div>
  </div>
</template>

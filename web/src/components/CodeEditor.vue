<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { basicSetup } from 'codemirror'
import { Compartment, type Extension, Prec } from '@codemirror/state'
import { EditorView, keymap } from '@codemirror/view'
import { indentWithTab } from '@codemirror/commands'
import { oneDark } from '@codemirror/theme-one-dark'

const props = defineProps<{ modelValue: string; path: string; ariaLabel?: string }>()
const emit = defineEmits<{ 'update:modelValue': [value: string]; save: [] }>()

const host = ref<HTMLElement>()
const langCompartment = new Compartment()
let view: EditorView | null = null
let langRequest = 0

async function loadLanguage(path: string): Promise<Extension> {
  const ext = path.split('.').pop()?.toLowerCase() ?? ''
  switch (ext) {
    case 'js': case 'mjs': case 'cjs': return (await import('@codemirror/lang-javascript')).javascript()
    case 'jsx': return (await import('@codemirror/lang-javascript')).javascript({ jsx: true })
    case 'ts': case 'mts': case 'cts': return (await import('@codemirror/lang-javascript')).javascript({ typescript: true })
    case 'tsx': return (await import('@codemirror/lang-javascript')).javascript({ jsx: true, typescript: true })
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
      basicSetup,
      oneDark,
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
  view.focus()
})

watch(() => props.modelValue, value => {
  if (!view || value === view.state.doc.toString()) return
  view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: value } })
})

watch(() => props.path, path => { void applyLanguage(path) })

onBeforeUnmount(() => {
  langRequest++
  view?.destroy()
  view = null
})

defineExpose({ focus: () => view?.focus() })
</script>

<template>
  <div ref="host" class="preview-editor" />
</template>

import { type Extension, Prec } from '@codemirror/state'
import { EditorView, keymap } from '@codemirror/view'
import { getCM, Vim, vim } from '@replit/codemirror-vim'

const PAIRS: Record<string, [string, string]> = {
  '"': ['"', '"'],
  "'": ["'", "'"],
  '`': ['`', '`'],
  '(': ['(', ')'],
  ')': ['(', ')'],
  b: ['(', ')'],
  '[': ['[', ']'],
  ']': ['[', ']'],
  r: ['[', ']'],
  '{': ['{', '}'],
  '}': ['{', '}'],
  B: ['{', '}'],
  '<': ['<', '>'],
  '>': ['<', '>'],
  a: ['<', '>'],
}

// Vim Ctrl chords that CodeMirror's basicSetup keymaps would otherwise intercept in normal/visual mode.
const VIM_CTRL_KEYS = ['f', 'b', 'd', 'u', 'e', 'y', 'r', 'o', 'i', 'v', 'a', 'x'] as const

type PendingSurround =
  | { kind: 'add'; from: number; to: number }
  | { kind: 'delete' }
  | { kind: 'change-from' }
  | { kind: 'change-to'; from: string }

const saveHandlers = new WeakMap<EditorView, () => void>()
const pendingSurround = new WeakMap<EditorView, PendingSurround>()
let initialized = false

function pairFor(ch: string): [string, string] {
  return PAIRS[ch] ?? [ch, ch]
}

function wrapPair(ch: string): [string, string] {
  const [open, close] = pairFor(ch)
  // Match vim-surround: opening brackets add inner padding, closing brackets wrap tightly.
  return open !== close && ch === open ? [`${open} `, ` ${close}`] : [open, close]
}

function findSurrounding(view: EditorView, ch: string): [number, number] | null {
  const [open, close] = pairFor(ch)
  const doc = view.state.doc
  const pos = view.state.selection.main.head

  if (open === close) {
    const line = doc.lineAt(pos)
    const rel = pos - line.from
    const positions: number[] = []
    for (let i = 0; i < line.text.length; i++) {
      if (line.text[i] === '\\') { i++; continue }
      if (line.text[i] === open) positions.push(i)
    }
    for (let i = 0; i + 1 < positions.length; i += 2) {
      if (positions[i] <= rel && rel <= positions[i + 1]) {
        return [line.from + positions[i], line.from + positions[i + 1]]
      }
    }
    return null
  }

  const text = doc.toString()
  let depth = 0
  let start = -1
  const onOpen = text[pos] === open
  const onClose = text[pos] === close
  for (let i = onOpen ? pos : pos - 1; i >= 0; i--) {
    if (text[i] === close && i !== pos) depth++
    else if (text[i] === open) {
      if (depth === 0) { start = i; break }
      depth--
    }
  }
  if (start === -1) return null

  depth = 0
  for (let i = onClose ? pos : start + 1; i < text.length; i++) {
    if (text[i] === open) depth++
    else if (text[i] === close) {
      if (depth === 0) return [start, i]
      depth--
    }
  }
  return null
}

function wrapRange(view: EditorView, from: number, to: number, ch: string) {
  const [open, close] = wrapPair(ch)
  view.dispatch({
    changes: [
      { from, insert: open },
      { from: to, insert: close },
    ],
    selection: { anchor: from },
  })
}

function deleteSurround(view: EditorView, ch: string) {
  const range = findSurrounding(view, ch)
  if (!range) return
  const [start, end] = range
  view.dispatch({
    changes: [
      { from: start, to: start + 1, insert: '' },
      { from: end, to: end + 1, insert: '' },
    ],
    selection: { anchor: start },
  })
}

function changeSurround(view: EditorView, fromCh: string, toCh: string) {
  const range = findSurrounding(view, fromCh)
  if (!range) return
  const [start, end] = range
  const [open, close] = wrapPair(toCh)
  view.dispatch({
    changes: [
      { from: start, to: start + 1, insert: open },
      { from: end, to: end + 1, insert: close },
    ],
    selection: { anchor: start },
  })
}

function setupVimCommands() {
  if (initialized) return
  initialized = true

  Vim.defineEx('write', 'w', cm => { saveHandlers.get(cm.cm6)?.() })

  // y -> s transitions operatorPending into 'surround', so Vim's native motions/text-objects (iw, aw, i), $, s/yss, ...) compute the range.
  Vim.defineOperator('surround', (cm, args, ranges, oldAnchor) => {
    const view = cm.cm6 as EditorView
    const range = ranges[0]
    if (!range) return oldAnchor
    let from = Math.min(cm.indexFromPos(range.anchor), cm.indexFromPos(range.head))
    let to = Math.max(cm.indexFromPos(range.anchor), cm.indexFromPos(range.head))
    if (args?.linewise) {
      const slice = view.state.sliceDoc(from, to)
      from += slice.match(/^\s*/)?.[0].length ?? 0
      to -= slice.match(/\s*$/)?.[0].length ?? 0
    }
    if (from < to) pendingSurround.set(view, { kind: 'add', from, to })
    return oldAnchor
  })
  Vim.mapCommand('s', 'operator', 'surround', {}, { context: 'operatorPending' })

  Vim.defineAction('visualSurround', (cm, args) => {
    const ch = args?.selectedCharacter
    if (!ch) return
    const view = cm.cm6 as EditorView
    const { from, to } = view.state.selection.main
    if (from === to) return
    wrapRange(view, from, to, ch)
    Vim.handleKey(cm, '<Esc>', 'user')
  })
  Vim.mapCommand('S<character>', 'action', 'visualSurround', {}, { context: 'visual', isEdit: true })
}

const surroundKeyHandler = Prec.highest(EditorView.domEventHandlers({
  keydown(event, view) {
    const pending = pendingSurround.get(view)
    if (pending) {
      if (event.key === 'Shift' || event.key === 'Control' || event.key === 'Alt' || event.key === 'Meta') return false
      if (event.key === 'Escape' || (event.ctrlKey && (event.key === '[' || event.key === 'c'))) {
        pendingSurround.delete(view)
        event.preventDefault()
        return true
      }
      if (event.ctrlKey || event.metaKey || event.altKey || event.key.length !== 1) {
        pendingSurround.delete(view)
        return false
      }
      event.preventDefault()
      if (pending.kind === 'add') {
        pendingSurround.delete(view)
        wrapRange(view, pending.from, pending.to, event.key)
      } else if (pending.kind === 'delete') {
        pendingSurround.delete(view)
        deleteSurround(view, event.key)
      } else if (pending.kind === 'change-from') {
        pendingSurround.set(view, { kind: 'change-to', from: event.key })
      } else {
        pendingSurround.delete(view)
        changeSurround(view, pending.from, event.key)
      }
      return true
    }

    if (event.key !== 's' || event.ctrlKey || event.metaKey || event.altKey) return false
    const cm = getCM(view)
    const vs = cm?.state?.vim
    if (!cm || !vs || vs.insertMode || vs.visualMode) return false
    const op = vs.inputState.operator
    if (op !== 'delete' && op !== 'change') return false
    Vim.handleKey(cm, '<Esc>', 'user')
    pendingSurround.set(view, { kind: op === 'delete' ? 'delete' : 'change-from' })
    event.preventDefault()
    return true
  },
}))

const vimCtrlKeymap = Prec.highest(keymap.of([
  {
    key: 'Ctrl-[',
    run: editorView => {
      const cm = getCM(editorView)
      if (!cm) return false
      pendingSurround.delete(editorView)
      Vim.handleKey(cm, '<Esc>', 'user')
      return true
    },
  },
  ...VIM_CTRL_KEYS.map(k => ({
    key: `Ctrl-${k}`,
    run: (editorView: EditorView) => {
      const cm = getCM(editorView)
      if (!cm || cm.state.vim?.insertMode) return false
      Vim.handleKey(cm, `<C-${k}>`, 'user')
      return true
    },
  })),
]))

export function createVimExtension(view: EditorView, onSave: () => void): Extension {
  setupVimCommands()
  saveHandlers.set(view, onSave)
  return [surroundKeyHandler, vimCtrlKeymap, vim()]
}

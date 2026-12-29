import { type Extension, Prec } from '@codemirror/state'
import { type EditorView, keymap } from '@codemirror/view'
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
  '{': ['{', '}'],
  '}': ['{', '}'],
  B: ['{', '}'],
  '<': ['<', '>'],
  '>': ['<', '>'],
}

const saveHandlers = new WeakMap<EditorView, () => void>()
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

function wordRange(view: EditorView, bigWord: boolean, around: boolean): [number, number] | null {
  const doc = view.state.doc
  const pos = view.state.selection.main.head
  const line = doc.lineAt(pos)
  const rel = pos - line.from
  const text = line.text
  if (!text) return null
  const isWord = (c: string) => bigWord ? !/\s/.test(c) : /[\w$]/.test(c)
  let s = Math.min(rel, text.length - 1)
  if (!isWord(text[s])) return null
  let e = s
  while (s > 0 && isWord(text[s - 1])) s--
  while (e + 1 < text.length && isWord(text[e + 1])) e++
  if (around) {
    if (e + 1 < text.length && text[e + 1] === ' ') e++
    else if (s > 0 && text[s - 1] === ' ') s--
  }
  return [line.from + s, line.from + e + 1]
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

function setupVimCommands() {
  if (initialized) return
  initialized = true

  Vim.defineEx('write', 'w', cm => { saveHandlers.get(cm.cm6)?.() })

  Vim.defineAction('deleteSurround', (cm, args) => {
    const ch = args?.selectedCharacter
    if (!ch) return
    const view = cm.cm6 as EditorView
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
  })

  Vim.defineAction('changeSurround', (cm, args) => {
    const fromCh = (args as Record<string, unknown> | undefined)?.from as string | undefined
    const toCh = args?.selectedCharacter
    if (!fromCh || !toCh) return
    const view = cm.cm6 as EditorView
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
  })

  Vim.defineAction('visualSurround', (cm, args) => {
    const ch = args?.selectedCharacter
    if (!ch) return
    const view = cm.cm6 as EditorView
    const { from, to } = view.state.selection.main
    if (from === to) return
    wrapRange(view, from, to, ch)
    Vim.handleKey(cm, '<Esc>', 'user')
  })

  Vim.defineAction('addSurround', (cm, args) => {
    const ch = args?.selectedCharacter
    const mode = (args as Record<string, unknown> | undefined)?.mode as string | undefined
    if (!ch || !mode) return
    const view = cm.cm6 as EditorView
    let range: [number, number] | null = null
    if (mode === 'line') {
      const line = view.state.doc.lineAt(view.state.selection.main.head)
      const trimmed = line.text.trim()
      if (trimmed) {
        const lead = line.text.indexOf(trimmed)
        range = [line.from + lead, line.from + lead + trimmed.length]
      }
    } else if (mode === 'eol') {
      const head = view.state.selection.main.head
      const line = view.state.doc.lineAt(head)
      if (head < line.to) range = [head, line.to]
    } else {
      range = wordRange(view, mode.includes('W'), mode.startsWith('a'))
    }
    if (range) wrapRange(view, range[0], range[1], ch)
  })

  Vim.mapCommand('ds<character>', 'action', 'deleteSurround', {}, { context: 'normal', isEdit: true })
  Vim.mapCommand('S<character>', 'action', 'visualSurround', {}, { context: 'visual', isEdit: true })
  for (const from of Object.keys(PAIRS)) {
    Vim.mapCommand(`cs${from}<character>`, 'action', 'changeSurround', { from }, { context: 'normal', isEdit: true })
  }
  for (const [keys, mode] of [
    ['yss<character>', 'line'],
    ['ys$<character>', 'eol'],
    ['ysiw<character>', 'iw'],
    ['ysaw<character>', 'aw'],
    ['ysiW<character>', 'iW'],
    ['ysaW<character>', 'aW'],
  ] as const) {
    Vim.mapCommand(keys, 'action', 'addSurround', { mode }, { context: 'normal', isEdit: true })
  }
}

export function createVimExtension(view: EditorView, onSave: () => void): Extension {
  setupVimCommands()
  saveHandlers.set(view, onSave)
  return [
    Prec.highest(keymap.of([{
      key: 'Ctrl-[',
      run: editorView => {
        const cm = getCM(editorView)
        if (!cm) return false
        Vim.handleKey(cm, '<Esc>', 'user')
        return true
      },
    }])),
    vim(),
  ]
}

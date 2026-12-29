import { CharCategory, type EditorState, type Extension, RangeSetBuilder } from '@codemirror/state'
import { Decoration, type DecorationSet, EditorView, ViewPlugin, type ViewUpdate } from '@codemirror/view'

export type OverviewMark = { line: number; ratio: number; current: boolean }

const MAX_DOC_LENGTH = 500_000
const MAX_MATCHES = 500
const matchMark = Decoration.mark({ class: 'cm-selectionMatch' })
const mainMatchMark = Decoration.mark({ class: 'cm-selectionMatch cm-selectionMatch-main' })

function isWordBoundary(check: (ch: string) => CharCategory, text: string, from: number, to: number): boolean {
  return (from === 0 || check(text[from - 1]) !== CharCategory.Word) &&
    (to === text.length || check(text[to]) !== CharCategory.Word)
}

function activeQuery(state: EditorState): { query: string; wholeWord: boolean; from: number; to: number; empty: boolean } | null {
  if (state.selection.ranges.length !== 1 || state.doc.length > MAX_DOC_LENGTH) return null
  const range = state.selection.main
  const check = state.charCategorizer(range.head)
  if (range.empty) {
    const word = state.wordAt(range.head)
    if (!word) return null
    const query = state.sliceDoc(word.from, word.to)
    if (!query || check(query[0]) !== CharCategory.Word) return null
    return { query, wholeWord: true, from: word.from, to: word.to, empty: true }
  }
  const len = range.to - range.from
  if (len < 1 || len > 200) return null
  const query = state.sliceDoc(range.from, range.to)
  if (!query.trim() || query.includes('\n')) return null
  const wholeWord = check(query[0]) === CharCategory.Word &&
    check(query[query.length - 1]) === CharCategory.Word &&
    (range.from === 0 || check(state.sliceDoc(range.from - 1, range.from)) !== CharCategory.Word) &&
    (range.to === state.doc.length || check(state.sliceDoc(range.to, range.to + 1)) !== CharCategory.Word)
  return { query, wholeWord, from: range.from, to: range.to, empty: false }
}

function findMatches(state: EditorState): { ranges: Array<{ from: number; to: number }>; currentLine: number; empty: boolean } | null {
  const target = activeQuery(state)
  if (!target) return null
  const text = state.doc.toString()
  const check = state.charCategorizer(target.from)
  const ranges: Array<{ from: number; to: number }> = []
  let index = 0
  while (index <= text.length - target.query.length) {
    const found = text.indexOf(target.query, index)
    if (found < 0) break
    const end = found + target.query.length
    if (!target.wholeWord || isWordBoundary(check, text, found, end)) {
      ranges.push({ from: found, to: end })
      if (ranges.length >= MAX_MATCHES) break
    }
    index = end
  }
  if (target.empty && ranges.length < 2) return null
  return { ranges, currentLine: state.doc.lineAt(target.from).number, empty: target.empty }
}

export function selectionMatchesExtension(onMarks: (marks: OverviewMark[]) => void): Extension {
  return ViewPlugin.fromClass(class {
    decorations: DecorationSet = Decoration.none

    constructor(view: EditorView) {
      this.recompute(view)
    }

    update(update: ViewUpdate) {
      if (update.selectionSet || update.docChanged) this.recompute(update.view)
    }

    recompute(view: EditorView) {
      const result = findMatches(view.state)
      if (!result || !result.ranges.length) {
        this.decorations = Decoration.none
        onMarks([])
        return
      }
      const { doc } = view.state
      const totalLines = Math.max(1, doc.lines)
      const byLine = new Map<number, OverviewMark>()
      const builder = new RangeSetBuilder<Decoration>()
      const main = view.state.selection.main

      for (const { from, to } of result.ranges) {
        const line = doc.lineAt(from).number
        if (!byLine.has(line)) {
          byLine.set(line, {
            line,
            ratio: totalLines === 1 ? 0.5 : (line - 1) / (totalLines - 1),
            current: line === result.currentLine,
          })
        }
        // basicSetup already highlights non-empty selections; only decorate word-around-cursor
        if (result.empty) {
          const isMain = from <= main.head && main.head <= to
          builder.add(from, to, isMain ? mainMatchMark : matchMark)
        }
      }
      this.decorations = result.empty ? builder.finish() : Decoration.none
      onMarks([...byLine.values()])
    }
  }, {
    decorations: plugin => plugin.decorations,
  })
}

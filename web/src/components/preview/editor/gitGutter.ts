import { Chunk } from '@codemirror/merge'
import { type Extension, RangeSet, RangeSetBuilder, StateEffect, StateField, Text } from '@codemirror/state'
import { gutter, GutterMarker } from '@codemirror/view'
import type { GitBase } from '../../../types'

type DiffKind = 'added' | 'modified' | 'deleted'

class GitGutterMarker extends GutterMarker {
  readonly kind: DiffKind
  readonly staged: boolean

  constructor(kind: DiffKind, staged: boolean) {
    super()
    this.kind = kind
    this.staged = staged
  }

  toDOM() {
    const el = document.createElement('span')
    el.className = `cm-git-marker ${this.kind}${this.staged ? ' staged' : ''}`
    el.title = `${this.staged ? 'Staged' : 'Changed'}: ${this.kind}`
    return el
  }
}

const MARKERS: Record<`${DiffKind}:${0 | 1}`, GitGutterMarker> = {
  'added:0': new GitGutterMarker('added', false),
  'modified:0': new GitGutterMarker('modified', false),
  'deleted:0': new GitGutterMarker('deleted', false),
  'added:1': new GitGutterMarker('added', true),
  'modified:1': new GitGutterMarker('modified', true),
  'deleted:1': new GitGutterMarker('deleted', true),
}

export const setGitBase = StateEffect.define<GitBase | null>()

function markChunks(
  baseText: string,
  doc: Text,
  staged: boolean,
  marks: Map<number, GitGutterMarker>,
) {
  const baseDoc = Text.of(baseText.split(/\r\n?|\n/))
  for (const chunk of Chunk.build(baseDoc, doc)) {
    if (chunk.fromB === chunk.toB) {
      const lineNo = chunk.fromB < doc.length ? doc.lineAt(chunk.fromB).number : doc.lines
      marks.set(lineNo, MARKERS[`deleted:${staged ? 1 : 0}`])
      continue
    }
    const kind: DiffKind = chunk.fromA === chunk.toA ? 'added' : 'modified'
    const startLine = doc.lineAt(chunk.fromB).number
    const endLine = doc.lineAt(chunk.endB).number
    const marker = MARKERS[`${kind}:${staged ? 1 : 0}`]
    for (let line = startLine; line <= endLine; line++) marks.set(line, marker)
  }
}

function buildMarkers(base: GitBase | null, doc: Text): RangeSet<GutterMarker> {
  if (!base?.tracked) return RangeSet.empty
  const marks = new Map<number, GitGutterMarker>()
  if (base.index !== null && base.head !== base.index) {
    markChunks(base.head ?? '', doc, true, marks)
  }
  if (base.index !== null) {
    markChunks(base.index, doc, false, marks)
  } else if (base.head !== null) {
    markChunks(base.head, doc, false, marks)
  }
  const builder = new RangeSetBuilder<GutterMarker>()
  for (const lineNo of [...marks.keys()].sort((a, b) => a - b)) {
    builder.add(doc.line(lineNo).from, doc.line(lineNo).from, marks.get(lineNo)!)
  }
  return builder.finish()
}

const gitGutterField = StateField.define<{ base: GitBase | null; markers: RangeSet<GutterMarker> }>({
  create: () => ({ base: null, markers: RangeSet.empty }),
  update(value, tr) {
    let base = value.base
    let changed = false
    for (const effect of tr.effects) {
      if (effect.is(setGitBase)) {
        base = effect.value
        changed = true
      }
    }
    if (!changed && !tr.docChanged) return value
    return { base, markers: buildMarkers(base, tr.state.doc) }
  },
})

export function gitGutterExtension(): Extension {
  return [
    gitGutterField,
    gutter({
      class: 'cm-git-gutter',
      markers: view => view.state.field(gitGutterField).markers,
    }),
  ]
}

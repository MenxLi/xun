export type ComposerSegment = { kind: 'text' | 'command' | 'file'; text: string }

export interface FileQuery {
  directory: string
  query: string
  start: number
  end: number
}

export function matchFileQuery(text: string, cursor: number, knownDirs: ReadonlySet<string>): FileQuery | null {
  const end = Math.min(cursor, text.length)
  const before = text.slice(0, end)
  const start = before.lastIndexOf('@')
  if (start === -1 || (start > 0 && /[\w.-]/.test(before[start - 1]))) return null
  const value = before.slice(start + 1)
  if (/[\r\n]/.test(value)) return null
  const slash = value.lastIndexOf('/')
  const directory = slash === -1 ? '' : value.slice(0, slash)
  if (/\s/.test(value) && (slash === -1 || !knownDirs.has(directory))) return null
  return { directory, query: value.slice(slash + 1).toLowerCase(), start, end }
}

export function tokenizeComposer(
  text: string,
  commands: ReadonlySet<string>,
  knownFiles: ReadonlySet<string>,
): ComposerSegment[] {
  if (!text) return []
  const out: ComposerSegment[] = []
  let i = 0
  const cmd = text.match(/^\/([^\s]+)/)
  if (cmd && commands.has(cmd[1])) {
    out.push({ kind: 'command', text: cmd[0] })
    i = cmd[0].length
  }
  const paths = [...knownFiles].sort((a, b) => b.length - a.length)
  let plain = i
  while (paths.length && (i = text.indexOf('@', i)) !== -1) {
    const path = (i === 0 || !/[\w.-]/.test(text[i - 1]))
      ? paths.find(p => text.startsWith(p, i + 1) && !/[\w./-]/.test(text[i + 1 + p.length] ?? ''))
      : undefined
    if (!path) { i++; continue }
    if (i > plain) out.push({ kind: 'text', text: text.slice(plain, i) })
    const end = i + 1 + path.length
    out.push({ kind: 'file', text: text.slice(i, end) })
    i = plain = end
  }
  if (plain < text.length) out.push({ kind: 'text', text: text.slice(plain) })
  return out
}

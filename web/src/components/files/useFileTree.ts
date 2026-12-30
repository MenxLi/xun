import { computed, ref } from 'vue'
import { api, errorMessage } from '../../api'
import type { FileEntry } from '../../types'

export type TreeRow =
  | { kind: 'entry'; key: string; entry: FileEntry; depth: number }
  | { kind: 'create'; key: string; parent: string; action: 'create' | 'createFile'; depth: number }

export type GitBadge = { label: string; kind: string; title: string }

export function parentOf(target: string): string {
  const slash = target.lastIndexOf('/')
  return slash > 0 ? target.slice(0, slash) : ''
}

export function ancestorsOf(target: string): string[] {
  const result: string[] = []
  let slash = target.indexOf('/')
  while (slash > 0) {
    result.push(target.slice(0, slash))
    slash = target.indexOf('/', slash + 1)
  }
  return result
}

// Resolve an edit value: a leading / is workspace-root-relative, anything
// else is relative to `base`. Collapses ./.. segments.
// Returns null when the result would climb out of the workspace root.
export function resolveRelative(value: string, base: string): string | null {
  const joined = value.startsWith('/') || !base ? value : `${base}/${value}`
  const segments: string[] = []
  for (const segment of joined.split('/')) {
    if (!segment || segment === '.') continue
    if (segment === '..') {
      if (!segments.length) return null
      segments.pop()
      continue
    }
    segments.push(segment)
  }
  return segments.join('/')
}

export function useFileTree(options: {
  agentId: () => string
  available: () => boolean | null
  search: () => string
  inline: () => { action: 'create' | 'createFile' | 'move' | null; parent: string; editingPath?: string }
  onError: (message: string) => void
  loadErrorFallback: () => string
}) {
  const dirEntries = ref<Record<string, FileEntry[]>>({})
  const expanded = ref<Set<string>>(new Set())
  const loadingDirs = ref<Set<string>>(new Set())
  const loading = ref(false)
  const gitBranch = ref<string | null>(null)
  const gitRepos = ref<Set<string>>(new Set())
  const gitStatus = ref<Record<string, string>>({})
  let generation = 0

  const rootLoaded = computed(() => '' in dirEntries.value)
  const rootEmpty = computed(() => rootLoaded.value && !(dirEntries.value['']?.length))
  const gitChangeCount = computed(() => Object.values(gitStatus.value).filter(code => code !== '!!').length)

  const gitInfo = computed(() => {
    const badges: Record<string, GitBadge> = {}
    const ignored = new Set<string>()
    for (const [filePath, code] of Object.entries(gitStatus.value)) {
      if (code === '!!') { ignored.add(filePath); continue }
      if (code === '??') badges[filePath] = { label: 'U', kind: 'untracked', title: 'Untracked' }
      else {
        const [x, y] = code
        badges[filePath] = x !== ' ' && y !== ' '
          ? { label: `${x}${y}`, kind: 'modified', title: `Staged (${x}) & Changed (${y})` }
          : x !== ' '
            ? { label: x, kind: 'staged', title: `Staged (${x})` }
            : { label: y, kind: 'modified', title: `Changed (${y})` }
      }
      for (const dir of ancestorsOf(filePath)) {
        if (!badges[dir]) badges[dir] = { label: '•', kind: 'dir', title: 'Contains git changes' }
      }
    }
    return { badges, ignored }
  })

  const gitBadges = computed(() => gitInfo.value.badges)
  const isIgnored = (target: string) =>
    gitInfo.value.ignored.has(target) || ancestorsOf(target).some(dir => gitInfo.value.ignored.has(dir))

  const treeRows = computed<TreeRow[]>(() => {
    const query = options.search().trim().toLowerCase()
    const inline = options.inline()
    const rows: TreeRow[] = []

    if (!query) {
      const walk = (dir: string, depth: number) => {
        if ((inline.action === 'create' || inline.action === 'createFile') && inline.parent === dir) {
          rows.push({ kind: 'create', key: `__create__:${dir}`, parent: dir, action: inline.action, depth })
        }
        for (const entry of dirEntries.value[dir] ?? []) {
          rows.push({ kind: 'entry', key: entry.path, entry, depth })
          if (entry.kind === 'directory' && expanded.value.has(entry.path)) {
            walk(entry.path, depth + 1)
          }
        }
      }
      walk('', 0)
      return rows
    }

    const matchCache = new Map<string, boolean>()
    const matches = (entry: FileEntry): boolean => {
      const cached = matchCache.get(entry.path)
      if (cached !== undefined) return cached
      let hit = entry.path === inline.editingPath || entry.name.toLowerCase().includes(query)
      if (!hit && entry.kind === 'directory') {
        hit = (dirEntries.value[entry.path] ?? []).some(matches)
      }
      matchCache.set(entry.path, hit)
      return hit
    }
    const walkFiltered = (dir: string, depth: number) => {
      for (const entry of dirEntries.value[dir] ?? []) {
        if (!matches(entry)) continue
        rows.push({ kind: 'entry', key: entry.path, entry, depth })
        if (entry.kind === 'directory' && (dirEntries.value[entry.path]?.some(matches))) {
          walkFiltered(entry.path, depth + 1)
        }
      }
    }
    walkFiltered('', 0)
    return rows
  })

  function reset() {
    generation += 1
    dirEntries.value = {}
    expanded.value = new Set()
    loadingDirs.value = new Set()
    gitRepos.value = new Set()
    gitBranch.value = null
    gitStatus.value = {}
  }

  function loadGitStatus(gen = generation) {
    const agentId = options.agentId()
    if (!options.available() || !agentId) {
      gitBranch.value = null
      gitStatus.value = {}
      return
    }
    api.gitStatus(agentId)
      .then(data => {
        if (gen !== generation) return
        gitBranch.value = data.branch
        gitStatus.value = data.entries
      })
      .catch(() => {
        if (gen !== generation) return
        gitBranch.value = null
        gitStatus.value = {}
      })
  }

  async function loadDir(dir: string, gen = generation): Promise<boolean> {
    const agentId = options.agentId()
    if (!options.available() || !agentId) return false
    loadingDirs.value = new Set(loadingDirs.value).add(dir)
    try {
      const listing = await api.files(agentId, dir)
      if (gen !== generation) return false
      if (dir) {
        const hasGit = listing.entries.some(entry => entry.name === '.git')
        if (hasGit !== gitRepos.value.has(dir)) {
          const next = new Set(gitRepos.value)
          if (hasGit) next.add(dir)
          else next.delete(dir)
          gitRepos.value = next
        }
      }
      dirEntries.value = { ...dirEntries.value, [dir]: listing.entries.filter(entry => entry.name !== '.git') }
      return true
    } catch (reason) {
      if (gen === generation && dir === '') options.onError(errorMessage(reason, options.loadErrorFallback()))
      return false
    } finally {
      if (loadingDirs.value.has(dir)) {
        const next = new Set(loadingDirs.value)
        next.delete(dir)
        loadingDirs.value = next
      }
    }
  }

  async function revealPath(target: string, includeTargetDir = false) {
    if (!options.available() || !options.agentId()) return
    const dirs = ancestorsOf(target)
    if (includeTargetDir && target) dirs.push(target)
    if (!dirs.length) return
    const next = new Set(expanded.value)
    dirs.forEach(dir => next.add(dir))
    expanded.value = next
    const gen = generation
    await Promise.all(
      ['', ...dirs].filter(dir => !(dir in dirEntries.value)).map(dir => loadDir(dir, gen)),
    )
  }

  function pruneDirCache(prefix: string) {
    const match = (dir: string) => dir === prefix || dir.startsWith(`${prefix}/`)
    expanded.value = new Set([...expanded.value].filter(dir => !match(dir)))
    gitRepos.value = new Set([...gitRepos.value].filter(dir => !match(dir)))
    const nextEntries: Record<string, FileEntry[]> = {}
    for (const [dir, list] of Object.entries(dirEntries.value)) {
      if (!match(dir)) nextEntries[dir] = list
    }
    dirEntries.value = nextEntries
  }

  function toggleDir(dir: string) {
    const next = new Set(expanded.value)
    if (next.has(dir)) {
      next.delete(dir)
      expanded.value = next
    } else {
      next.add(dir)
      expanded.value = next
      if (!(dir in dirEntries.value)) void loadDir(dir)
    }
  }

  function collapseAll() {
    expanded.value = new Set()
  }

  async function refresh() {
    const gen = generation
    if (!options.available() || !options.agentId()) {
      dirEntries.value = {}
      expanded.value = new Set()
      gitBranch.value = null
      gitStatus.value = {}
      options.onError('')
      return
    }
    loadGitStatus()
    loading.value = true
    options.onError('')
    try {
      const dirs = ['', ...expanded.value]
      const results = await Promise.all(dirs.map(async dir => [dir, await loadDir(dir, gen)] as const))
      if (gen !== generation) return
      const missing = results.filter(([dir, ok]) => dir !== '' && !ok).map(([dir]) => dir)
      if (missing.length) {
        const next = new Set(expanded.value)
        missing.forEach(dir => next.delete(dir))
        expanded.value = next
      }
    } finally {
      if (gen === generation) loading.value = false
    }
  }

  return {
    expanded,
    loadingDirs,
    loading,
    gitBranch,
    gitRepos,
    gitStatus,
    gitBadges,
    gitChangeCount,
    isIgnored,
    rootLoaded,
    rootEmpty,
    treeRows,
    reset,
    revealPath,
    pruneDirCache,
    toggleDir,
    collapseAll,
    refresh,
    loadGitStatus,
  }
}

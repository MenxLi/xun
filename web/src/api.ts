import type { AgentInfo, CommandInfo, DisplayEvent, FileListing, GitBase, GitStatus, ImageDescriptor, ModelCapabilities, PathInfo, PendingPrompt, PortProxy, SavedFile, ServeServer, SessionInfo, SessionList, SteeringItem, WebConfig } from './types'
import i18n from './i18n'

const configuredServiceRoot = import.meta.env.VITE_XUN_BASE_PATH as string | undefined
const inferredServiceRoot = location.pathname.match(/^(.*)\/chat(?:\/|$)/)?.[1] ?? ''
const serviceRoot = (configuredServiceRoot ?? inferredServiceRoot).replace(/\/$/, '')
let displayBaseUrl = `${serviceRoot}/session`

export function appUrl(path: string): string {
  return `${displayBaseUrl}${path}`
}

export function configureSession(path: string): void {
  const suffix = path.split('/').filter(Boolean).map(encodeURIComponent).join('/')
  displayBaseUrl = `${serviceRoot}/session${suffix ? `/${suffix}` : ''}`
}

function sessionUrl(): string {
  return `${serviceRoot}/api/sessions`
}

function proxyUrl(): string {
  return `${serviceRoot}/api/proxies`
}

export function chatUrl(sessionPath: string): string {
  const url = new URL(`${serviceRoot}/chat/`, location.origin)
  url.searchParams.set('session', sessionPath)
  return `${url.pathname}${url.search}`
}

export function docsUrl(): string {
  return `${serviceRoot}/docs/`
}

// clears the auth cookie server-side; navigate there since fetch follows the redirect itself
export async function logout(): Promise<void> {
  await fetch(`${serviceRoot}/logout`, { method: 'POST' }).catch(() => null)
  window.location.assign(`${serviceRoot}/login`)
}

interface ApiFailure extends Error {
  status?: number
  detail?: { code?: string; modified_at?: number }
}

export function errorMessage(reason: unknown, fallback: string): string {
  return reason instanceof Error ? reason.message : fallback
}

export function writeConflict(reason: unknown): 'stale' | 'exists' | null {
  const failure = reason as ApiFailure
  if (!(failure instanceof Error) || failure.status !== 409) return null
  const code = failure.detail?.code
  return code === 'stale' || code === 'exists' ? code : null
}

async function fetchOk(url: string, options?: RequestInit): Promise<Response> {
  const response = await fetch(url, options)
  if (!response.ok) {
    const body = await response.json().catch(() => null) as { detail?: string | { code?: string } } | null
    const detail = body?.detail
    const failure = new Error(typeof detail === 'string' ? detail : i18n.global.t('errors.requestFailed', { status: response.status })) as ApiFailure
    failure.status = response.status
    failure.detail = typeof detail === 'object' && detail !== null ? detail : undefined
    throw failure
  }
  return response
}

function request<T>(url: string, options?: RequestInit): Promise<T> {
  return fetchOk(url, options).then(response => response.json() as Promise<T>)
}

export function fetchBinary(url: string, signal?: AbortSignal): Promise<ArrayBuffer> {
  return fetchOk(url, { signal }).then(response => response.arrayBuffer())
}

function query(params: Record<string, string>): string {
  return new URLSearchParams(params).toString()
}

export function formatTokens(tokens: number): string {
  if (tokens >= 1_000_000) return `${(tokens / 1_000_000).toFixed(2)}M`
  if (tokens >= 1_000) return `${(tokens / 1_000).toFixed(1)}K`
  return `${tokens}`
}

export function eventTime(event: { timestamp: number }): string {
  return new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit' }).format(event.timestamp * 1000)
}

export function fullEventTime(event: { timestamp: number }): string {
  return new Date(event.timestamp * 1000).toLocaleString()
}

export const api = {
  sessions: () => request<SessionList>(sessionUrl()),
  createSession: (name?: string) => request<SessionInfo>(`${sessionUrl()}/create`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name: name || null }),
  }),
  renameSession: (path: string, name: string) => request<SessionInfo>(`${sessionUrl()}/rename`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ path, name }),
  }),
  forkSession: (path: string, name?: string) => request<SessionInfo>(`${sessionUrl()}/fork`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ path, name: name || null }),
  }),
  removeSession: (path: string) => request<{ removed: boolean }>(`${sessionUrl()}/remove`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ path }),
  }),
  reorderSessions: (paths: string[]) => request<SessionInfo[]>(`${sessionUrl()}/reorder`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ paths }),
  }),
  config: () => request<WebConfig>(appUrl('/api/config')),
  events: () => request<DisplayEvent[]>(appUrl('/api/events')),
  prompts: () => request<PendingPrompt[]>(appUrl('/api/prompts')),
  resolvePrompt: (promptId: string, value: string) => request<{ resolved: boolean }>(
    appUrl(`/api/prompts/${encodeURIComponent(promptId)}/resolve`),
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ type: 'choice', prompt_id: promptId, value }),
    },
  ),
  agents: () => request<AgentInfo[]>(appUrl('/api/agents')),
  running: () => request<string[]>(appUrl('/api/running')),
  steering: (agentId: string) => request<SteeringItem[]>(appUrl(`/api/steering/${encodeURIComponent(agentId)}`)),
  addSteering: (agentId: string, payload: { content: string; images: ImageDescriptor[] }) =>
    request<{ key: string | null }>(appUrl(`/api/steering/${encodeURIComponent(agentId)}`), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  updateSteering: (agentId: string, key: string, payload: { content: string; images: ImageDescriptor[] }) =>
    request<{ updated: boolean }>(appUrl(`/api/steering/${encodeURIComponent(agentId)}/${encodeURIComponent(key)}`), {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  removeSteering: (agentId: string, key: string) =>
    request<{ removed: boolean }>(appUrl(`/api/steering/${encodeURIComponent(agentId)}/${encodeURIComponent(key)}`), { method: 'DELETE' }),
  commands: (agentId: string) => request<CommandInfo[]>(appUrl(`/api/commands/${encodeURIComponent(agentId)}`)),
  capabilities: (agentId: string) => request<ModelCapabilities>(appUrl(`/api/capabilities/${encodeURIComponent(agentId)}`)),
  files: (agentId: string, path = '') =>
    request<FileListing>(appUrl(`/api/files/${encodeURIComponent(agentId)}?${query({ path })}`)),
  fileInfo: (agentId: string, path: string) =>
    request<PathInfo>(appUrl(`/api/files/${encodeURIComponent(agentId)}/info?${query({ path })}`)),
  gitBase: (agentId: string, path: string) =>
    request<GitBase>(appUrl(`/api/git/${encodeURIComponent(agentId)}/base?${query({ path })}`)),
  gitStatus: (agentId: string, path?: string) =>
    request<GitStatus>(appUrl(`/api/git/${encodeURIComponent(agentId)}/status?${query({ path: path ?? '' })}`)),
  contentUrl: (agentId: string, path: string) =>
    appUrl(`/api/files/${encodeURIComponent(agentId)}/content/${path.split('/').map(encodeURIComponent).join('/')}`),
  textContent: (agentId: string, path: string) =>
    fetchOk(api.contentUrl(agentId, path)).then(response => response.text()),
  downloadUrl: (agentId: string, path: string) =>
    appUrl(`/api/files/${encodeURIComponent(agentId)}/download?${query({ path })}`),
  thumbUrl: (agentId: string, path: string) =>
    appUrl(`/api/files/${encodeURIComponent(agentId)}/thumb?${query({ path })}`),
  archiveUrl: (agentId: string, path: string) =>
    appUrl(`/api/files/${encodeURIComponent(agentId)}/archive?${query({ path })}`),
  upload: (agentId: string, path: string, files: File[]) => {
    const body = new FormData()
    body.append('path', path)
    files.forEach(file => body.append('files', file))
    return request<{ uploaded: string[] }>(
      appUrl(`/api/files/${encodeURIComponent(agentId)}/upload`),
      { method: 'POST', body },
    )
  },
  createDirectory: (agentId: string, path: string) =>
    request<{ path: string }>(appUrl(`/api/files/${encodeURIComponent(agentId)}/create-directory`), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path }),
    }),
  move: (agentId: string, path: string, destination: string) =>
    request<{ path: string }>(appUrl(`/api/files/${encodeURIComponent(agentId)}/move`), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path, destination }),
    }),
  remove: (agentId: string, path: string) =>
    request<{ deleted: boolean }>(appUrl(`/api/files/${encodeURIComponent(agentId)}/delete`), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path }),
    }),
  // baseModifiedAt is the mtime the editor loaded; 0 creates only a new file, null forces the write
  writeText: (agentId: string, path: string, content: string, baseModifiedAt: number | null) =>
    request<SavedFile>(appUrl(`/api/files/${encodeURIComponent(agentId)}/write`), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path, content, base_modified_at: baseModifiedAt }),
    }),
  serveServers: (agentId: string) =>
    request<{ servers: ServeServer[] }>(appUrl(`/api/serve/${encodeURIComponent(agentId)}`)),
  startServe: (agentId: string, path: string) =>
    request<ServeServer>(appUrl(`/api/serve/${encodeURIComponent(agentId)}/start`), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path }),
    }),
  stopServe: (agentId: string, key: string) =>
    request<{ stopped: boolean }>(appUrl(`/api/serve/${encodeURIComponent(agentId)}/${encodeURIComponent(key)}/stop`), { method: 'POST' }),
  serveHref: (server: ServeServer) =>
    new URL(appUrl(server.url), location.origin).href,
  proxies: () =>
    request<{ proxies: PortProxy[] }>(proxyUrl()),
  startProxy: (port: number, ttl: number) =>
    request<PortProxy>(`${proxyUrl()}/start`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ port, ttl }),
    }),
  renewProxy: (id: string, ttl?: number) =>
    request<PortProxy>(`${proxyUrl()}/${encodeURIComponent(id)}/renew`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(ttl == null ? {} : { ttl }),
    }),
  stopProxy: (id: string) =>
    request<{ stopped: boolean }>(`${proxyUrl()}/${encodeURIComponent(id)}/stop`, { method: 'POST' }),
  proxyHref: (proxy: PortProxy) =>
    new URL(proxy.url, location.origin).href,
}

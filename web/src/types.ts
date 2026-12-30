export interface AgentInfo {
  identifier: string
  name: string
  workdir: string
  total_tokens?: number | null
}

export interface SpanSnapshot {
  parent: SpanSnapshot | null
  execution: string | null
  step: string | null
  tool_call: string | null
}

export interface CommandInfo {
  name: string
  description: string
}

export interface ToolInfo {
  name: string
  description: string
  required_capabilities: string[]
}

export interface ExtensionRecord {
  name: string
  description: string
  status: 'uninitialized' | 'ready' | 'loaded' | 'skipped' | 'failed'
  reason?: string | null
  source?: string | null
}

type EventEnvelope<Name extends string, Payload> = {
  name: Name
  agent: AgentInfo
  span: SpanSnapshot
  timestamp: number
  meta?: Record<string, unknown>
  payload: Payload
}

export type ToolCallDisplayEvent = EventEnvelope<'ToolCallEvent', {
  tool_call_id: string
  tool_name: string
  args: Record<string, unknown>
}>

export type ToolResultDisplayEvent = EventEnvelope<'ToolResultEvent', {
  tool_call_id: string
  result: unknown
  is_error: boolean
}>

export interface ImageDescriptor {
  kind: 'url' | 'base64'
  value: string
}

export interface ArtifactRef {
  path: string
  dir?: boolean
  note?: string
}

export interface UiPayload {
  html: string
  title?: string
}

export type DisplayEvent =
  | EventEnvelope<'AgentBindEvent', Record<string, never>>
  | EventEnvelope<'AgentUnbindEvent', Record<string, never>>
  | EventEnvelope<'AgentRunningStartEvent', Record<string, never>>
  | EventEnvelope<'AgentRunningEndEvent', Record<string, never>>
  | EventEnvelope<'ModelWorkingEvent', { model_call_id: string; remaining_iterations?: number | null }>
  | EventEnvelope<'ModelMessageEvent', { model_call_id: string; content: string; reasoning?: string | null; conclusive: boolean }>
  | ToolCallDisplayEvent
  | ToolResultDisplayEvent
  | EventEnvelope<'ShowHistoryEvent', { history: Array<{ role: string; content: unknown }> }>
  | EventEnvelope<'ShowHelpEvent', { commands: CommandInfo[] }>
  | EventEnvelope<'ShowToolsEvent', { tools: ToolInfo[] }>
  | EventEnvelope<'ShowExtensionsEvent', { title?: string; extensions: ExtensionRecord[] }>
  | EventEnvelope<'UserCommandEvent', { name: string; arguments?: string | null }>
  | EventEnvelope<'UserMessageEvent', { content: string; images: ImageDescriptor[] }>
  | EventEnvelope<'InfoEvent', { message: string }>
  | EventEnvelope<'HTMLInfoEvent', { html: string; title?: string | null }>
  | EventEnvelope<'ConfirmEvent', { prompt: string; choices: string[]; choice: string; source: 'user' | 'auto'; message?: string | null }>
  | EventEnvelope<'WarningEvent', { message: string }>
  | EventEnvelope<'ErrorEvent', { message: string }>
  | EventEnvelope<'CustomEvent', { value: unknown }>

export type ModelMessageDisplayEvent = Extract<DisplayEvent, { name: 'ModelMessageEvent' }>

// Workspace artifacts (files/folders) attached by a tool to the closing message's meta.
export function artifactRefsOf(event: ModelMessageDisplayEvent): ArtifactRef[] {
  const refs = event.meta?.artifacts
  if (!Array.isArray(refs)) return []
  return refs.filter((ref): ref is ArtifactRef =>
    typeof ref === 'object' && ref !== null && typeof (ref as ArtifactRef).path === 'string')
}

// Interactive HTML UI attached by respond_with_ui to the closing message's meta.
export function uiPayloadOf(event: DisplayEvent): UiPayload | null {
  if (event.name !== 'ModelMessageEvent') return null
  const ui = event.meta?.ui
  if (typeof ui !== 'object' || ui === null) return null
  const html = (ui as UiPayload).html
  if (typeof html !== 'string' || !html.trim()) return null
  const title = (ui as UiPayload).title
  return typeof title === 'string' && title.trim() ? { html, title: title.trim() } : { html }
}
export type ConfirmDisplayEvent = Extract<DisplayEvent, { name: 'ConfirmEvent' }>

export type ToolItem = { key: string; call: ToolCallDisplayEvent; result?: ToolResultDisplayEvent }

export interface PendingPrompt {
  id: string
  agent_id: string | null
  span: SpanSnapshot
  prompt: string
  choices: string[]
  message?: string
  title?: string
  subtitle?: string
  default?: string
  allow_extra?: boolean
}

export interface SteeringItem {
  key: string
  content: string
  images: ImageDescriptor[]
}

export interface SavedFile {
  path: string
  size: number
  modified_at: number
}

export interface GitBase {
  tracked: boolean
  head: string | null
  index: string | null
}

export interface GitStatus {
  branch: string | null
  entries: Record<string, string>
}

export interface FileEntry {
  name: string
  path: string
  kind: 'file' | 'directory'
}

export interface PathInfo extends FileEntry {
  size: number | null
  media_type: string | null
  is_text: boolean
  modified_at: number
}

// PathInfo narrowed to files
export interface FileInfo extends PathInfo {
  kind: 'file'
  size: number
  media_type: string
}

export interface FileListing {
  path: string
  entries: FileEntry[]
}

export interface ServeServer {
  key: string
  path: string
  url: string
  expires_at: number
}

export interface PortProxy {
  id: string
  port: number
  url: string
  expires_at: number
  ttl: number
}

export interface WebConfig {
  expose_files: boolean
}

export type SessionStatus = 'asleep' | 'idle' | 'running' | 'waiting'

export interface SessionInfo {
  path: string
  name: string
  status: SessionStatus
}

export interface SessionList {
  sessions: SessionInfo[]
  can_manage: boolean
  can_fork: boolean
}

export interface ModelCapabilities {
  model: string
  capabilities: Array<'vision'>
}

export type ServerMessage = DisplayEvent
  | { type: 'pending_prompt'; data: PendingPrompt }
  | { type: 'prompt_resolved'; prompt_id: string }
  | { type: 'steering_consumed'; agent_id: string; keys: string[] }
  | { type: 'accepted'; client_id: string }

export type ClientMessage =
  | { type: 'message'; client_id: string; agent_id: string; content: string; images: ImageDescriptor[] }
  | { type: 'command'; client_id: string; agent_id: string; name: string; arguments: string | null }
  | { type: 'cancel'; agent_id: string }

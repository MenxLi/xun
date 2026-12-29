<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Bot, BookOpen, Check, Flame, Github, Globe, Languages, LoaderCircle, Monitor, Moon, PanelLeftClose, PanelLeftOpen, PanelRightClose, PanelRightOpen, Settings, Sun, Type } from 'lucide-vue-next'
import { api, appUrl, chatUrl, configureSession, docsUrl, formatTokens } from './api'
import i18n, { resolveLocale, type Language } from './i18n'
import InputComposer from './components/InputComposer.vue'
import EventStream from './components/EventStream.vue'
import FlameView from './components/FlameView.vue'
import FileBrowser from './components/files/FileBrowser.vue'
import PortProxyMenu from './components/PortProxyMenu.vue'
import PromptCard from './components/PromptCard.vue'
import SessionSidebar from './components/SessionSidebar.vue'
import SteeringCard from './components/SteeringCard.vue'
import StickyScroll from './components/StickyScroll.vue'
import type { AgentInfo, ClientMessage, CommandInfo, DisplayEvent, ImageDescriptor, PendingPrompt, ServerMessage, SessionInfo, SteeringItem } from './types'
import { useSettingsStore, type Theme } from './stores/settings'
import { useInputHistoryStore } from './stores/inputHistory'
import { useSessionBuffersStore } from './stores/sessionBuffers'
import { setTabActivity } from './tabStatus'

const settings = useSettingsStore()
const inputHistory = useInputHistoryStore()
const sessionBuffers = useSessionBuffersStore()
const { t } = useI18n()
const version = __XUN_VERSION__
const sourceCodeUrl = 'https://github.com/MenxLi/xun'
const sessionStorageKey = chatUrl('/').split('?')[0]

const events = ref<DisplayEvent[]>([])
const agents = ref<AgentInfo[]>([])
const selectedOnly = ref(false)
const flameOpen = ref(false)
const commands = ref<CommandInfo[]>([])
const connected = ref(false)
const exposeFiles = ref<boolean | null>(null)
const topbarMenu = ref<'settings' | 'proxy' | null>(null)
const sessions = ref<SessionInfo[]>([])
const canManageSessions = ref(false)
const canForkSessions = ref(false)
const sessionBusy = ref(false)
const sessionError = ref('')
const narrowLayout = ref(window.innerWidth < 900)
const narrowPanel = ref<'sessions' | 'files' | null>(null)
const pendingPrompts = ref<PendingPrompt[]>([])
const supportsVision = ref(false)
const sending = ref(false)
const runningAgents = ref(new Set<string>())
const cancellingAgents = ref(new Set<string>())
const sendError = ref('')
const promptErrors = ref(new Map<string, string>())
const resolvingPrompts = ref(new Set<string>())
const stream = ref<InstanceType<typeof StickyScroll> | null>(null)
const fileBrowser = ref<InstanceType<typeof FileBrowser> | null>(null)
let socket: WebSocket | null = null
let reconnectTimer: number | undefined
let sessionRefreshTimer: number | undefined
let commandRefreshTimer: number | undefined
let sessionMutationSeq = 0
let agentDataRequest = 0
const syncing = ref(false)
let queuedMessages: ServerMessage[] = []
type Submission = {
  payload: Extract<ClientMessage, { type: 'message' | 'command' }>
  input: string
  imageUrls: string[]
  sessionPath: string
}
let pendingSubmission: Submission | null = null

// steering entries carry the agent they belong to; the API is per-agent
type SteeringEntry = SteeringItem & { agentId: string }
const steering = ref<SteeringEntry[]>([])
const steeringSending = ref(false)

// The overlay's CSS-delayed fade-in (.stream-loading) hides it on fast loads:
// unmounted before it ever paints, no JS timers, no flicker.

const currentSessionPath = computed(() => sessionBuffers.currentPath)
const input = computed({
  get: () => sessionBuffers.current.input,
  set: value => { sessionBuffers.current.input = value },
})
const images = computed({
  get: () => sessionBuffers.current.images,
  set: value => { sessionBuffers.current.images = value },
})
const selectedAgentId = computed({
  get: () => sessionBuffers.current.selectedAgentId,
  set: value => { sessionBuffers.current.selectedAgentId = value },
})
const browserState = computed({
  get: () => sessionBuffers.current.browser,
  set: value => { sessionBuffers.current.browser = value },
})
const showSessions = computed(() => narrowLayout.value ? narrowPanel.value === 'sessions' : settings.sessionsOpen)
const showFiles = computed(() => narrowLayout.value ? narrowPanel.value === 'files' : settings.filesOpen)
const selectedAgent = computed(() => agents.value.find(agent => agent.identifier === selectedAgentId.value))
const selectedAgentRunning = computed(() => runningAgents.value.has(selectedAgentId.value))
const selectedAgentCancelling = computed(() => cancellingAgents.value.has(selectedAgentId.value))
const visibleEvents = computed(() => selectedOnly.value && selectedAgentId.value
  ? events.value.filter(event => event.agent.identifier === selectedAgentId.value)
  : events.value,
)
const visiblePrompts = computed(() => selectedOnly.value && selectedAgentId.value
  ? pendingPrompts.value.filter(prompt => prompt.agent_id === selectedAgentId.value)
  : pendingPrompts.value,
)
const visibleSteering = computed(() => selectedOnly.value && selectedAgentId.value
  ? steering.value.filter(item => item.agentId === selectedAgentId.value)
  : steering.value,
)
const streamEvents = computed(() => visibleEvents.value.filter(event =>
  event.name !== 'AgentRunningStartEvent'
  && event.name !== 'AgentRunningEndEvent',
))
const anyRunning = computed(() => runningAgents.value.size > 0)
const anyWaiting = computed(() => pendingPrompts.value.length > 0)
const streamSize = computed(() => streamEvents.value.length + visiblePrompts.value.length + visibleSteering.value.length)
const showWelcome = computed(() => streamSize.value === 0 && connected.value && agents.value.length > 0)
const streamViewKey = computed(() => `${currentSessionPath.value}:${selectedOnly.value ? selectedAgentId.value : '*'}`)
const selectedAgentTokens = computed(() => {
  for (let i = events.value.length - 1; i >= 0; i--) {
    const event = events.value[i]
    if (event.agent.identifier !== selectedAgentId.value) continue
    return event.agent.total_tokens ?? null
  }
  return null
})

watch(() => settings.theme, theme => {
  if (theme === 'system') delete document.documentElement.dataset.theme
  else document.documentElement.dataset.theme = theme
}, { immediate: true })
watch(() => settings.language, language => {
  i18n.global.locale.value = resolveLocale(language)
}, { immediate: true })
watch([selectedAgentId, selectedOnly], () => stream.value?.anchor())
watch([anyRunning, anyWaiting], ([running, waiting]) => setTabActivity({ running, waiting }), { immediate: true })
watch([selectedAgentId, currentSessionPath], async ([agentId, sessionPath], [previousAgentId, previousSessionPath]) => {
  const requestId = ++agentDataRequest
  commands.value = []
  supportsVision.value = false
  if (sessionPath === previousSessionPath && agentId !== previousAgentId) clearImages()
  if (!agentId) return
  try {
    const [commandData, capabilityData] = await Promise.all([api.commands(agentId), api.capabilities(agentId)])
    if (requestId !== agentDataRequest) return
    commands.value = commandData
    supportsVision.value = capabilityData.capabilities.includes('vision')
  } catch {
    if (requestId === agentDataRequest) commands.value = []
  }
})

// While typing a "/" command, refresh the command list (debounced) so newly
// registered commands show up; only replace the cached list when it changed.
watch(input, () => {
  if (!selectedAgentId.value || !/^\/[^\s]*$/.test(input.value)) return
  window.clearTimeout(commandRefreshTimer)
  commandRefreshTimer = window.setTimeout(refreshCommands, 150)
})

async function refreshCommands() {
  const agentId = selectedAgentId.value
  if (!agentId) return
  try {
    const data = await api.commands(agentId)
    if (agentId !== selectedAgentId.value) return
    if (JSON.stringify(data) !== JSON.stringify(commands.value)) commands.value = data
  } catch {
    // keep the previous list on failure
  }
}

async function fetchInitialData() {
  return Promise.all([
    api.config(), api.events(), api.agents(), api.running(), api.prompts(),
  ])
}

function applyInitialData([config, eventData, agentData, runningData, promptData]: Awaited<ReturnType<typeof fetchInitialData>>) {
  exposeFiles.value = config.expose_files
  events.value = eventData
  agents.value = agentData
  runningAgents.value = new Set(runningData)
  pendingPrompts.value = promptData
  ensureAgentSelection()
  void refreshSteering()
}

// steering lives outside the event stream (REST-only mutations), so it is
// refreshed on connect and dropped by consumed/removal broadcasts
async function refreshSteering() {
  const sessionPath = currentSessionPath.value
  try {
    const batches = await Promise.all(agents.value.map(agent => api.steering(agent.identifier)))
    if (currentSessionPath.value !== sessionPath) return
    steering.value = batches.flatMap((items, index) =>
      items.map(item => ({ ...item, agentId: agents.value[index].identifier })))
  } catch {
    // keep the previous list on failure
  }
}

async function loadSessions() {
  const seq = sessionMutationSeq
  try {
    const listing = await api.sessions()
    if (seq !== sessionMutationSeq) return
    sessions.value = listing.sessions
    canManageSessions.value = listing.can_manage
    canForkSessions.value = listing.can_fork
    sessionError.value = ''
    if (socket && !listing.sessions.some(session => session.path === currentSessionPath.value)) {
      const fallback = listing.sessions[0]
      if (fallback) switchSession(fallback.path)
    }
  } catch (error) {
    if (seq === sessionMutationSeq) {
      sessionError.value = error instanceof Error ? error.message : t('sessions.loadError')
    }
  }
}

async function createSession() {
  sessionBusy.value = true
  sessionError.value = ''
  try {
    const session = await api.createSession()
    ++sessionMutationSeq
    await loadSessions()
    switchSession(session.path)
  } catch (error) {
    sessionError.value = error instanceof Error ? error.message : t('sessions.createError')
  } finally {
    sessionBusy.value = false
  }
}

async function forkSession(session: SessionInfo) {
  sessionBusy.value = true
  sessionError.value = ''
  try {
    const forked = await api.forkSession(session.path)
    ++sessionMutationSeq
    await loadSessions()
    switchSession(forked.path)
  } catch (error) {
    sessionError.value = error instanceof Error ? error.message : t('sessions.forkError')
  } finally {
    sessionBusy.value = false
  }
}

const MAX_AUTO_SESSION_NAME = 28

function isDefaultSessionName(session: SessionInfo): boolean {
  return session.name === (session.path.replace(/^\//, '') || 'Session')
}

function toSessionTitle(content: string): string {
  const normalized = content.trim().replace(/\s+/g, ' ')
  const chars = Array.from(normalized)
  return chars.length > MAX_AUTO_SESSION_NAME
    ? `${chars.slice(0, MAX_AUTO_SESSION_NAME).join('')}…`
    : normalized
}

function maybeAutoRenameSession(sessionPath: string, content: string) {
  if (!canManageSessions.value) return
  const session = sessions.value.find(item => item.path === sessionPath)
  const title = toSessionTitle(content)
  if (!session || !title || !isDefaultSessionName(session)) return
  void renameSession(session, title, true)
}

async function renameSession(session: SessionInfo, name: string, silent = false) {
  ++sessionMutationSeq
  const previous = session.name
  sessions.value = sessions.value.map(item => item.path === session.path ? { ...item, name } : item)
  if (!silent) sessionError.value = ''
  try {
    const renamed = await api.renameSession(session.path, name)
    sessions.value = sessions.value.map(item => item.path === renamed.path ? renamed : item)
  } catch (error) {
    sessions.value = sessions.value.map(item => item.path === session.path ? { ...item, name: previous } : item)
    if (!silent) sessionError.value = error instanceof Error ? error.message : t('sessions.renameError')
  }
}

async function removeSession(session: SessionInfo) {
  sessionBusy.value = true
  sessionError.value = ''
  try {
    await api.removeSession(session.path)
    ++sessionMutationSeq
    const remaining = sessions.value.filter(item => item.path !== session.path)
    sessions.value = remaining
    if (session.path === currentSessionPath.value) {
      const next = remaining[0]?.path || '/'
      switchSession(next)
    }
    sessionBuffers.discard(session.path)
  } catch (error) {
    sessionError.value = error instanceof Error ? error.message : t('sessions.removeError')
  } finally {
    sessionBusy.value = false
  }
}

async function reorderSessions(paths: string[]) {
  if (!canManageSessions.value) return
  const seq = ++sessionMutationSeq
  const byPath = new Map(sessions.value.map(item => [item.path, item]))
  sessions.value = [
    ...paths.flatMap(path => {
      const item = byPath.get(path)
      byPath.delete(path)
      return item ? [item] : []
    }),
    ...byPath.values(),
  ]
  sessionError.value = ''
  try {
    const updated = await api.reorderSessions(paths)
    if (seq === sessionMutationSeq) sessions.value = updated
  } catch (error) {
    if (seq === sessionMutationSeq) {
      await loadSessions()
      sessionError.value = error instanceof Error ? error.message : t('sessions.reorderError')
    }
  }
}

function toggleSessions() {
  if (narrowLayout.value) narrowPanel.value = showSessions.value ? null : 'sessions'
  else settings.sessionsOpen = !settings.sessionsOpen
}

function toggleFiles() {
  if (narrowLayout.value) narrowPanel.value = showFiles.value ? null : 'files'
  else settings.filesOpen = !settings.filesOpen
}

function closeSessions() {
  if (narrowLayout.value) narrowPanel.value = null
  else settings.sessionsOpen = false
}

function closeFiles() {
  if (narrowLayout.value) narrowPanel.value = null
  else settings.filesOpen = false
}

// Open a referenced workspace artifact from the lazily mounted file panel:
// folders browse, files preview maximized. When the panel is closed, stage the
// target in the per-session browser state for FileBrowser to restore on mount.
function openArtifact(path: string, dir: boolean) {
  if (showFiles.value && fileBrowser.value) {
    if (dir) void fileBrowser.value.openDir(path)
    else void fileBrowser.value.openPath(path)
    return
  }
  if (dir) {
    browserState.value.path = path
  } else {
    browserState.value.previewPath = path
    browserState.value.previewFullscreen = true
  }
  if (narrowLayout.value) narrowPanel.value = 'files'
  else settings.filesOpen = true
}

function updateLayout() {
  const next = window.innerWidth < 900
  if (next !== narrowLayout.value) narrowPanel.value = null
  narrowLayout.value = next
}

function ensureAgentSelection() {
  if (!agents.value.some(agent => agent.identifier === selectedAgentId.value)) {
    selectedAgentId.value = agents.value[0]?.identifier || ''
  }
}

function applyAgentEvent(event: DisplayEvent) {
  const agent = event.agent
  if (event.name === 'AgentBindEvent') {
    const index = agents.value.findIndex(item => item.identifier === agent.identifier)
    if (index === -1) agents.value.push(agent)
    else agents.value[index] = agent
  } else if (event.name === 'AgentUnbindEvent') {
    agents.value = agents.value.filter(item => item.identifier !== agent.identifier)
    steering.value = steering.value.filter(item => item.agentId !== agent.identifier)
  } else return
  ensureAgentSelection()
}

function resetSessionData() {
  events.value = []
  agents.value = []
  commands.value = []
  pendingPrompts.value = []
  steering.value = []
  runningAgents.value = new Set()
  cancellingAgents.value = new Set()
  resolvingPrompts.value = new Set()
  promptErrors.value = new Map()
  exposeFiles.value = null
  sendError.value = ''
  sending.value = false
  steeringSending.value = false
}

function connect() {
  const protocol = location.protocol === 'https:' ? 'wss' : 'ws'
  const nextSocket = new WebSocket(`${protocol}://${location.host}${appUrl('/ws')}`)
  socket = nextSocket
  syncing.value = true
  nextSocket.addEventListener('open', async () => {
    if (socket !== nextSocket) return
    connected.value = true
    let data: Awaited<ReturnType<typeof fetchInitialData>>
    try {
      data = await fetchInitialData()
    } catch {
      if (socket === nextSocket) nextSocket.close()
      return
    }
    if (socket !== nextSocket) return
    applyInitialData(data)
    syncing.value = false
    queuedMessages.forEach(handleServerMessage)
    queuedMessages = []
    resendPendingSubmission()
  })
  nextSocket.addEventListener('message', message => {
    if (socket !== nextSocket) return
    const payload = JSON.parse(message.data) as ServerMessage
    if (syncing.value) queuedMessages.push(payload)
    else handleServerMessage(payload)
  })
  nextSocket.addEventListener('close', () => {
    if (socket !== nextSocket) return
    connected.value = false
    sending.value = pendingSubmission !== null
    syncing.value = false
    queuedMessages = []
    reconnectTimer = window.setTimeout(connect, 2500)
  })
}

function disconnect(clearPending = true) {
  window.clearTimeout(reconnectTimer)
  const previousSocket = socket
  socket = null
  connected.value = false
  syncing.value = false
  queuedMessages = []
  if (clearPending) pendingSubmission = null
  previousSocket?.close()
}

function switchSession(path: string, updateHistory = true) {
  if (narrowLayout.value && narrowPanel.value === 'sessions') narrowPanel.value = null
  if (path === currentSessionPath.value && socket && socket.readyState < WebSocket.CLOSING) return
  disconnect()
  sessionBuffers.select(path)
  settings.lastSessions[sessionStorageKey] = path
  configureSession(path)
  resetSessionData()
  if (updateHistory) window.history.replaceState(null, '', chatUrl(path))
  connect()
}

function handleServerMessage(payload: ServerMessage) {
  if (isAccepted(payload)) {
    acceptSubmission(payload.client_id)
  } else if (isPendingPrompt(payload)) {
    pendingPrompts.value = [...pendingPrompts.value.filter(prompt => prompt.id !== payload.data.id), payload.data]
  } else if (isPromptResolved(payload)) {
    pendingPrompts.value = pendingPrompts.value.filter(prompt => prompt.id !== payload.prompt_id)
  } else if (isSteeringConsumed(payload)) {
    const consumed = new Set(payload.keys)
    steering.value = steering.value.filter(item => item.agentId !== payload.agent_id || !consumed.has(item.key))
  } else if (payload.name === 'AgentRunningStartEvent' || payload.name === 'AgentRunningEndEvent') {
    events.value.push(payload)
    const running = new Set(runningAgents.value)
    const cancelling = new Set(cancellingAgents.value)
    if (payload.name === 'AgentRunningStartEvent') {
      running.add(payload.agent.identifier)
      cancelling.delete(payload.agent.identifier)
    } else {
      running.delete(payload.agent.identifier)
      cancelling.delete(payload.agent.identifier)
      void refreshSteering() // a run ending may have left buffered steering behind
    }
    runningAgents.value = running
    cancellingAgents.value = cancelling
  } else {
    applyAgentEvent(payload)
    events.value.push(payload)
    if (payload.name === 'ModelMessageEvent' && payload.payload.conclusive
      && payload.agent.identifier === agents.value[0]?.identifier) {
      void fileBrowser.value?.refresh()
    }
  }
}

function isPendingPrompt(payload: ServerMessage): payload is Extract<ServerMessage, { type: 'pending_prompt' }> {
  return 'type' in payload && payload.type === 'pending_prompt'
}

function isPromptResolved(payload: ServerMessage): payload is Extract<ServerMessage, { type: 'prompt_resolved' }> {
  return 'type' in payload && payload.type === 'prompt_resolved'
}

function isSteeringConsumed(payload: ServerMessage): payload is Extract<ServerMessage, { type: 'steering_consumed' }> {
  return 'type' in payload && payload.type === 'steering_consumed'
}

function isAccepted(payload: ServerMessage): payload is Extract<ServerMessage, { type: 'accepted' }> {
  return 'type' in payload && payload.type === 'accepted'
}

function send(payload: ClientMessage) {
  if (socket?.readyState !== WebSocket.OPEN) return false
  try {
    socket.send(JSON.stringify(payload))
    return true
  } catch {
    return false
  }
}

function resendPendingSubmission() {
  if (!pendingSubmission || pendingSubmission.sessionPath !== currentSessionPath.value) return
  sending.value = send(pendingSubmission.payload)
}

function acceptSubmission(clientId: string) {
  const submission = pendingSubmission
  if (!submission || submission.payload.client_id !== clientId) return
  pendingSubmission = null
  sending.value = false
  consumeComposer(submission.input, submission.imageUrls)
  if (submission.payload.type === 'message') {
    void maybeAutoRenameSession(submission.sessionPath, submission.payload.content)
  }
}

// Clear the composer for a submitted input/images pair, keeping anything the
// user typed or attached since the submission.
function consumeComposer(submittedInput: string, submittedImageUrls: string[]) {
  if (submittedInput.trim()) inputHistory.add(submittedInput.trim())
  if (input.value === submittedInput) input.value = ''
  if (submittedImageUrls.length) {
    const submitted = new Set(submittedImageUrls)
    images.value = images.value.filter(image => {
      if (!submitted.has(image.url)) return true
      URL.revokeObjectURL(image.url)
      return false
    })
  }
  stream.value?.anchor()
}

function readImage(file: File): Promise<ImageDescriptor> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.addEventListener('load', () => resolve({ kind: 'base64', value: String(reader.result) }))
    reader.addEventListener('error', () => reject(reader.error || new Error(t('errors.couldNotRead', { name: file.name }))))
    reader.readAsDataURL(file)
  })
}

async function submit() {
  const value = input.value.trim()
  if (!value && !images.value.length) return
  if (!connected.value || !selectedAgentId.value) return
  if (selectedAgentRunning.value) {
    await submitSteering()
    return
  }
  if (pendingSubmission || sending.value) return
  const targetSocket = socket
  const agentId = selectedAgentId.value
  const inputSnapshot = input.value
  const imageSnapshot = [...images.value]
  const clientId = crypto.randomUUID()
  sendError.value = ''
  sending.value = true
  if (value.startsWith('/')) {
    const [name, ...argumentsParts] = value.slice(1).split(/\s+/)
    const payload = { type: 'command', client_id: clientId, agent_id: agentId, name, arguments: argumentsParts.join(' ') || null } as const
    if (send(payload)) pendingSubmission = { payload, input: inputSnapshot, imageUrls: [], sessionPath: currentSessionPath.value }
    else sending.value = false
  } else {
    try {
      const messageImages = await Promise.all(imageSnapshot.map(image => readImage(image.file)))
      if (socket !== targetSocket) return
      const payload = { type: 'message', client_id: clientId, agent_id: agentId, content: value, images: messageImages } as const
      if (send(payload)) pendingSubmission = { payload, input: inputSnapshot, imageUrls: imageSnapshot.map(image => image.url), sessionPath: currentSessionPath.value }
      else sending.value = false
    } catch (error) {
      if (socket === targetSocket) {
        sendError.value = error instanceof Error ? error.message : t('composer.uploadError')
        sending.value = false
      }
    }
  }
}

async function sendFromGenUi(raw: string) {
  const value = raw.trim()
  if (!value || !connected.value || !selectedAgentId.value) return
  const agentId = selectedAgentId.value
  const sessionPath = currentSessionPath.value
  sendError.value = ''
  if (selectedAgentRunning.value) {
    if (steeringSending.value) return
    steeringSending.value = true
    try {
      const { key } = await api.addSteering(agentId, { content: value, images: [] })
      if (currentSessionPath.value !== sessionPath) return
      if (key) steering.value = [...steering.value, { key, content: value, images: [], agentId }]
      else await refreshSteering()
    } catch (error) {
      if (currentSessionPath.value === sessionPath) {
        sendError.value = error instanceof Error ? error.message : t('steering.sendError')
      }
    } finally {
      if (currentSessionPath.value === sessionPath) steeringSending.value = false
    }
    return
  }
  const payload = { type: 'message' as const, client_id: crypto.randomUUID(), agent_id: agentId, content: value, images: [] as ImageDescriptor[] }
  if (send(payload)) stream.value?.anchor()
}

function draftFromGenUi(text: string) {
  input.value = text
}

function cancelExecution() {
  const agentId = selectedAgentId.value
  if (!agentId || selectedAgentCancelling.value || !send({ type: 'cancel', agent_id: agentId })) return
  cancellingAgents.value = new Set(cancellingAgents.value).add(agentId)
}

// steering send: plain input while the selected agent runs; a failed post
// leaves the composer untouched so the user can retry
async function submitSteering() {
  const value = input.value.trim()
  if ((!value && !images.value.length) || !connected.value || !selectedAgentId.value || steeringSending.value) return
  if (value.startsWith('/')) {
    sendError.value = t('steering.noCommand')
    return
  }
  const sessionPath = currentSessionPath.value
  const agentId = selectedAgentId.value
  const inputSnapshot = input.value
  const imageSnapshot = [...images.value]
  steeringSending.value = true
  sendError.value = ''
  try {
    const descriptors = await Promise.all(imageSnapshot.map(image => readImage(image.file)))
    const { key } = await api.addSteering(agentId, { content: value, images: descriptors })
    if (currentSessionPath.value !== sessionPath) return
    if (key) steering.value = [...steering.value, { key, content: value, images: descriptors, agentId }]
    else await refreshSteering() // raced with the agent going idle: delivered as a normal message
    consumeComposer(inputSnapshot, imageSnapshot.map(image => image.url))
  } catch (error) {
    if (currentSessionPath.value === sessionPath) {
      sendError.value = error instanceof Error ? error.message : t('steering.sendError')
    }
  } finally {
    if (currentSessionPath.value === sessionPath) {
      steeringSending.value = false
    }
  }
}

async function saveSteering(entry: SteeringEntry, content: string) {
  steering.value = steering.value.map(item => item.key === entry.key && item.agentId === entry.agentId ? { ...item, content } : item)
  try {
    await api.updateSteering(entry.agentId, entry.key, { content, images: entry.images })
  } catch {
    await refreshSteering() // conflict means it was consumed meanwhile; show the truth
  }
}

async function removeSteering(entry: SteeringEntry) {
  steering.value = steering.value.filter(item => item.key !== entry.key || item.agentId !== entry.agentId)
  try {
    await api.removeSteering(entry.agentId, entry.key)
  } catch {
    await refreshSteering()
  }
}

function removeImage(index: number) {
  const [image] = images.value.splice(index, 1)
  if (image) URL.revokeObjectURL(image.url)
}

function clearImages() {
  images.value.forEach(image => URL.revokeObjectURL(image.url))
  images.value = []
}

function attachImages(files: File[]) {
  images.value.push(...files.map(file => ({ file, url: URL.createObjectURL(file) })))
}

async function answerPrompt(promptId: string, value: string) {
  const sessionPath = currentSessionPath.value
  resolvingPrompts.value = new Set(resolvingPrompts.value).add(promptId)
  promptErrors.value.delete(promptId)
  try {
    await api.resolvePrompt(promptId, value)
    if (currentSessionPath.value !== sessionPath) return
    pendingPrompts.value = pendingPrompts.value.filter(prompt => prompt.id !== promptId)
  } catch (error) {
    if (currentSessionPath.value !== sessionPath) return
    promptErrors.value.set(promptId, error instanceof Error ? error.message : t('prompt.submitError'))
    promptErrors.value = new Map(promptErrors.value)
  } finally {
    if (currentSessionPath.value === sessionPath) {
      const resolving = new Set(resolvingPrompts.value)
      resolving.delete(promptId)
      resolvingPrompts.value = resolving
    }
  }
}

const themeOptions: Array<{ value: Theme; labelKey: string; icon: typeof Monitor }> = [
  { value: 'system', labelKey: 'app.themeSystem', icon: Monitor },
  { value: 'light', labelKey: 'app.themeLight', icon: Sun },
  { value: 'dark', labelKey: 'app.themeDark', icon: Moon },
]

const languageOptions: Array<{ value: Language; labelKey: string; icon: typeof Globe }> = [
  { value: 'system', labelKey: 'app.languageSystem', icon: Globe },
  { value: 'en', labelKey: 'app.languageEn', icon: Type },
  { value: 'zh', labelKey: 'app.languageZh', icon: Languages },
]

onMounted(async () => {
  await loadSessions()
  const requested = new URLSearchParams(location.search).get('session') || settings.lastSessions[sessionStorageKey] || '/'
  const initial = sessionError.value !== '' || sessions.value.some(session => session.path === requested)
    ? requested
    : sessions.value[0]?.path || '/'
  switchSession(initial)
  sessionRefreshTimer = window.setInterval(loadSessions, 2000)
  window.addEventListener('resize', updateLayout)
})
onBeforeUnmount(() => {
  window.clearInterval(sessionRefreshTimer)
  window.clearTimeout(commandRefreshTimer)
  window.removeEventListener('resize', updateLayout)
  disconnect()
  sessionBuffers.dispose()
})
</script>

<template>
  <div class="app-shell">
    <Transition name="scrim-fade">
      <div v-if="narrowLayout && showSessions" class="mobile-scrim session-scrim" @click="closeSessions" />
    </Transition>
    <Transition name="sidebar-left">
      <SessionSidebar
        v-if="showSessions"
        :sessions="sessions"
        :current-path="currentSessionPath"
        :can-manage="canManageSessions"
        :can-fork="canForkSessions"
        :busy="sessionBusy"
        :error="sessionError"
        @close="closeSessions"
        @create="createSession"
        @rename="renameSession"
        @fork="forkSession"
        @remove="removeSession"
        @reorder="reorderSessions"
        @select="switchSession"
      />
    </Transition>

    <main class="chat-shell">
      <header class="topbar" :class="{ 'settings-open': topbarMenu !== null }">
        <div class="brand">
          <button class="icon-button" :title="showSessions ? t('app.hideSessions') : t('app.showSessions')" @click="toggleSessions">
            <PanelLeftClose v-if="showSessions" :size="18" />
            <PanelLeftOpen v-else :size="18" />
          </button>
        </div>
        <div class="agent-controls">
          <span class="agent-icon">
            <Bot :size="15" />
            <span v-if="selectedAgentRunning" class="agent-running-dot" :title="t('stream.running')" />
          </span>
          <select v-model="selectedAgentId" :aria-label="t('app.activeAgent')" :disabled="!agents.length">
            <option v-if="!agents.length" value="" />
            <option v-for="agent in agents" :key="agent.identifier" :value="agent.identifier">{{ agent.name }}</option>
          </select>
          <label class="stream-filter" :title="t('app.selectedOnlyHint')">
            <input v-model="selectedOnly" type="checkbox">
            <span>{{ t('app.selectedOnly') }}</span>
          </label>
          <span v-if="selectedAgentTokens != null" class="token-badge" :title="t('app.tokensTitle')">{{ formatTokens(selectedAgentTokens) }} {{ t('app.tokens') }}</span>
          <button class="icon-button flame-toggle" :class="{ active: flameOpen }" :title="t('flame.title')" :aria-label="t('flame.title')" :aria-expanded="flameOpen" @click="flameOpen = !flameOpen"><Flame :size="15" /></button>
        </div>
        <div class="topbar-actions">
          <span class="connection" :class="{ connected }" :title="connected ? t('app.connected') : t('app.reconnecting')"><span class="connection-dot" /><span class="connection-text">{{ connected ? t('app.connected') : t('app.reconnecting') }}</span></span>
          <PortProxyMenu :open="topbarMenu === 'proxy'" @toggle="topbarMenu = topbarMenu === 'proxy' ? null : 'proxy'" @close="topbarMenu = null" />
          <div class="settings-wrap">
            <button class="icon-button" :title="t('app.displaySettings')" :aria-label="t('app.displaySettings')" :aria-expanded="topbarMenu === 'settings'" @click="topbarMenu = topbarMenu === 'settings' ? null : 'settings'"><Settings :size="17" /></button>
            <div v-if="topbarMenu === 'settings'" class="settings-menu">
              <span class="settings-label">{{ t('app.theme') }}</span>
              <div class="theme-options">
                <button v-for="option in themeOptions" :key="option.value" :class="{ selected: settings.theme === option.value }" @click="settings.theme = option.value">
                  <component :is="option.icon" :size="14" />{{ t(option.labelKey) }}<Check v-if="settings.theme === option.value" class="theme-check" :size="13" />
                </button>
              </div>
              <span class="settings-label">{{ t('app.language') }}</span>
              <div class="theme-options">
                <button v-for="option in languageOptions" :key="option.value" :class="{ selected: settings.language === option.value }" @click="settings.language = option.value">
                  <component :is="option.icon" :size="14" />{{ t(option.labelKey) }}<Check v-if="settings.language === option.value" class="theme-check" :size="13" />
                </button>
              </div>
              <label class="setting-toggle"><span>{{ t('app.renderMarkdown') }}</span><input v-model="settings.markdown" type="checkbox"></label>
              <div class="settings-footer">
                <div class="settings-links">
                  <a class="icon-button" :href="sourceCodeUrl" target="_blank" rel="noopener" :title="t('app.sourceCodeTitle')" :aria-label="t('app.sourceCodeTitle')"><Github :size="15" /></a>
                  <a class="icon-button" :href="docsUrl()" target="_blank" rel="noopener" :title="t('app.docsTitle')" :aria-label="t('app.docsTitle')"><BookOpen :size="15" /></a>
                </div>
                <span class="settings-version">v{{ version }}</span>
              </div>
            </div>
          </div>
          <button class="icon-button" :title="showFiles ? t('app.hideWorkspace') : t('app.showWorkspace')" @click="toggleFiles">
            <PanelRightClose v-if="showFiles" :size="18" />
            <PanelRightOpen v-else :size="18" />
          </button>
        </div>
      </header>

      <div class="stream-wrap">
      <StickyScroll :key="currentSessionPath" ref="stream" :size="streamSize">
        <div v-if="showWelcome" class="stream-welcome">
          <h2>{{ selectedAgent ? t('welcome.titleAgent', { name: selectedAgent.name }) : t('welcome.title') }}</h2>
          <p class="welcome-hint">{{ t('welcome.hint') }}</p>
        </div>
        <EventStream v-if="streamEvents.length" :key="streamViewKey" :events="streamEvents" :markdown="settings.markdown" :running-agents="runningAgents" :selected-agent-id="selectedAgentId" :files-available="exposeFiles === true" @preview-artifact="openArtifact" @gen-ui-send="sendFromGenUi" @gen-ui-draft="draftFromGenUi" />
        <div v-if="visiblePrompts.length || visibleSteering.length" class="prompt-stream">
          <PromptCard
            v-for="prompt in visiblePrompts"
            :key="prompt.id"
            :prompt="prompt"
            :agent-name="agents.find(agent => agent.identifier === prompt.agent_id)?.name"
            :submitting="resolvingPrompts.has(prompt.id)"
            :error="promptErrors.get(prompt.id)"
            @submit="value => answerPrompt(prompt.id, value)"
          />
          <SteeringCard
            v-for="entry in visibleSteering"
            :key="`${entry.agentId}:${entry.key}`"
            :item="entry"
            :agent-name="agents.find(agent => agent.identifier === entry.agentId)?.name"
            @save="content => saveSteering(entry, content)"
            @remove="() => removeSteering(entry)"
          />
        </div>
      </StickyScroll>
      <div v-if="syncing && !events.length && !pendingPrompts.length && !steering.length" class="stream-loading" role="status" aria-live="polite">
        <LoaderCircle :size="22" class="spinning" />
        <span>{{ t('stream.loading') }}</span>
      </div>
      </div>

      <FlameView v-if="flameOpen && selectedAgentId" :events="events" :root-id="selectedAgentId" :running="runningAgents" @close="flameOpen = false" />

      <footer class="composer-area">
        <Transition name="footer-spectrum" type="transition">
          <span v-if="selectedAgentRunning" class="footer-working-spectrum" aria-hidden="true" />
        </Transition>
        <InputComposer
          v-model="input"
          :commands="commands"
          :agent-id="selectedAgentId"
          :files-available="exposeFiles === true"
          :placeholder="selectedAgent ? t('app.messageAgent', { name: selectedAgent.name }) : ''"
          :disabled="!connected || !selectedAgent"
          :supports-vision="supportsVision"
          :images="images"
          :running="selectedAgentRunning"
          :cancelling="selectedAgentCancelling"
          :sending="sending || steeringSending"
          :error="sendError"
          @send="submit"
          @stop="cancelExecution"
          @attach="attachImages"
          @remove-image="removeImage"
        />
      </footer>

    </main>

    <Transition name="scrim-fade">
      <div v-if="narrowLayout && showFiles" class="mobile-scrim workspace-scrim" @click="closeFiles" />
    </Transition>
    <div v-if="topbarMenu !== null" class="settings-scrim" @click="topbarMenu = null" />
    <Transition name="sidebar-right">
      <FileBrowser v-if="showFiles" ref="fileBrowser" v-model:state="browserState" :agents="agents" :agent-id="selectedAgentId" :available="exposeFiles" :session-key="currentSessionPath" @close="closeFiles" />
    </Transition>

  </div>
</template>

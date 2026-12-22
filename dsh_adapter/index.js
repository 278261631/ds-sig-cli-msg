/**
 * Loopback-only bridge between the Signal tray application and live DSH sessions.
 * Runs inside the DSH Host, so it can use the ordinary session/workspace services
 * without handling browser launch tokens or cookies.
 */
import { randomBytes, randomUUID } from 'node:crypto'
import { mkdirSync, writeFileSync } from 'node:fs'
import http from 'node:http'
import path from 'node:path'

export const name = 'signal-bridge-adapter'
export const inject = ['sessionController', 'workspaceController', 'sessionQuery']

const ADAPTER_VERSION = '0.1.0'
const MAX_BODY_BYTES = 1024 * 1024

function json(res, status, value) {
  const body = JSON.stringify(value)
  res.writeHead(status, {
    'content-type': 'application/json; charset=utf-8',
    'content-length': Buffer.byteLength(body),
    'cache-control': 'no-store',
  })
  res.end(body)
}

function readJson(req) {
  return new Promise((resolve, reject) => {
    let bytes = 0
    const chunks = []
    req.on('data', chunk => {
      bytes += chunk.length
      if (bytes > MAX_BODY_BYTES) {
        reject(Object.assign(new Error('Request body too large'), { status: 413 }))
        req.destroy()
      } else {
        chunks.push(chunk)
      }
    })
    req.on('end', () => {
      try {
        resolve(chunks.length ? JSON.parse(Buffer.concat(chunks).toString('utf8')) : {})
      } catch {
        reject(Object.assign(new Error('Invalid JSON body'), { status: 400 }))
      }
    })
    req.on('error', reject)
  })
}

function errorInfo(error) {
  return {
    code: typeof error?.code === 'string' ? error.code : 'adapter/internal',
    message: error instanceof Error ? error.message : String(error),
  }
}

function textFromContent(content) {
  if (typeof content === 'string') return content
  if (!Array.isArray(content)) return ''
  return content
    .filter(block => block && block.type === 'text' && typeof block.text === 'string')
    .map(block => block.text)
    .join('')
}

/** Extract the newest committed assistant text from wait()'s newest-first records. */
export function extractAssistantReply(records) {
  if (!Array.isArray(records)) return ''
  for (const record of records) {
    const event = record?.type === 'event' ? record.event : record
    if (!event || event.type !== 'assistant/message') continue
    const data = event.data ?? {}
    const message = data.message ?? data
    const text = textFromContent(message.content ?? message.blocks ?? data.content).trim()
    if (text) return text
  }
  return ''
}

export function apply(ctx, config = {}) {
  const host = config.host ?? '127.0.0.1'
  if (host !== '127.0.0.1' && host !== 'localhost') {
    throw new Error('Signal bridge adapter only binds a loopback address')
  }
  const port = Number(config.port ?? 18766)
  const tokenFile = String(config.tokenFile ?? '').trim()
  if (!tokenFile) throw new Error('Signal bridge adapter requires config.tokenFile')
  const token = randomBytes(32).toString('hex')
  mkdirSync(path.dirname(tokenFile), { recursive: true })
  writeFileSync(tokenFile, token, { encoding: 'utf8', mode: 0o600 })

  const abort = () => new AbortController()
  const sleepSignal = () => abort().signal

  async function listTargets() {
    const controller = abort()
    const workspaces = []
    let baseline
    for await (const frame of ctx.workspaceController.follow(controller.signal)) {
      if (frame.type === 'baseline') {
        baseline = frame.value
        break
      }
    }
    const listed = await ctx.sessionController.list({}, sleepSignal())
    const summaries = new Map(listed.items.map(item => [item.sessionId, item]))
    const allIds = [...new Set(listed.items.map(item => item.sessionId))]
    const titles = new Map()
    try {
      const snapshots = await ctx.sessionQuery.readTitleSnapshots(allIds, sleepSignal())
      for (const observation of snapshots) {
        if (observation.status === 'fulfilled') {
          const title = observation.value?.title?.title
          if (typeof title === 'string' && title.trim()) titles.set(observation.sessionId, title.trim())
        }
      }
    } catch {
      // Titles are a display nicety; session routing still works without them.
    }
    const archived = new Set(baseline?.archivedSessionIds ?? [])
    const pinned = new Set(baseline?.pinnedSessionIds ?? [])
    for (const workspace of baseline?.items ?? []) {
      const sessions = (workspace.sessionIds ?? [])
        .map(id => summaries.get(id))
        .filter(Boolean)
        .map(item => ({
          sessionId: item.sessionId,
          title: titles.get(item.sessionId) ?? null,
          updatedAt: item.updatedAt,
          running: Boolean(item.running),
          blank: Boolean(item.blank),
          cwd: item.cwd ?? workspace.path,
          origin: item.origin ?? null,
          agentAvailable: Boolean(item.agentAvailable),
          archived: archived.has(item.sessionId),
          pinned: pinned.has(item.sessionId),
        }))
      const candidates = sessions
        .filter(item => !item.archived && item.origin !== 'subagent' && !item.blank)
        .sort((a, b) => b.updatedAt - a.updatedAt)
      workspaces.push({
        workspaceId: workspace.workspaceId,
        title: workspace.title,
        path: workspace.path,
        updatedAt: workspace.updatedAt,
        sessions,
        activeSessionId: candidates[0]?.sessionId ?? null,
      })
    }
    return { ok: true, adapterVersion: ADAPTER_VERSION, workspaces }
  }

  async function resolveTarget(body) {
    const targets = await listTargets()
    let workspace
    if (typeof body.workspaceId === 'string' && body.workspaceId) {
      workspace = targets.workspaces.find(item => item.workspaceId === body.workspaceId)
    } else if (typeof body.workspacePath === 'string' && body.workspacePath) {
      const wanted = path.resolve(body.workspacePath).toLowerCase()
      workspace = targets.workspaces.find(item => path.resolve(item.path).toLowerCase() === wanted)
    }
    let sessionId = typeof body.sessionId === 'string' ? body.sessionId.trim() : ''
    if (sessionId === 'auto' || !sessionId) {
      if (!workspace) throw Object.assign(new Error('Workspace not found'), { status: 404, code: 'adapter/workspace-not-found' })
      sessionId = workspace.activeSessionId ?? ''
      if (!sessionId) {
        throw Object.assign(new Error('该工作区没有可作为默认目标的非空、未归档 Session'), { status: 409, code: 'adapter/no-active-session' })
      }
    }
    if (workspace && !workspace.sessions.some(item => item.sessionId === sessionId)) {
      throw Object.assign(new Error('Session 不属于所选工作区'), { status: 409, code: 'adapter/session-outside-workspace' })
    }
    const session = workspace?.sessions.find(item => item.sessionId === sessionId)
    if (session?.archived) throw Object.assign(new Error('Session 已归档，不能发送消息'), { status: 409, code: 'adapter/session-archived' })
    if (workspace) return { workspace, sessionId, session }
    const listed = await ctx.sessionController.list({}, sleepSignal())
    const summary = listed.items.find(item => item.sessionId === sessionId)
    if (!summary) throw Object.assign(new Error('Session not found'), { status: 404, code: 'adapter/session-not-found' })
    return { workspace: null, sessionId, session: summary }
  }

  async function createSession(body) {
    const targets = await listTargets()
    const wanted = typeof body.workspacePath === 'string' ? path.resolve(body.workspacePath).toLowerCase() : null
    const workspace = wanted ? targets.workspaces.find(item => path.resolve(item.path).toLowerCase() === wanted) : null
    const result = await ctx.sessionController.create(workspace ? { workspaceId: workspace.workspaceId } : { cwd: body.cwd })
    return { ok: true, sessionId: result.sessionId, workspaceId: workspace?.workspaceId ?? null }
  }

  async function prompt(body) {
    const text = typeof body.text === 'string' ? body.text.trim() : ''
    if (!text) throw Object.assign(new Error('消息正文不能为空'), { status: 400, code: 'adapter/empty-text' })
    const target = await resolveTarget(body)
    const sessionId = target.sessionId
    const timeoutMs = Math.min(Math.max(Number(body.timeoutMs) || 600000, 1000), 1800000)
    const deadline = Date.now() + timeoutMs
    const signal = sleepSignal()
    const started = Date.now()
    // Do not interleave with an already-running desktop turn. Queue behind it,
    // then capture an idle cursor so the returned output belongs to our prompt.
    let state = await ctx.sessionController.state({ sessionId }, signal)
    while (state.running || (Array.isArray(state.queue) && state.queue.length > 0)) {
      if (Date.now() >= deadline) return { ok: false, status: 'timeout', phase: 'waiting-for-idle', sessionId, workspace: target.workspace?.path }
      const waited = await ctx.sessionController.wait({ sessionId, timeoutMs: 20000, maxMessages: 1 }, signal)
      state = waited.state
      if (waited.reason === 'input-required') {
        return { ok: false, status: 'input-required', sessionId, workspace: target.workspace?.path, pendingInput: state.pendingInput ?? [] }
      }
    }
    const cursor = state.cursor
    const requestId = typeof body.requestId === 'string' && body.requestId ? body.requestId : randomUUID()
    await ctx.sessionController.prompt({
      requestId,
      sessionId,
      mode: body.mode === 'steer' ? 'steer' : 'queue',
      content: [{ type: 'text', text }],
      clientTimeZone: typeof body.clientTimeZone === 'string' ? body.clientTimeZone : undefined,
    }, signal)
    let attempts = 0
    while (Date.now() < deadline) {
      attempts += 1
      const waited = await ctx.sessionController.wait({
        sessionId,
        afterSeq: cursor,
        timeoutMs: Math.min(20000, Math.max(1000, deadline - Date.now())),
        maxMessages: 50,
      }, signal)
      if (waited.reason === 'input-required') {
        return { ok: false, status: 'input-required', sessionId, workspace: target.workspace?.path, pendingInput: waited.state.pendingInput ?? [] }
      }
      if (waited.reason === 'idle') {
        const reply = extractAssistantReply(waited.output?.records)
        if (!reply) return { ok: false, status: 'empty-reply', sessionId, workspace: target.workspace?.path, assistantRecords: waited.output?.records?.length ?? 0 }
        return {
          ok: true,
          status: 'ok',
          sessionId,
          workspace: target.workspace?.path ?? null,
          title: target.session?.title ?? null,
          reply,
          requestId,
          elapsedMs: Date.now() - started,
          attempts,
          truncated: Boolean(waited.output?.truncated),
        }
      }
    }
    return { ok: false, status: 'timeout', phase: 'waiting-for-reply', sessionId, workspace: target.workspace?.path }
  }

  async function route(req, res) {
    if (req.headers.authorization !== `Bearer ${token}`) {
      json(res, 401, { ok: false, error: { code: 'adapter/unauthorized', message: 'Invalid adapter token' } })
      return
    }
    const url = new URL(req.url ?? '/', `http://${host}:${port}`)
    try {
      if (req.method === 'GET' && url.pathname === '/v1/health') {
        json(res, 200, { ok: true, adapterVersion: ADAPTER_VERSION, pid: process.pid })
        return
      }
      if (req.method === 'GET' && url.pathname === '/v1/targets') {
        json(res, 200, await listTargets())
        return
      }
      if (req.method === 'POST' && url.pathname === '/v1/prompt') {
        const body = await readJson(req)
        json(res, 200, await prompt(body))
        return
      }
      if (req.method === 'POST' && url.pathname === '/v1/create-session') {
        const body = await readJson(req)
        json(res, 200, await createSession(body))
        return
      }
      json(res, 404, { ok: false, error: { code: 'adapter/not-found', message: 'Unknown adapter route' } })
    } catch (error) {
      json(res, Number.isInteger(error?.status) ? error.status : 500, { ok: false, error: errorInfo(error) })
    }
  }

  const server = http.createServer((req, res) => {
    route(req, res).catch(error => {
      if (!res.headersSent) json(res, 500, { ok: false, error: errorInfo(error) })
      else res.end()
    })
  })
  server.requestTimeout = 0
  server.headersTimeout = 30000
  server.keepAliveTimeout = 65000

  ctx.effect(() => {
    server.listen(port, host)
    return () => new Promise(resolve => server.close(() => resolve()))
  })
}

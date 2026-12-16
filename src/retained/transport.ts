/** Private ports for the retained Plans UI. No renderer selects a Host root. */
import { callCapability, plansBackend } from '../backend'
import { planExecutionPrompt } from './planExecutePrompt'
import { needsChunkedWrite, readWholeDocument, writeDocumentChunked } from '../planPaging'

export interface PlansTransport {
  send<T = unknown>(type: string, payload?: Record<string, unknown>): Promise<{ payload: T }>
  on(type: string, listener: (payload: unknown) => void): () => void
}

const fileMethods: Record<string, string> = {
  'fs.read_file': 'plans.read_document',
  'fs.write_file': 'plans.write_document',
  'fs.list_dir': 'plans.list_directory',
  'fs.delete': 'plans.delete',
  'history.preserve': 'plans.history_preserve',
  'history.list': 'plans.history_list',
  'history.read': 'plans.history_read',
  'history.restore': 'plans.history_restore',
}

export const plansTransport: PlansTransport = {
  async send<T>(type: string, payload: Record<string, unknown> = {}): Promise<{ payload: T }> {
    const name = fileMethods[type]
    if (!name) throw new Error(`Unsupported Plans transport operation: ${type}`)
    // The legacy interface supplies workspace_path; the package boundary
    // deliberately drops it. The Host binds the root to the calling instance.
    const { workspace_path: _workspacePath, ...args } = payload
    const result = type === 'fs.read_file' || type === 'history.read'
      // A document (or a version of one) is returned page by page when it
      // does not fit one response.
      ? await readWholeDocument(plansBackend.call.bind(plansBackend) as never, name as 'plans.read_document' | 'plans.history_read', 'content', args)
      : type === 'fs.write_file' && typeof args.content === 'string' && needsChunkedWrite(args.content)
        // Too large for one request: stage it in parts, then commit atomically.
        ? await writeDocumentChunked(
          plansBackend.call.bind(plansBackend) as never,
          String(args.rel_path),
          args.content,
          typeof args.expected_mtime === 'number' ? args.expected_mtime : undefined,
          typeof args.expected_sha256 === 'string' ? args.expected_sha256 : undefined,
        )
        : await plansBackend.call(name, args as never)
    return { payload: (type === 'fs.delete' ? { ok: true } : result) as T }
  },
  on(type, listener) {
    if (type !== 'plans.changed') throw new Error(`Unsupported Plans event: ${type}`)
    const subscription = plansBackend.subscribe(type, listener)
    void subscription.ready.catch(() => undefined)
    return () => subscription.dispose()
  },
}

interface ExecutionResult {
  workspace_path: string
  rel_path: string
  ok: boolean
  reason?: string
}

interface ShellBridge {
  callHostAction?(action: string, args: Record<string, unknown>): Promise<{
    ok: boolean
    result?: unknown
    error?: { code: string; message?: string }
  }>
  on?(event: string, listener: (value: unknown) => void): () => void
}

function shellBridge(): ShellBridge {
  return (globalThis as typeof globalThis & { nav?: ShellBridge }).nav ?? {}
}

async function shellAction<T>(args: Record<string, unknown>): Promise<T> {
  const call = shellBridge().callHostAction
  if (!call) throw new Error('Plans shell is unavailable')
  const response = await call('plans.shell', args)
  if (!response.ok) throw new Error(response.error?.message ?? response.error?.code ?? 'Plans shell action failed')
  return response.result as T
}

/** How a dispatch went. `result` is there when the outcome is already known
 *  (the public route answers with it); without it the outcome arrives later as
 *  `plans.execution-result` (the private route). `cancelled`: the user
 *  declined the Host's confirmation, so nothing was sent. */
export interface DispatchResponse {
  delivered: boolean
  result?: { ok: boolean }
  cancelled?: true
}

function errorCode(error: unknown): string {
  return typeof error === 'object' && error !== null && typeof (error as { code?: unknown }).code === 'string'
    ? (error as { code: string }).code
    : ''
}

/** Refusals the Host gives before anything happens: an App without the public
 *  capability (Navide 0.2.52 and older), or a request or grant it does not
 *  take. The private route is still there for those, so they fall back to it.
 *  Any other failure may come after the work started, so it never retries. */
const FALL_BACK_CODES = new Set(['METHOD_NOT_FOUND', 'INVALID_ARGUMENT', 'CAPABILITY_DENIED', 'WORKSPACE_SCOPE_VIOLATION'])

function normalizedPath(path: string): string {
  return path.replace(/[\\/]+$/, '')
}

/** ui.openPath resolves a path against the Host workspace; a plan path is
 *  relative to the plans root, which is the repository root when the
 *  workspace is a folder inside one. Only when the two are the same folder
 *  does the public route open the right file. */
async function plansRootIsWorkspace(workspacePath: string): Promise<boolean> {
  try {
    const result = await plansBackend.call('plans.resolve_root', {} as never) as { root?: unknown }
    return typeof result?.root === 'string' && workspacePath !== '' &&
      normalizedPath(result.root) === normalizedPath(workspacePath)
  } catch {
    return false
  }
}

export const plansShell = {
  /** Public aiCli.dispatch first (the Host asks the user, then reports the
   *  outcome); the private shell action when this App does not offer it. */
  async dispatchPlanExecution(args: { workspace_path: string; rel_path: string; agent_key: string }): Promise<DispatchResponse> {
    try {
      const outcome = await callCapability('aiCli', 'dispatch', {
        agentKey: args.agent_key,
        prompt: planExecutionPrompt(args.rel_path),
      }) as { ok?: unknown; reason?: unknown }
      if (outcome?.ok !== true && outcome?.reason === 'no-window') return { delivered: false }
      return { delivered: true, result: { ok: outcome?.ok === true } }
    } catch (error) {
      const code = errorCode(error)
      if (code === 'USER_CANCELLED') return { delivered: false, cancelled: true }
      if (!FALL_BACK_CODES.has(code)) return { delivered: true, result: { ok: false } }
    }
    return shellAction<DispatchResponse>({ operation: 'dispatch_execution', rel_path: args.rel_path, agent_key: args.agent_key })
  },
  /** Public ui.openPath when the plans root is the workspace; the private
   *  shell action otherwise, or when this App refuses the public one. */
  async openPath(relPath: string, workspacePath = ''): Promise<{ ok: boolean; error?: string }> {
    if (await plansRootIsWorkspace(workspacePath)) {
      try {
        await callCapability('ui', 'openPath', { path: relPath })
        return { ok: true }
      } catch (error) {
        if (!FALL_BACK_CODES.has(errorCode(error))) {
          return { ok: false, ...(error instanceof Error && error.message ? { error: error.message } : {}) }
        }
      }
    }
    return shellAction<{ ok: boolean; error?: string }>({ operation: 'open_path', rel_path: relPath })
  },
  onPlanExecutionResult(listener: (result: ExecutionResult) => void): () => void {
    return shellBridge().on?.('plans.execution-result', (value) => listener(value as ExecutionResult)) ?? (() => undefined)
  },
}

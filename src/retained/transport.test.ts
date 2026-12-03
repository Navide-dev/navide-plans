import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const callCapability = vi.fn()
const backendCall = vi.fn()

vi.mock('../backend', () => ({
  callCapability: (...args: unknown[]) => callCapability(...args),
  plansBackend: { call: (...args: unknown[]) => backendCall(...args), subscribe: vi.fn() },
}))

const { plansShell } = await import('./transport')

class CodedError extends Error {
  constructor(readonly code: string) {
    super(`refused: ${code}`)
  }
}

const PLAN = '.agent-team/plans/ship_a1b2c3.html'
const ROOT = '/work/repo'
const callHostAction = vi.fn()

beforeEach(() => {
  callCapability.mockReset()
  backendCall.mockReset()
  callHostAction.mockReset()
  ;(globalThis as { nav?: unknown }).nav = { callHostAction }
  backendCall.mockResolvedValue({ ok: true, root: ROOT })
})

afterEach(() => {
  delete (globalThis as { nav?: unknown }).nav
})

describe('plansShell.dispatchPlanExecution', () => {
  const args = { workspace_path: ROOT, rel_path: PLAN, agent_key: 'codex' }

  it('sends the plan-execution prompt through aiCli.dispatch and returns its outcome', async () => {
    callCapability.mockResolvedValueOnce({ ok: true })
    await expect(plansShell.dispatchPlanExecution(args)).resolves.toEqual({ delivered: true, result: { ok: true } })
    expect(callCapability).toHaveBeenCalledWith('aiCli', 'dispatch', {
      agentKey: 'codex',
      prompt: `Execute the approved plan document at ${PLAN} (workspace-relative path). ` +
        'Read the plan first, then implement it by its todos phase by phase. ' +
        'Update the plan-meta todo status (and the matching visible markup) as you complete each phase. ' +
        'Set the plan-meta stage to "done" when all todos are complete.',
    })
    expect(callHostAction).not.toHaveBeenCalled()
  })

  it('reports no main window as undelivered and a pane failure as a failed result', async () => {
    callCapability.mockResolvedValueOnce({ ok: false, reason: 'no-window' })
    await expect(plansShell.dispatchPlanExecution(args)).resolves.toEqual({ delivered: false })
    callCapability.mockResolvedValueOnce({ ok: false, reason: 'pane-spawn-failed' })
    await expect(plansShell.dispatchPlanExecution(args)).resolves.toEqual({ delivered: true, result: { ok: false } })
    expect(callHostAction).not.toHaveBeenCalled()
  })

  it('sends nothing more when the user declines the confirmation', async () => {
    callCapability.mockRejectedValueOnce(new CodedError('USER_CANCELLED'))
    await expect(plansShell.dispatchPlanExecution(args)).resolves.toEqual({ delivered: false, cancelled: true })
    expect(callHostAction).not.toHaveBeenCalled()
  })

  it.each(['METHOD_NOT_FOUND', 'INVALID_ARGUMENT', 'CAPABILITY_DENIED'])(
    'falls back to the private shell action on %s',
    async (code) => {
      callCapability.mockRejectedValueOnce(new CodedError(code))
      callHostAction.mockResolvedValueOnce({ ok: true, result: { delivered: true } })
      await expect(plansShell.dispatchPlanExecution(args)).resolves.toEqual({ delivered: true })
      expect(callHostAction).toHaveBeenCalledWith('plans.shell', { operation: 'dispatch_execution', rel_path: PLAN, agent_key: 'codex' })
    },
  )

  it('never retries a failure that may come after the dispatch started', async () => {
    callCapability.mockRejectedValueOnce(new CodedError('INTERNAL_ERROR'))
    await expect(plansShell.dispatchPlanExecution(args)).resolves.toEqual({ delivered: true, result: { ok: false } })
    expect(callHostAction).not.toHaveBeenCalled()
  })
})

describe('plansShell.openPath', () => {
  it('opens through ui.openPath when the plans root is the workspace', async () => {
    callCapability.mockResolvedValueOnce({ ok: true })
    await expect(plansShell.openPath(PLAN, `${ROOT}/`)).resolves.toEqual({ ok: true })
    expect(callCapability).toHaveBeenCalledWith('ui', 'openPath', { path: PLAN })
    expect(callHostAction).not.toHaveBeenCalled()
  })

  it('keeps the private action when the plans root is above the workspace', async () => {
    callHostAction.mockResolvedValueOnce({ ok: true, result: { ok: true } })
    await expect(plansShell.openPath(PLAN, `${ROOT}/packages/app`)).resolves.toEqual({ ok: true })
    expect(callCapability).not.toHaveBeenCalled()
    expect(callHostAction).toHaveBeenCalledWith('plans.shell', { operation: 'open_path', rel_path: PLAN })
  })

  it('keeps the private action when the root cannot be read or the App refuses ui.openPath', async () => {
    backendCall.mockRejectedValueOnce(new Error('down'))
    callHostAction.mockResolvedValue({ ok: true, result: { ok: true } })
    await expect(plansShell.openPath(PLAN, ROOT)).resolves.toEqual({ ok: true })
    callCapability.mockRejectedValueOnce(new CodedError('CAPABILITY_DENIED'))
    await expect(plansShell.openPath(PLAN, ROOT)).resolves.toEqual({ ok: true })
    expect(callHostAction).toHaveBeenCalledTimes(2)
  })

  it('reports a failed open without retrying it', async () => {
    callCapability.mockRejectedValueOnce(new CodedError('INTERNAL_ERROR'))
    await expect(plansShell.openPath(PLAN, ROOT)).resolves.toEqual({ ok: false, error: 'refused: INTERNAL_ERROR' })
    expect(callHostAction).not.toHaveBeenCalled()
  })
})

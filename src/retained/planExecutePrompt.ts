/**
 * The plan-execution prompt a CLI agent receives when the user dispatches an
 * approved plan. Word for word the text Navide's main window types for the
 * private dispatch (src/renderer/src/lib/planExecutePrompt.ts in Navide), so
 * the agent sees the same instruction whichever route carries it.
 */
export function planExecutionPrompt(planRelPath: string): string {
  return (
    `Execute the approved plan document at ${planRelPath} (workspace-relative path). ` +
    `Read the plan first, then implement it by its todos phase by phase. ` +
    `Update the plan-meta todo status (and the matching visible markup) as you complete each phase. ` +
    `Set the plan-meta stage to "done" when all todos are complete.`
  )
}

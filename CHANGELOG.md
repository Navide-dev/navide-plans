# Changelog

## 1.4.0 (unreleased)

Needs Navide 0.2.58 (`engines.navide` is `>=0.2.58`): the manifest declares
agent tools that Navide accepts from 0.2.58 on. Navide 0.2.53 to 0.2.57 keep
1.3.0.

### Added

- Agent tools for what the Plans view already lets the user do: `plan_delete`,
  `plan_set_archived`, `plan_rename`, `plan_edit_note`, `plan_delete_note`,
  `plan_edit_todo` and `plan_delete_todo`. Navide asks the user before any of
  them runs, unless the user's own instruction asked for it. `plan_delete_note`
  deletes a review note of any author, as the Plans view does.
- Backend methods `plans.todo_edit` and `plans.todo_delete`, with the same
  island and row changes as the review toolbar's todo edit and delete. A row
  holding a nested list is edited and deleted whole, not cut at the nested
  list's first item.

### Fixed

- A file or folder whose name holds a newline, a line separator or another
  control character is no longer taken as a plan, so its path cannot add lines
  to the prompt that runs a plan.

## 1.3.0 (unreleased)

Needs Navide 0.2.53 (`engines.navide` is `>=0.2.53`, `apiVersion` `^1.5.0`):
the manifest carries `agentInstructions`, which older Navide releases do not
accept. Navide 0.2.52 and older keep 1.2.0. This release takes in the 1.2.1
changes, which were never published on their own.

### Changed

- Execute and Open in browser use public capabilities: the plan is dispatched
  through `aiCli.dispatch`, where Navide asks you to confirm every dispatch
  and shows the prompt it sends, and opened through `ui.openPath`. When the
  App does not offer them, or the plans root is above the workspace folder,
  the private Plans shell action is used as before. Declining the
  confirmation leaves the plan approved, with no message.
- The manifest declares `backend.methods` (the 31 `plans.*` methods the
  backend dispatches) and `backend.events` (`plans.changed`). Navide takes the
  Plans allowlists from this declaration instead of its own hard-coded list,
  so a new Plans method no longer needs a Navide release.
- The manifest declares the ten `plan_*` agent tools (`backend.agentTools`),
  with the input schemas the core serves, so the package is the source of
  their schemas. The core keeps serving them, so agents see no change.
- The manifest declares `agentInstructions`: the Plans paragraphs of
  Navide's agent instructions, word for word. Navide 0.2.53 sends them from
  the package and leaves its own copy out, so agents read them once, and not
  at all while Plans is disabled.

## 1.2.0 (2026-11-29)

### Added

- Report blocks: a plan can carry typed figures as data in a
  `plan-blocks` JSON island (`{"rendererVersion": "1.0", "blocks": [...]}`),
  beside `plan-meta`, which is unchanged. The backend renders nine block types
  — `kpi`, `flow`, `timeline`, `line`, `bars`, `cards`, `shots` (with yellow
  highlight boxes), `evidence` (folded `<details>`) and `callout` — into
  static HTML and inline SVG between `<!--rb:slot NAME-->` markers, styled by
  an `rb-css` style block that follows the theme's CSS variables. No script,
  no event handler, no external resource; screenshots are inlined as `data:`
  URIs, so the preview's Content Security Policy is unchanged.
- `plans.create` accepts optional `template` (`investigation`, `proposal`,
  `release`) and `blocks`. A template replaces the Goals placeholder with the
  report's sections and puts a figure slot right after the header.
- `plans.set_block` (upsert by id, optional `after`), `plans.remove_block`
  and `plans.check_blocks` (validation only, no file). Invalid blocks come
  back as `{ok: false, errors: [{path, message, fix}], warnings}` and nothing
  is written; warnings cover the report rules (`no-top-figure`,
  `long-paragraph`, `evidence-open`, template expectations).
- A hand edit of the `plan-blocks` island is redrawn when the file changes
  while a Plans view is open. Only sections whose blocks changed are redrawn;
  an invalid island keeps the last figures and shows an error banner.
  Documents without the island are never rewritten.

### Compatibility

- Works on Navide 0.2.50 and 0.2.51, whose Host routes only the existing
  `plans.*` methods. Every existing call behaves as in 1.1.11: a
  `plans.create` without `template` or `blocks` writes the same document as
  before, and the views never call the new methods. On those Apps the Host
  refuses `plans.set_block`, `plans.remove_block` and `plans.check_blocks`
  before they reach the backend; agents fill blocks there by editing the
  `plan-blocks` island, which the open Plans view redraws.
- The `{{PLAN_NAME}}`-style placeholders in the template are the workspace
  template's defaults; `plans.create` fills them (name and overview, the rest
  become `TBD`) as it always has.

## 1.1.11

### Fixed

- The plan preview no longer re-renders after a review note or other
  plan-meta-only write. The write comes back as a `plans.changed` reload; when
  the re-read document differs only in its `plan-meta` island, the preview keeps
  the frame it rendered (same document token, no flash).

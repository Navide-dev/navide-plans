# Changelog

## 1.2.1 (unreleased)

### Changed

- The manifest declares `backend.methods` (the 31 `plans.*` methods the
  backend dispatches) and `backend.events` (`plans.changed`). Navide 0.2.52
  takes the Plans allowlists from this declaration instead of its own
  hard-coded list, so a new Plans method no longer needs a Navide release.
  The names carry underscores, which Navide accepts from 0.2.52 on, so
  `engines.navide` is now `>=0.2.52`; Navide 0.2.51 and older keep 1.2.0.
- The manifest declares the ten `plan_*` agent tools (`backend.agentTools`),
  so the package is the source of their input schemas. Navide 0.2.52 lets a
  `navide.*` package declare the core tool names it owned; the core keeps
  serving them for now, so agents see no change.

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

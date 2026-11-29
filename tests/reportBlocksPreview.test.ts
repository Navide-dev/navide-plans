import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { preparePlanDocHtml } from '../src/planSecurity'

// The backend renderer's golden investigation report: every report block type,
// rendered into a plan built from the workspace template.
const golden = readFileSync(
  resolve(__dirname, '../backend/tests/fixtures/report_blocks/investigation_golden.html'),
  'utf8',
)
const nonce = '0123456789abcdef0123456789abcdef'

describe('report blocks in the plan preview', () => {
  it('pass through the preview sanitizer untouched, under the unchanged policy', () => {
    const { html } = preparePlanDocHtml(golden, { nonce, buildTrustedRuntimeScript: () => 'void 0' })
    const csp =
      '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; ' +
      `style-src 'unsafe-inline'; img-src data:; font-src data:; script-src 'nonce-${nonce}'">`
    const runtime = `<script nonce="${nonce}">void 0</scr` + 'ipt>'
    const doctype = /^<!doctype html>/i.exec(golden)![0]
    const bodyClose = golden.search(/<\/body>/i)
    // Only the policy meta and the trusted runtime are added; nothing is stripped.
    expect(html).toBe(
      doctype + csp + golden.slice(doctype.length, bodyClose) + runtime + golden.slice(bodyClose),
    )
  })

  it('carry no script of their own and no external resource', () => {
    const scripts = golden.match(/<script\b[^>]*>/gi) ?? []
    expect(scripts).toEqual([
      '<script type="application/json" id="plan-meta">',
      '<script type="application/json" id="plan-blocks">',
    ])
    const rendered = [...golden.matchAll(/<!--rb:slot [\s\S]*?<!--\/rb:slot [a-z-]+-->/g)].map((m) => m[0]).join('')
    expect(rendered).toContain('class="rb-block"')
    expect(rendered).not.toMatch(/https?:|file:|javascript:|\son[a-z]+\s*=/i)
    for (const [, src] of rendered.matchAll(/<img src="([^"]*)"/g)) expect(src.startsWith('data:image/')).toBe(true)
  })
})

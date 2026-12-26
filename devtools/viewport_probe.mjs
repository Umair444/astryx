#!/usr/bin/env node
// The observatory at every width (goal 12823): opens each view in headless chromium at a phone, a large phone, a tablet
// both ways and a desktop, and reports what does not fit — the page scrolling sideways, and the outermost elements that
// reach past the right edge where nothing clips them. One screenshot per (view, width) for the eye.
//
//   node devtools/viewport_probe.mjs [observatory URL] [--out DIR] [--only floor,chat] [--widths 360,768]
//
// With no URL it starts this tree's vite dev server (its /api proxies to the live observatory, OBS_API to point it
// elsewhere). The owner key is read from OBS_ENV (default <repo>/.env) into a throwaway chromium profile and never
// printed; the probe only navigates, it writes nothing. Exit 0 when every view fits at every width, 1 when one doesn't.
import { spawn } from 'node:child_process'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const REPO = join(dirname(fileURLToPath(import.meta.url)), '..')
const WEB = join(REPO, 'observatory/web')
const CHROME = ['/usr/bin/chromium', '/usr/bin/google-chrome-stable', '/usr/bin/chromium-browser'].find(existsSync)
const args = process.argv.slice(2)
const opt = (k) => { const i = args.indexOf(k); return i < 0 ? null : args.splice(i, 2)[1] }
const OUT = opt('--out') || mkdtempSync(join(tmpdir(), 'viewport-'))
const ONLY = opt('--only')?.split(',')
const WIDTHS = opt('--widths')?.split(',').map(Number)
const envFile = process.env.OBS_ENV || join(REPO, '.env')   // org-home: a hand tool against this checkout's dev app; OBS_ENV names another org's
const envVal = (k) => existsSync(envFile) ? (readFileSync(envFile, 'utf8').split('\n').find((l) => l.startsWith(k + '=')) || '').slice(k.length + 1).trim() : ''
const KEY = envVal('OBS_KEY')
const ORG_NAME = envVal('ASTRYX_ORG')
if (!CHROME) { console.log('no chromium'); process.exit(77) }

// each view's LANDMARK: what is on the page only once that view is drawn, never on a skeleton, the room chooser, the
// sign-in door or another view after a lost hash (abstractor-1 69175: all four measured as "fits"). A css selector, or
// text the page shows (case-insensitive). A view whose landmark never appears is NOT MEASURED, and counts as bad.
const LANDMARK = {
  floor: { text: 'the floor' }, chat: { css: '.ws textarea' }, network: { text: 'the network' }, agents: { text: 'the cast' },
  wire: { text: 'the wire' }, goals: { text: 'what the org is pursuing' }, economy: { text: 'what the org wants' },
  tools: { text: 'the workshop' }, theatre: { text: 'the org, narrated' }, memory: { text: 'the library' },
  growbot: { text: 'a body on the wire' }, monitor: { text: "the org's body" }, admin: { text: 'people and roles' },
}
const VIEWS = Object.keys(LANDMARK).filter((v) => !ONLY || ONLY.includes(v))
// desktop FIRST: touch emulation, once on, keeps (pointer: coarse) true after it is switched off (abstractor-1 69183),
// so a desktop row after a phone row was measured as a touch screen; each row also asserts its pointer below
const SIZES = [
  { name: 'desktop', w: 1440, h: 900, mobile: false },
  { name: 'phone', w: 360, h: 740, mobile: true },
  { name: 'phone-l', w: 390, h: 844, mobile: true },
  { name: 'tablet', w: 768, h: 1024, mobile: true },
  { name: 'tablet-l', w: 1024, h: 768, mobile: true },
].filter((s) => !WIDTHS || WIDTHS.includes(s.w))

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
async function until(what, test, ms = 60000) {
  const end = Date.now() + ms
  for (;;) {
    try { const v = await test(); if (v) return v } catch {}
    if (Date.now() > end) throw new Error(`timed out after ${ms / 1000}s waiting for ${what}`)
    await sleep(200)
  }
}
const kids = []
let PROFILE = ''
process.on('exit', () => {
  for (const k of kids) try { process.kill(-k.pid, 'SIGKILL') } catch { try { k.kill('SIGKILL') } catch {} }
  if (PROFILE) try { rmSync(PROFILE, { recursive: true, force: true, maxRetries: 5 }) } catch {}
})
for (const s of ['SIGINT', 'SIGTERM']) process.on(s, () => process.exit(130))
for (const e of ['unhandledRejection', 'uncaughtException']) process.on(e, (x) => { console.log(`FAIL  ${x?.message || x}`); process.exit(2) })

let URL0 = args[0]
if (!URL0) {
  const cache = mkdtempSync(join(tmpdir(), 'viewport-vite-'))
  const vite = spawn(join(WEB, 'node_modules/.bin/vite'), ['--host', '127.0.0.1'], { cwd: WEB, detached: true,
    stdio: ['ignore', 'pipe', 'ignore'], env: { ...process.env, VITE_CACHE_DIR: cache } })
  kids.push(vite)
  let said = ''
  vite.stdout.setEncoding('utf8')
  vite.stdout.on('data', (d) => { if (said.length < 65536) said += d })
  URL0 = await until('vite to print its URL', async () => said.replace(/\x1b\[[0-9;]*m/g, '').match(/Local:\s+(http:\/\/127\.0\.0\.1:\d+\/)/)?.[1])
  await until('the app entry module to compile', async () => (await fetch(new URL('/src/main.tsx', URL0))).ok)
}
PROFILE = mkdtempSync(join(tmpdir(), 'viewport-cdp-'))
kids.push(spawn(CHROME, ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${PROFILE}`, '--hide-scrollbars',
  'about:blank'], { stdio: 'ignore', detached: true }))
const port = await until('chromium\'s DevToolsActivePort', async () => Number(readFileSync(join(PROFILE, 'DevToolsActivePort'), 'utf8').split('\n')[0]) || null, 30000)
const page = await until('a chromium page', async () => (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find((t) => t.type === 'page'), 30000)
const ws = new WebSocket(page.webSocketDebuggerUrl)
await new Promise((r) => ws.addEventListener('open', r))
let id = 0
const waits = new Map()
let errors = []   // a view that throws renders blank and still "fits": its exceptions are findings too
ws.addEventListener('message', (m) => {
  const d = JSON.parse(m.data)
  if (d.id && waits.has(d.id)) { waits.get(d.id)(d); waits.delete(d.id) }
  if (d.method === 'Runtime.exceptionThrown') errors.push((d.params.exceptionDetails.exception?.description || d.params.exceptionDetails.text || '').split('\n')[0])
  if (d.method === 'Runtime.consoleAPICalled' && d.params.type === 'error') errors.push(String(d.params.args?.[0]?.value ?? d.params.args?.[0]?.description ?? '').split('\n')[0])
})
const cdp = (method, params = {}) => new Promise((r, reject) => {
  const i = ++id
  const t = setTimeout(() => { waits.delete(i); reject(new Error(`CDP ${method} gave no answer`)) }, 30000)
  waits.set(i, (d) => { clearTimeout(t); r(d.result) })
  ws.send(JSON.stringify({ id: i, method, params }))
})
const ev = async (expr) => (await cdp('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true }))?.result?.value

await cdp('Page.enable')
await cdp('Runtime.enable')
await cdp('Page.navigate', { url: URL0 })
await until('the first load', () => ev(`document.readyState === 'complete'`))
if (KEY) {
  await ev(`localStorage.setItem('obs_key', ${JSON.stringify(KEY)}); true`)
  // a cog of several orgs shows its chooser until a room is chosen (a door answers whoami 200 and still shows it): choose
  // this org's room, by name, as the chooser does (cog.tsx setOrg). One org: /api/cog says no cog and nothing is set.
  await ev(`(async () => {
    const h = { 'x-obs-key': localStorage.getItem('obs_key') }
    const c = await fetch('/api/cog', { headers: h }).then((r) => r.json()).catch(() => ({}))
    const m = (c.orgs || []).filter((x) => x.org === ${JSON.stringify(ORG_NAME)} || x.name === ${JSON.stringify(ORG_NAME)})
    if (m.length === 1) document.cookie = 'astryx_org=' + encodeURIComponent(m[0].org) + '; Path=/; SameSite=Strict'
  })()`)
}

// The outermost elements past the right edge that no ancestor clips (an ancestor that scrolls or hides its overflow
// and itself fits is the element's own business: a code block that scrolls sideways is fine).
const MEASURE = `(() => {
  const vw = document.documentElement.clientWidth
  const over = (r) => r.right > vw + 1 && r.width > 0 && r.height > 0
  // the nearest ancestor that clips el and itself fits: a scroller (auto/scroll: the overflow is reachable) or a cut
  // (hidden/clip: whatever is past it cannot be reached; a control cut off there is a finding, abstractor-1 69173)
  const clipper = (el) => {
    for (let a = el.parentElement; a && a !== document.documentElement; a = a.parentElement) {
      const s = getComputedStyle(a)
      if ((s.overflowX !== 'visible' || s.contain.includes('paint')) && a.getBoundingClientRect().right <= vw + 1)
        return /auto|scroll/.test(s.overflowX) || a.hasAttribute('data-pan') ? 'scroll' : 'cut'   // data-pan: a plane you pan (the floor)
    }
    return null
  }
  const CONTROL = 'button,a[href],input,select,textarea,[role=button],[role=tab]'
  const clipped = (el) => { const c = clipper(el); return c === 'scroll' || (c === 'cut' && !el.matches(CONTROL)) }
  const name = (el) => {
    const c = typeof el.className === 'string' ? el.className.trim().split(/\\s+/).slice(0, 4).join('.') : ''
    const t = (el.innerText || el.getAttribute('aria-label') || '').trim().replace(/\\s+/g, ' ').slice(0, 30)
    return el.tagName.toLowerCase() + (c ? '.' + c : '') + (t ? ' "' + t + '"' : '')
  }
  const out = []
  for (const el of document.body.querySelectorAll('*')) {
    const s = getComputedStyle(el)
    if (s.visibility === 'hidden' || s.display === 'none') continue
    const r = el.getBoundingClientRect()
    if (!over(r) || clipped(el)) continue
    const p = el.parentElement
    if (p && p !== document.body && over(p.getBoundingClientRect()) && !clipped(p)) continue   // its parent is reported
    out.push({ el: name(el), right: Math.round(r.right), w: Math.round(r.width) })
  }
  return { vw, sw: document.documentElement.scrollWidth, out: out.slice(0, 8), n: out.length }
})()`

// the view is drawn when its loading placeholders (ui/kit Skeleton, .ax-skel) are gone and its text stops changing; a
// skeleton holds still too, and was measured as the view (a deadline, never a fixed sleep)
const settle = async () => {
  let last = -1, same = 0
  await until('the view to settle', async () => {
    const n = await ev(`document.querySelectorAll('.ax-skel').length ? Math.random() : document.body.innerText.length + ':' + document.querySelectorAll('*').length`)
    same = n === last ? same + 1 : 0; last = n
    return same >= 5
  }, 30000).catch(() => {})
}

mkdirSync(OUT, { recursive: true })
let bad = 0
const report = []
for (const s of SIZES) {
  await cdp('Emulation.setDeviceMetricsOverride', { width: s.w, height: s.h, deviceScaleFactor: 1, mobile: s.mobile })
  await cdp('Emulation.setTouchEmulationEnabled', { enabled: s.mobile, maxTouchPoints: s.mobile ? 5 : 0 })
  for (const v of VIEWS) {
    errors = []
    // a document of its own per measurement: a fragment-only navigate followed by a reload reloaded "/" before the
    // fragment committed, and the floor was measured under another view's name (abstractor-1 69177/69178)
    // a navigate the browser never answers (a busy host) is that row NOT MEASURED, never the end of the run
    const went = await cdp('Page.navigate', { url: new URL(`/?probe=${v}-${s.w}` + (v === 'floor' ? '#/' : `#/${v}`), URL0).href })
      .then(() => true, () => false)
    if (!went) { bad++; console.log(`NOT MEASURED ${v} ${s.w}: the browser never answered the navigation`); continue }
    await until('the page to load', () => ev(`document.readyState === 'complete'`))
    const lm = LANDMARK[v]
    const want = v === 'floor' ? /^(#\/?)?$/ : new RegExp('^#/' + v + '(/|\\?|$)')
    const drawn = await until(`the ${v} landmark`, async () => want.test(await ev('location.hash')) && await ev(lm.css
      ? `!!document.querySelector(${JSON.stringify(lm.css)})`
      : `document.body.innerText.toLowerCase().includes(${JSON.stringify(lm.text)})`), 45000).catch(() => false)
    if (!drawn) {
      bad++
      const at = await ev(`location.hash`)
      console.log(`NOT MEASURED ${v} ${s.w}: ${want.test(at) ? 'its landmark never appeared' : 'landed at ' + JSON.stringify(at)}`)
      report.push({ view: v, size: s.name, w: s.w, ok: false, measured: false, at })
      continue
    }
    await settle()
    if ((await ev(`matchMedia('(pointer: coarse)').matches`)) !== s.mobile) {
      bad++; console.log(`NOT MEASURED ${v} ${s.w}: the pointer is not a ${s.mobile ? 'touch screen' : 'mouse'}`); continue
    }
    const m = await ev(MEASURE)
    const errs = [...new Set(errors)].slice(0, 4)
    const ok = m && m.sw <= m.vw + 1 && m.n === 0 && !errs.length
    if (!ok) bad++
    const shot = await cdp('Page.captureScreenshot', { format: 'png' })
    const file = join(OUT, `${v}-${s.w}.png`)
    writeFileSync(file, Buffer.from(shot.data, 'base64'))
    report.push({ view: v, size: s.name, w: s.w, ok, errors: errs, ...m })
    console.log(`${ok ? 'fits ' : 'OVER '} ${v.padEnd(8)} ${String(s.w).padStart(4)}  scroll ${m?.sw}/${m?.vw}  ${m?.n ? m.n + ' past the edge' : ''}`)
    for (const o of (ok ? [] : m.out)) console.log(`        ${o.right}px  ${o.el}`)
    for (const e of errs) console.log(`        threw: ${e.slice(0, 200)}`)
  }
}
writeFileSync(join(OUT, 'report.json'), JSON.stringify(report, null, 1))
console.log(`\n${bad ? bad + ' view-widths do not fit' : 'every view fits at every width'}; screenshots in ${OUT}`)
process.exit(bad ? 1 : 0)

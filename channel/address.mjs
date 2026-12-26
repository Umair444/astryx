// The JS seam of nucleus/address.py: `send` asks it before writing a row (seed #37905). Its own module so
// tests/test_send_address.py can EXECUTE the seam, not just grep server.mjs for a call.
// The answer is Python's, read at CALL time: the roster is the agents/ tree (charter.roster()), so a
// charter spawned mid-session is addressable on its next send without restarting this ear. No list here.
// Refused → THROWS, so the MCP handler returns isError and the sender sees it in the same turn.
// Unevaluable (python missing, a timeout, a broken tree) → ALLOW with a note: this sits on every send of
// every agent, and failing closed would mute the whole org at once (secret_guard's rule, a2 #27600).
import { execFile } from 'node:child_process'
import { homePath } from './home.mjs'

const PY = homePath('venv/bin/python')
const ADDR = homePath('nucleus/address.py')

export function checkAddress(to, { py = PY, addr = ADDR } = {}) {
  return new Promise((resolve, reject) => {
    execFile(py, [addr, String(to)], { timeout: 10_000 }, (err, stdout, stderr) => {
      const out = (stdout || '').trim()
      if (!err) return resolve({ ok: true, person: out === 'person',
        note: out === 'off' ? ` · ${to} is switched off: nobody reads this until it is turned on` : '' })
      if (err.code === 2 && out) return reject(new Error(out))
      // unchecked: the channel table is out of reach, so only the one person every org has is known as one (medic 13091)
      resolve({ ok: true, note: ` · address unchecked (${(stderr || err.message).trim().slice(-120)})`, person: to === 'owner' })
    })
  })
}

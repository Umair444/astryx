import { Modal } from '@mantine/core'
import { useEffect, useState } from 'react'
import { ApiError, apiSend } from '../api'
import { chooseOrg, chosenOrg } from '../cog'
import { back, type Back } from '../signInReturn'
import { sheet } from '../ui/kit'

/* SIGN IN AT A PLUGIN'S PUBLISHER (src/astryx/plugins/login.py). The publisher's page is opened in this tab, and sends the
   owner back (signInReturn.ts). Nothing is used until the owner says so here, and it goes to the org in the address they
   came back to, whichever room is open. */
export async function signInAt(id: string): Promise<void> {
  const { page } = await apiSend<{ page: string }>('POST', `/plugins/${id}/oauth/start`, { origin: location.origin })
  location.assign(page)
}
/* What the owner should hear about it, '' when it is over on both sides. */
export const signOutOf = async (id: string) =>
  (await apiSend<{ untold: string }>('POST', `/plugins/${id}/login`, { key: '' })).untold

async function of<T>(b: Back, path: string, body?: unknown): Promise<T> {
  const r = await fetch(`${b.org ? `/o/${b.org}` : ''}/api/plugins${path}`, body === undefined ? { cache: 'no-store' }
    : { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) })
  const j = await r.json().catch(() => ({}))
  if (!r.ok) throw new ApiError(j.error ?? 'That didn’t work. Press Sign in again.', r.status, j)
  return j
}

export const FinishSignIn = ({ onDone }: { onDone: () => void }) => (back ? <Finish back={back} onDone={onDone} /> : null)

function Finish({ back, onDone }: { back: Back; onDone: () => void }) {
  const [open, setOpen] = useState(true)
  const [who, setWho] = useState<{ name: string; signing_in: string | null } | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  useEffect(() => {
    of<{ plugins: { id: string; name: string; signing_in: string | null }[] }>(back, '')
      .then((x) => setWho(x.plugins.find((p) => p.id === back.id) ?? null)).catch((e) => setErr(String(e.message ?? e)))
  }, [back])
  const waits = who?.signing_in
  async function finish() {
    setBusy(true); setErr(null)
    try {
      await of(back, `/${back.id}/oauth/finish`, { landed: back.landed })
      setOpen(false)
      if (back.org && back.org !== chosenOrg()) chooseOrg(back.org)
      else onDone()
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)) } finally { setBusy(false) }
  }
  return (
    <Modal {...sheet} opened={open} title={`Sign in to ${who?.name ?? back.id}`} onClose={() => setOpen(false)}>
      <p className="mt-2 text-[13.5px] leading-relaxed text-ink-dim" aria-live="polite">
        {waits ? <>Finish signing in at <b className="text-ink">{waits}</b>? Your agents will use this account.</>
          : err ? null : who ? 'This sign-in is no longer waiting. Press Sign in again.' : 'One moment…'}
      </p>
      {err && <p className="mt-3 text-[12.5px] text-bad">{err}</p>}
      <button className="ax-action mt-5 h-11 w-full rounded-xl text-[14px] font-medium disabled:opacity-40" disabled={!waits || busy || !!err}
        onClick={() => void finish()}>{busy ? 'Finishing…' : 'Finish'}</button>
    </Modal>
  )
}

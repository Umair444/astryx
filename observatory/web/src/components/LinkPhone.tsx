import { Modal } from '@mantine/core'
import { useEffect, useState } from 'react'
import { apiSend } from '../api'
import { sheet } from '../ui/kit'

/* LINK A PHONE: a `login: qr` plugin says where its sign-in stands and core draws its code (POST /plugins/<id>/sign-in).
   Asked every moment while the sheet is open; closing it needs no word, an unanswered sign-in ends by itself. */
export type SignIn = { state: 'unlinked' | 'waiting' | 'linked' | 'unreachable'; account: string | null; qr: string | null }
export const askSignIn = (id: string, start = false) => apiSend<SignIn>('POST', `/plugins/${id}/sign-in`, { start })
const EVERY = 1500

export default function LinkPhone({ id, app, open, onClose }: { id: string; app: string; open: boolean; onClose: () => void }) {
  return (
    <Modal {...sheet} opened={open} title={`Link your phone to ${app}`} onClose={onClose}>
      <Linking id={id} app={app} onClose={onClose} />
    </Modal>
  )
}

function Linking({ id, app, onClose }: { id: string; app: string; onClose: () => void }) {
  const [s, setS] = useState<SignIn | null>(null)
  const [round, setRound] = useState(0)
  useEffect(() => {
    let live = true
    let timer = 0
    const ask = async (start: boolean) => {
      const got = await askSignIn(id, start).catch((): SignIn => ({ state: 'unreachable', account: null, qr: null }))
      if (!live) return
      setS(got)
      if (got.state === 'waiting' || got.state === 'unreachable') timer = window.setTimeout(() => void ask(false), EVERY)
    }
    setS(null)
    void ask(true)
    return () => { live = false; clearTimeout(timer) }
  }, [id, round])

  const [dot, word] = !s || (s.state === 'waiting' && !s.qr) ? ['bg-warn animate-pulse', 'Getting a code…']
    : s.state === 'waiting' ? ['bg-cyan animate-pulse', 'Waiting for your phone']
    : s.state === 'linked' ? ['bg-good', s.account ? `Linked to the number ending ${s.account}` : 'Linked']
    : s.state === 'unlinked' ? ['bg-ink-mute', 'Nobody scanned it in time']
    : ['bg-warn animate-pulse', `${app} isn't answering. Trying again…`]
  return (
    <>
      <div className={`mx-auto mt-5 grid aspect-square w-full max-w-[300px] place-items-center overflow-hidden rounded-2xl ${s?.qr ? 'bg-white' : 'border border-line bg-ink/[.04]'}`}>
        {s?.qr ? <img src={s.qr} alt={`QR code that links your phone to ${app}`} className="h-full w-full" />
          : s?.state === 'linked' ? (
            <svg width="84" height="84" viewBox="0 0 24 24" fill="none" stroke="var(--t-good)" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="M4 12.5l5 5L20 6.5" /></svg>
          ) : s?.state === 'unlinked' ? (
            <button onClick={() => setRound((n) => n + 1)} className="ax-action h-11 rounded-xl px-5 text-[14px] font-medium">Show a new code</button>
          ) : <span className="h-8 w-8 animate-spin rounded-full border-2 border-line border-t-ink-dim" aria-hidden />}
      </div>
      <p className="mt-4 flex items-center justify-center gap-2 text-[13px] text-ink-dim" aria-live="polite">
        <span className={`h-2 w-2 rounded-full ${dot}`} aria-hidden />{word}
      </p>
      {s?.state === 'linked' ? (
        <>
          <p className="mt-1.5 text-center text-[12.5px] text-ink-mute">Older messages keep arriving in the background.</p>
          <button onClick={onClose} className="ax-action mt-5 h-11 w-full rounded-xl text-[14px] font-medium">Done</button>
        </>
      ) : (
        <ol className="mt-5 space-y-2.5 border-t border-line pt-5 text-[13.5px] text-ink">
          {[`Open ${app} on your phone`, 'Go to Settings, then Linked devices', 'Tap Link a device and point it at this code'].map((step, i) => (
            <li key={step} className="flex items-center gap-3">
              <span className="grid h-6 w-6 shrink-0 place-items-center rounded-full border border-line text-[12px] tabular-nums text-ink-dim">{i + 1}</span>{step}
            </li>
          ))}
        </ol>
      )}
    </>
  )
}

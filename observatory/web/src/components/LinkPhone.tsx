import { Modal } from '@mantine/core'
import { useEffect, useState } from 'react'
import { obsKey } from '../api'
import { sheet } from '../ui/kit'
import { lastCode, QrCode } from '../ui/qr'

/* LINK A PHONE: a sign-in's QR code, streamed while it is scanned (observatory/api/pairing.py). It is asked for when the
   sheet opens and ended when it closes. The code rotates; the picture follows. */
type Phase = 'starting' | 'waiting' | 'linking' | 'linked' | 'ended'
const WORD: Record<Phase, string> = {
  starting: 'Getting a code…', waiting: 'Waiting for your phone', linking: 'Phone found. Linking…', linked: 'Linked', ended: 'Not linked yet',
}
const DOT: Record<Phase, string> = {
  starting: 'bg-warn animate-pulse', waiting: 'bg-cyan animate-pulse', linking: 'bg-warn animate-pulse', linked: 'bg-good', ended: 'bg-ink-mute',
}

export default function LinkPhone({ app, path, open, onClose }: { app: string; path: string; open: boolean; onClose: () => void }) {
  return (
    <Modal {...sheet} opened={open} title={`Link your phone to ${app}`} onClose={onClose}>
      <Pairing app={app} path={path} onClose={onClose} />
    </Modal>
  )
}

function Pairing({ app, path, onClose }: { app: string; path: string; onClose: () => void }) {
  const [phase, setPhase] = useState<Phase>('starting')
  const [code, setCode] = useState<boolean[][] | null>(null)
  const [why, setWhy] = useState('')
  const [go, setGo] = useState(0)

  useEffect(() => {
    const ctl = new AbortController()
    setPhase('starting'); setCode(null); setWhy('')
    void (async () => {
      try {
        // a fetch, never an EventSource: the owner key rides a header, not the URL
        const ask = () => fetch(`/api${path}`, { method: 'POST', headers: { 'x-obs-key': obsKey() }, signal: ctl.signal })
        let r = await ask()
        for (let i = 0; i < 8 && r.status === 409; i++) { await new Promise((f) => setTimeout(f, 1000)); r = await ask() }   // the last code is still closing
        if (!r.ok) { const j = await r.json().catch(() => ({})); setWhy(j.error ?? `It refused (${r.status}).`); setPhase('ended'); return }
        const rd = r.body!.getReader(), dec = new TextDecoder()
        let text = ''
        for (;;) {
          const { done, value } = await rd.read()
          if (done) break
          text += dec.decode(value, { stream: true })
          const now = lastCode(text)
          if (!now) continue
          const after = text.slice(Math.max(...['█', '▀', '▄'].map((c) => text.lastIndexOf(c))) + 1).trim()
          setCode(now)
          setPhase(after && !/scan/i.test(after) ? 'linking' : 'waiting')   // words after a code that aren't the next one's title
        }
        const said = text.trim().split('\n').at(-1) ?? ''
        setPhase(said === 'Linked.' ? 'linked' : 'ended'); setWhy(said === 'Linked.' ? '' : said)
      } catch (e) { if ((e as Error).name !== 'AbortError') { setWhy('The connection dropped.'); setPhase('ended') } }
    })()
    return () => ctl.abort()
  }, [path, go])

  const done = phase === 'linked' || phase === 'ended'
  return (
    <>
      <div className={`mx-auto mt-5 grid aspect-square w-full max-w-[300px] place-items-center rounded-2xl ${code && !done ? 'bg-white p-3 text-black' : 'border border-line bg-ink/[.04]'}`}>
        {code && !done ? <div className={`h-full w-full transition-opacity ${phase === 'linking' ? 'opacity-20' : ''}`}><QrCode dark={code} label={`QR code that links your phone to ${app}`} /></div>
          : phase === 'linked' ? (
            <svg width="84" height="84" viewBox="0 0 24 24" fill="none" stroke="var(--t-good)" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden><path d="M4 12.5l5 5L20 6.5" /></svg>
          ) : phase === 'ended' ? (
            <button onClick={() => setGo((n) => n + 1)} className="ax-action h-11 rounded-xl px-5 text-[14px] font-medium">Show a new code</button>
          ) : <span className="h-8 w-8 animate-spin rounded-full border-2 border-line border-t-ink-dim" aria-hidden />}
      </div>
      <p className="mt-4 flex items-center justify-center gap-2 text-[13px] text-ink-dim" aria-live="polite">
        <span className={`h-2 w-2 rounded-full ${DOT[phase]}`} aria-hidden />{WORD[phase]}
      </p>
      {why && <p className="mt-1.5 text-center text-[12.5px] text-ink-mute">{why}</p>}
      {phase === 'linked' ? (
        <button onClick={onClose} className="ax-action mt-5 h-11 w-full rounded-xl text-[14px] font-medium">Done</button>
      ) : (
        <ol className="mt-5 space-y-2.5 border-t border-line pt-5 text-[13.5px] text-ink">
          {[`Open ${app} on your phone`, 'Go to Settings, then Linked devices', 'Tap Link a device and point it at this code'].map((s, i) => (
            <li key={s} className="flex items-center gap-3">
              <span className="grid h-6 w-6 shrink-0 place-items-center rounded-full border border-line text-[12px] tabular-nums text-ink-dim">{i + 1}</span>{s}
            </li>
          ))}
        </ol>
      )}
    </>
  )
}

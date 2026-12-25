import { useEffect, useRef, useState } from 'react'
import { obsKey } from '../api'

/* LINK A PHONE: a sign-in's QR code, streamed as text while it is scanned (observatory/api/pairing.py). The code rotates,
   so only the newest one shows; words that follow the last code are the outcome. */
const isCode = (b: string) => /[█▀▄]/.test(b)

export default function PairQr({ path, onDone }: { path: string; onDone: () => void }) {
  const [code, setCode] = useState<string | null>(null)
  const [said, setSaid] = useState('')
  const [err, setErr] = useState<string | null>(null)
  const ctl = useRef<AbortController | null>(null)
  useEffect(() => () => ctl.current?.abort(), [])

  async function pair() {
    setErr(null); setSaid(''); setCode('')
    ctl.current = new AbortController()
    try {
      // a fetch, never an EventSource: the owner key rides a header, not the URL
      const r = await fetch(`/api${path}`, { method: 'POST', headers: { 'x-obs-key': obsKey() }, signal: ctl.current.signal })
      if (!r.ok) { const j = await r.json().catch(() => ({})); setErr(j.error ?? `pairing refused (${r.status})`); setCode(null); return }
      const rd = r.body!.getReader()
      const dec = new TextDecoder()
      let buf = ''
      for (;;) {
        const { done, value } = await rd.read()
        if (done) break
        buf += dec.decode(value, { stream: true })
        setCode(buf.split(/\n\s*\n/).filter(isCode).at(-1) ?? '')
      }
      const last = buf.trim().split(/\n\s*\n/).at(-1) ?? ''
      setSaid(isCode(last) ? '' : last.slice(-300)); setCode(null)
      onDone()
    } catch (e) { if ((e as Error).name !== 'AbortError') { setErr((e as Error).message); setCode(null) } }
  }

  return (
    <div className="mt-2">
      {code === null ? (
        <>
          <ol className="list-decimal pl-5 text-[12px] text-ink-dim space-y-0.5">
            <li>On your phone, open the app’s settings, then Linked devices.</li>
            <li>Tap Link a device and scan the code that appears here.</li>
          </ol>
          <button onClick={pair} className="ax-action mt-2 rounded-lg px-3 py-1.5 text-[12.5px]">Show the QR code</button>
        </>
      ) : (
        <pre aria-label="Pairing code" className="mt-2 mx-auto w-fit rounded-lg bg-white text-black p-2 text-[6px] leading-[6px] font-mono overflow-hidden">{code || 'Starting…'}</pre>
      )}
      {said && <div role="status" className="mt-1.5 text-[12px] text-ink-dim whitespace-pre-line">{said}</div>}
      {err && <div className="mt-1.5 text-[12px] text-bad">{err}</div>}
    </div>
  )
}

import { useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { displayName } from '../api'
import { stopAgent, stoppable, useBody } from '../bodies'

/* THE EXIT (owner 11-30: "a cross on hover on floor and everywhere else where agent avatar is"): every face of an agent
   with a running body shows a small × on hover, the owner's alone (bodies.ts reads nothing for anyone else). One click
   asks once, beside the face, never a modal: "Stop Canopus? Its mail waits until you start it." The stop holds until the
   owner starts it again (Agents → its body). */
export default function StopFace({ name, size, children }: { name: string; size: number; children: ReactNode }) {
  const b = useBody(name)
  const at = useRef<HTMLSpanElement>(null)
  const [ask, setAsk] = useState<null | 'ask' | 'stopping' | { err: string }>(null)
  if (size < 24 || !stoppable(name, b)) return <>{children}</>
  const r = ask ? at.current?.getBoundingClientRect() : undefined
  const who = displayName(name)
  async function go() {
    setAsk('stopping')
    try { await stopAgent(name); setAsk(null) } catch (e) { setAsk({ err: String((e as Error).message) }) }
  }
  const halt = (e: React.SyntheticEvent) => { e.stopPropagation(); e.preventDefault() }
  return (
    <span ref={at} className="ax-stopface relative inline-grid shrink-0" onAuxClick={(e) => { if ((e.target as HTMLElement).closest('.ax-stopface-x')) halt(e) }}>
      {children}
      {/* a span with a button's role: a face often sits inside a button, and a button may not hold one */}
      <span role="button" tabIndex={0} className="ax-stopface-x" aria-label={`Stop ${who}`} title={`Stop ${who}`}
        onClick={(e) => { halt(e); setAsk('ask') }} onPointerDown={(e) => e.stopPropagation()}
        onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { halt(e); setAsk('ask') } }}>
        <svg viewBox="0 0 10 10" aria-hidden><path d="M2.5 2.5l5 5M7.5 2.5l-5 5" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>
      </span>
      {ask && r && createPortal(
        <div className="ax-stopask" role="dialog" aria-label={`Stop ${who}?`} onClick={halt} onPointerDown={(e) => e.stopPropagation()}
          onKeyDown={(e) => { e.stopPropagation(); if (e.key === 'Escape') setAsk(null) }}
          style={{ left: Math.min(r.left, window.innerWidth - 292), top: r.bottom + 8 > window.innerHeight - 120 ? r.top - 96 : r.bottom + 8 }}>
          <div className="text-[13px] text-ink"><span className="font-medium">Stop {who}?</span> <span className="text-ink-dim">Its mail waits until you start it.</span></div>
          {typeof ask === 'object' && <div className="mt-1 text-[12px] text-bad">{ask.err}</div>}
          <div className="mt-2.5 flex justify-end gap-1.5">
            <button className="ax-ask-btn" autoFocus onClick={() => setAsk(null)}>Cancel</button>
            <button className="ax-ask-btn is-go" disabled={ask === 'stopping'} onClick={() => void go()}>{ask === 'stopping' ? 'Stopping…' : 'Stop'}</button>
          </div>
        </div>, document.body)}
    </span>
  )
}

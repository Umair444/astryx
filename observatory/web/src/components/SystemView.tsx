import { useEffect, useRef, useState } from 'react'
import MonitorView from './MonitorView'
import SqlView from './SqlView'
import { PHONE_SHELL } from '../ui/shell'

/* One tab, stacked: live system stats on top, the SQL workbench below.
   The split drags to resize, and either half can be hidden entirely. */
export default function SystemView() {
  const ref = useRef<HTMLDivElement>(null)
  // the monitor half opens tall enough for its header and vitals (a new key: the old 320px default
  // predates the header and would crop it)
  const [topH, setTopH] = useState(() => +(localStorage.getItem('sys_monH') || Math.round(window.innerHeight * 0.62)))
  // a phone opens on the vitals alone: the workbench is a desk tool, and docked open it took the bottom half of the
  // screen; a choice the reader made (stored) wins either way
  const [sqlHidden, setSqlHidden] = useState(() => {
    const kept = localStorage.getItem('sys_sqlHidden')
    return kept === null ? matchMedia(PHONE_SHELL).matches : kept === '1'
  })
  // stored on a tap only: a default written back would read as the reader's choice on every later visit
  const foldSql = (v: boolean) => { setSqlHidden(v); localStorage.setItem('sys_sqlHidden', v ? '1' : '0') }
  const [monHidden, setMonHidden] = useState(() => localStorage.getItem('sys_monHidden') === '1')
  useEffect(() => { localStorage.setItem('sys_monH', String(topH)) }, [topH])
  useEffect(() => { localStorage.setItem('sys_monHidden', monHidden ? '1' : '0') }, [monHidden])
  // a host of several companies has no SQL console (api/main.py _SQL_OFF): the monitor alone, full height
  // null until the server has said: the console mounts only once it is known to be on (it asked on its own and threw
  // an uncaught 403 on a cog, before this answer came back)
  const [sqlOff, setSqlOff] = useState<boolean | null>(null)
  useEffect(() => {
    fetch('/api/db/databases').then(async (r) => {
      setSqlOff(r.status === 403 && !!(await r.json().catch(() => ({})))?.sql_off)
    }).catch(() => setSqlOff(false))
  }, [])
  if (sqlOff) return <div className="h-full"><MonitorView /></div>

  // pointer events, so a finger drags the split too (mouse events alone left a touch screen with a fixed split)
  function startDrag(e: React.PointerEvent) {
    if ((e.target as HTMLElement).closest('button')) return
    e.preventDefault()
    const y0 = e.clientY
    const h0 = topH
    const box = ref.current?.getBoundingClientRect()
    const move = (m: PointerEvent) => {
      const max = (box ? box.height : 800) - 140
      setTopH(Math.max(140, Math.min(max, h0 + (m.clientY - y0))))
    }
    const up = () => {
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
      window.removeEventListener('pointercancel', up)
      document.body.style.cursor = ''
    }
    document.body.style.cursor = 'row-resize'
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
    window.addEventListener('pointercancel', up)
  }

  return (
    <div ref={ref} className="h-full flex flex-col">
      {monHidden ? (
        <button
          onClick={() => setMonHidden(false)}
          className="shrink-0 h-8 border-b border-line text-[10.5px] uppercase tracking-[0.2em] text-ink-mute hover:text-ink hover:bg-deck-3/40 transition-colors"
        >
          ▾ show the monitor
        </button>
      ) : (
        <div className="min-h-0" style={sqlHidden ? { flex: 1 } : { height: topH }}>
          <MonitorView />
        </div>
      )}

      {!monHidden && !sqlHidden && (
        <div
          onPointerDown={startDrag}
          className="group relative h-7 pointer-coarse:h-10 touch-none shrink-0 cursor-row-resize flex items-center justify-center border-y border-line bg-deck-2/70 backdrop-blur hover:bg-deck-3/60 transition-colors"
          title="drag to resize"
        >
          <span className="w-10 h-1 rounded-full bg-line-2 group-hover:bg-cyan/60 transition-colors" />
          <span className="absolute left-4 text-[10.5px] uppercase tracking-[0.18em] text-ink-mute">SQL workbench</span>
          <div className="absolute right-2 flex gap-1">
            <button onClick={() => setMonHidden(true)} title="hide monitor" aria-label="hide the monitor" className="w-8 h-7 pointer-coarse:w-10 pointer-coarse:h-10 grid place-items-center text-[11px] text-ink-mute hover:text-ink">
              ▲
            </button>
            <button onClick={() => foldSql(true)} title="hide SQL workbench" aria-label="hide the SQL workbench" className="w-8 h-7 pointer-coarse:w-10 pointer-coarse:h-10 grid place-items-center text-[11px] text-ink-mute hover:text-ink">
              ▼
            </button>
          </div>
        </div>
      )}

      {sqlHidden ? (
        <button
          onClick={() => foldSql(false)}
          className="shrink-0 h-8 pointer-coarse:h-11 border-t border-line text-[10.5px] uppercase tracking-[0.2em] text-ink-mute hover:text-ink hover:bg-deck-3/40 transition-colors max-[62em]:text-left max-[62em]:pl-4"
        >
          ▴ show the SQL workbench
        </button>
      ) : (
        // below the shell breakpoint (62em = ui/shell.ts SHELL_PX; a class can't interpolate it) the Ask Vega pill floats over the bottom right: the workbench's Run row sits above it
        <div className="flex-1 min-h-0 bg-deck-2/60 backdrop-blur-xl max-[62em]:pb-16">
          {sqlOff === false && <SqlView />}
        </div>
      )}
    </div>
  )
}

import { useEffect, useState } from 'react'
import { Button, Select, TextInput } from '@mantine/core'
import { displayName } from '../api'
import { loadOptions, setBody, startAgent, stopAgent, useBody, type Options } from '../bodies'

/* AN AGENT'S BODY (owner 11-30: "making them residents/standalone and if standalone how much time"), in its profile.
   A RESIDENT lives in its home and never sleeps (keep forever); a STANDALONE is its charter on a harness the owner
   picks, woken by its mail and kept warm for a while after each turn. Every change goes through scripts/arun_move.py
   (observatory/api/bodies.py), the same tool the terminal uses; what it said comes back as the line under the form. */

const KEEPS: { label: string; value: string }[] = [
  { label: 'Runtime default', value: 'default' }, { label: 'After each turn', value: 'turn' }, { label: '5 min', value: '300' }, { label: '15 min', value: '900' },
  { label: '1 hour', value: '3600' }, { label: '1 day', value: '86400' },
]
const keepLabel = (k?: string | null) =>
  k === 'forever' ? 'always on' : k === 'turn' ? 'sleeps after each turn' : k === 'default' || !k ? 'the runtime’s window'
    : `warm ${KEEPS.find((x) => x.value === k)?.label ?? `${k} s`} after a turn`

export default function BodySection({ name }: { name: string }) {
  const b = useBody(name)
  const [opts, setOpts] = useState<Options | null>(null)
  const [mode, setMode] = useState<'resident' | 'standalone'>('resident')
  const [keep, setKeep] = useState('900')
  const [harness, setHarness] = useState<string | null>(null)
  const [model, setModel] = useState('')
  const [credential, setCredential] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [note, setNote] = useState<{ text: string; bad?: boolean } | null>(null)
  useEffect(() => { loadOptions().then(setOpts).catch(() => setOpts({ harnesses: [], credentials: [] })) }, [])
  useEffect(() => {
    if (!b) return
    setMode(b.mode)
    if (b.mode === 'standalone') { setKeep(b.keep ?? '900'); setHarness(b.harness ?? null); setModel(b.model ?? ''); setCredential(b.credential ?? null) }
  }, [b?.mode, b?.keep, b?.harness, b?.model, b?.credential]) // eslint-disable-line react-hooks/exhaustive-deps
  if (!b) return null

  const h = opts?.harnesses.find((x) => x.name === harness)
  // only keys this harness's gateway speaks; a harness with its vendor's own login may also run with none
  const keys = (opts?.credentials ?? []).filter((c) => h?.credential_kind && c.kind === h.credential_kind)
  const keyData = [...(h?.login ? [{ value: '', label: `${h.login} login (no key)` }] : []),
    ...keys.map((c) => ({ value: c.name, label: `${c.name} · ${c.host ?? c.kind}${c.fallback.length ? ` → ${c.fallback.join(' → ')}` : ''}` }))]
  const changed = mode !== b.mode || (mode === 'standalone' && (keep !== (b.keep ?? '') || harness !== (b.harness ?? null)
    || model !== (b.model ?? '') || (credential ?? '') !== (b.credential ?? '')))
  const ready = mode === 'resident' || (!!harness && !!model.trim() && (credential !== null || !!h?.login))

  async function run(what: string, f: () => Promise<unknown>) {
    setBusy(what); setNote(null)
    try { const r = await f() as { said?: string }; setNote({ text: r?.said || 'Done' }) } catch (e) { setNote({ text: String((e as Error).message), bad: true }) }
    setBusy(null)
  }
  const apply = () => run('apply', () => setBody(name, mode === 'resident' ? { mode } : { mode, keep, harness: harness!, model: model.trim(), ...(credential ? { credential } : {}) }))
  const state = b.stopped ? 'stopped' : b.deaf ? 'not hearing its mail' : b.live ? 'running' : 'asleep'

  return (
    <div className="border border-line rounded-lg bg-deck px-3 py-3">
      <div className="flex items-center gap-2">
        <span className="text-[11px] uppercase tracking-[0.15em] text-ink-mute">Body</span>
        <span className={`text-[12px] ${b.stopped || b.deaf ? 'text-warn' : 'text-ink-dim'}`}>
          {b.mode === 'resident' ? 'Resident' : 'Standalone'} on {b.where === 'arun' ? 'arun' : 'tmux'} · {state}
          {b.mode === 'standalone' && <> · {keepLabel(b.keep)}</>}
        </span>
        <span className="ml-auto">
          {b.stopped
            ? <Button size="xs" variant="light" loading={busy === 'start'} onClick={() => run('start', () => startAgent(name))}>Start</Button>
            : name !== 'seed' && <Button size="xs" variant="subtle" color="red" loading={busy === 'stop'} onClick={() => run('stop', () => stopAgent(name))}>Stop</Button>}
        </span>
      </div>
      <div className="mt-3 inline-flex rounded-lg border border-line p-0.5" role="radiogroup" aria-label={`${displayName(name)}'s body`}>
        {(['resident', 'standalone'] as const).map((m) => (
          <button key={m} role="radio" aria-checked={mode === m} onClick={() => setMode(m)}
            className={`px-3 h-7 rounded-md text-[12.5px] ${mode === m ? 'bg-panel text-ink shadow-[0_0_0_1px_var(--t-line2)]' : 'text-ink-mute hover:text-ink-dim'}`}>
            {m === 'resident' ? 'Resident' : 'Standalone'}
          </button>
        ))}
      </div>
      <p className="mt-2 text-[12px] text-ink-mute leading-relaxed">
        {mode === 'resident'
          ? 'Lives in its home with all of the org’s tools, and is always on. Its conversation carries over.'
          : 'Its charter runs on the harness you pick. It wakes for its mail and sleeps once it has been idle this long.'}
      </p>
      {mode === 'standalone' && (
        <div className="mt-3 flex flex-col gap-2.5">
          <div className="flex flex-wrap gap-1.5" role="radiogroup" aria-label="Keep warm">
            {KEEPS.map((k) => (
              <button key={k.value} role="radio" aria-checked={keep === k.value} onClick={() => setKeep(k.value)}
                className={`px-2.5 h-7 rounded-full border text-[12px] ${keep === k.value ? 'border-cyan/60 text-ink bg-cyan/10' : 'border-line text-ink-dim hover:text-ink'}`}>
                {k.label}
              </button>
            ))}
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
            <Select size="xs" label="Harness" placeholder="Pick one" value={harness} onChange={(v) => { setHarness(v); setCredential(null) }}
              data={(opts?.harnesses ?? []).map((x) => x.name)} allowDeselect={false} />
            <TextInput size="xs" label="Model" placeholder="e.g. gpt-5.4-mini" value={model} onChange={(e) => setModel(e.currentTarget.value)} />
            <Select size="xs" label="Key" placeholder={h ? (keyData.length ? 'Pick one' : 'No key fits this harness') : 'Pick a harness'}
              value={credential} onChange={setCredential} data={keyData} disabled={!h || !keyData.length} allowDeselect={false} />
          </div>
        </div>
      )}
      {(changed || note) && (
        <div className="mt-3 flex items-center gap-2">
          {note && <span className={`text-[12px] ${note.bad ? 'text-bad' : 'text-ink-dim'} min-w-0 truncate`} title={note.text}>{note.text}</span>}
          {changed && <Button size="xs" className="ml-auto" disabled={!ready} loading={busy === 'apply'} onClick={() => void apply()}>
            {mode !== b.mode ? `Make ${mode}` : 'Save'}
          </Button>}
        </div>
      )}
    </div>
  )
}

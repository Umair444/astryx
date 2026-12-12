import { useEffect, useRef, useState } from 'react'
import { api, apiSend } from '../../api'

/* A PLUGIN'S CARD in a message (docs/design/plugins.md §8b; MCP Apps, stable 2026-01-26). The page is the plugin's,
   pinned: the server serves it only while the plugin still serves the same bytes under the same pin, with core's CSP
   as the first child of its <head> (no network at all). It is drawn from srcdoc with the server's sandbox
   ("allow-scripts", never allow-same-origin): an opaque origin, no cookie, no storage, no session, no parent DOM. Its
   only way out is postMessage, answered here as an MCP Apps host:
     ui/initialize                  → who we are; then, once it says initialized, the call's input and its result
     ui/notifications/size-changed  → its height (bounded)
     tools/call                     → its own plugin's app-visible tools, as the viewer (POST …/call); an effect waits
                                      for the owner on core's own card, outside this frame
     anything else (ui/message, ui/open-link, …) → refused */
type Card = { plugin: string; tool: string; html: string; sandbox: string; args: Record<string, unknown>; result: unknown }

export default function CardEmbed({ cardKey }: { cardKey: string }) {
  const [card, setCard] = useState<Card | null>(null)
  const [err, setErr] = useState('')
  const [height, setHeight] = useState(220)
  const frame = useRef<HTMLIFrameElement>(null)

  useEffect(() => {
    let live = true
    api<Card>(`/plugins/cards/${encodeURIComponent(cardKey)}`).then((c) => { if (live) setCard(c) })
      .catch((e) => { if (live) setErr(String((e as Error).message ?? e)) })
    return () => { live = false }
  }, [cardKey])

  useEffect(() => {
    if (!card) return
    const send = (m: object) => frame.current?.contentWindow?.postMessage({ jsonrpc: '2.0', ...m }, '*')
    const onMessage = (ev: MessageEvent) => {
      if (ev.source !== frame.current?.contentWindow) return          // only this card's own frame
      const m = ev.data
      if (!m || m.jsonrpc !== '2.0' || typeof m.method !== 'string') return
      if (m.method === 'ui/initialize' && m.id !== undefined) {
        send({ id: m.id, result: { protocolVersion: '2026-01-26', hostInfo: { name: 'astryx', version: '1' },
          hostCapabilities: {}, hostContext: { displayMode: 'inline', toolInfo: { tool: { name: card.tool } } } } })
      } else if (m.method === 'ui/notifications/initialized') {
        send({ method: 'ui/notifications/tool-input', params: { arguments: card.args } })
        send({ method: 'ui/notifications/tool-result', params: card.result })
      } else if (m.method === 'ui/notifications/size-changed') {
        const h = Number(m.params?.height)
        if (Number.isFinite(h)) setHeight(Math.max(80, Math.min(900, Math.round(h))))
      } else if (m.method === 'tools/call' && m.id !== undefined) {
        // the card's own plugin's tools, as the person viewing it; anything but a read waits for the owner, outside
        apiSend<{ result: unknown }>('POST', `/plugins/cards/${encodeURIComponent(cardKey)}/call`,
          { name: String(m.params?.name ?? ''), arguments: m.params?.arguments ?? {} })
          .then((r) => send({ id: m.id, result: r.result }))
          .catch((e) => send({ id: m.id, error: { code: -32000, message: String((e as Error).message ?? e) } }))
      } else if (m.id !== undefined) {
        send({ id: m.id, error: { code: -32000, message: 'a card shows and calls its own tools; nothing more here' } })
      }
    }
    window.addEventListener('message', onMessage)
    return () => window.removeEventListener('message', onMessage)
  }, [card, cardKey])

  if (err) return <p className="my-2 text-[12.5px] text-ink-mute">A card from a plugin isn't shown ({err.replace(/^.*?: /, '')}).</p>
  if (!card) return <div className="my-2 h-[120px] max-w-[520px] rounded-xl border border-line animate-pulse" />
  return (
    <div className="my-2 max-w-[520px] overflow-hidden rounded-xl border border-line">
      <iframe ref={frame} title={`${card.plugin} · ${card.tool}`} srcDoc={card.html} sandbox="allow-scripts"
        referrerPolicy="no-referrer" className="block w-full bg-white" style={{ height }} />
      <p className="px-3 py-1.5 text-[11.5px] text-ink-mute border-t border-line">From the plugin {card.plugin}: its own page, shown as it was accepted</p>
    </div>
  )
}

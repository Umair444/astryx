/* A QR code printed for a terminal (two modules a character: █ ▀ ▄ and space), read back into its modules and drawn as a
   picture. Terminals print light on dark, so which character is "dark" depends on the tool: the corner of a code is its
   quiet zone, always light, and settles it. */
const HALVES: Record<string, [boolean, boolean]> = { '█': [true, true], '▀': [true, false], '▄': [false, true], ' ': [false, false] }

/** The newest COMPLETE code in `text` as dark modules, or null. */
export function lastCode(text: string): boolean[][] | null {
  const runs: string[][] = [[]]
  for (const l of text.split('\n')) {
    if (/^[█▀▄ ]*[█▀▄][█▀▄ ]*$/.test(l)) runs.at(-1)!.push(l)
    else if (runs.at(-1)!.length) runs.push([])
  }
  for (const rows of runs.reverse()) {
    const n = rows[0]?.length ?? 0
    if (n < 21 || rows.length * 2 < n || rows.some((r) => r.length !== n)) continue   // still arriving, or not a code
    const ink = rows.flatMap((r) => [0, 1].map((half) => [...r].map((c) => HALVES[c][half]))).slice(0, n)
    const light = ink[0][0]
    return ink.map((r) => r.map((m) => m !== light))
  }
  return null
}

export function QrCode({ dark, label }: { dark: boolean[][]; label: string }) {
  const d = dark.flatMap((r, y) => r.map((on, x) => (on ? `M${x} ${y}h1v1h-1z` : ''))).join('')
  return (
    <svg role="img" aria-label={label} viewBox={`0 0 ${dark[0].length} ${dark.length}`} shapeRendering="crispEdges" className="block h-full w-full">
      <path d={d} fill="currentColor" />
    </svg>
  )
}

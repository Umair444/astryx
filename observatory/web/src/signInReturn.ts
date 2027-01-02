/* The owner coming back from a plugin's publisher: /o/<org>/?plugin_signin=<plugin>&code=… (src/astryx/plugins/login.py).
   Read once, as the app loads (main.tsx, before anything routes), and cleared from the address bar, so no code stays in
   the history. components/PluginSignIn.tsx asks the owner before anything is done with it. */
export type Back = { id: string; org: string | null; landed: string }
function read(): Back | null {
  const at = new URL(location.href)
  const id = at.searchParams.get('plugin_signin')
  if (!id) return null
  history.replaceState(null, '', `${at.pathname}#/plugins`)
  return { id, org: at.pathname.match(/^\/o\/([^/]+)\//)?.[1] ?? null, landed: at.href }
}
export const back = read()

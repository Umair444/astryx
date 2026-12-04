"""astryx · plugins: the channel plugin framework (ui-review/2026-12-04/PLUGINS-PLAN.md).

  manifest   the astryx-plugin.json schema and its validator (pure)
  store      a company's installed plugins: <estate>/plugins/installed.json (what the channel table reads) and each
             install's secrets (<estate>/plugins/<id>/secrets.json, 0600)

A plugin only talks to its platform. Routing, identity, the door, progress, polls, media and receipts stay in core
(bridges/plugin_host.py, the astryx-channels service)."""

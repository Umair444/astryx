"""astryx · plugins: everything is an MCP (docs/design/plugins.md).

  manifest  the astryx-plugin.json schema and its validator (pure)
  decide    the decisions: plan, pin, classes, admit, render, due, light (pure)
  gateway   the one door every plugin tool call passes (the effect edge)
  sense     an API the org serves, answered by a plugin's tool
  catalog   signed indexes of plugins, and safe package extraction
  store     a company's installed plugins, on disk
  runtime   where a plugin's code lives and how it starts"""

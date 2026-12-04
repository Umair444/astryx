"""Which owner-addressed rows a BRIDGE delivers: one predicate, so a surface that marks rows read on sight (the
observatory's thread pane, /api/thread/read) never pre-empts a bridge's delivery (a4 #57418).

Over rows with to_agent='owner' AND to_org='local' AND status='pending', a bridge owns the row when:
  - thread is NULL or ''        the HOME channel's lane (bridges/plugin_host.py): the un-threaded owner doorbell, when
                                the owner made a plugin channel home (core/channels.HOME); with none, the web chat's
  - thread LIKE 't-%'           the same: the wire's auto-minted thread IS the "reach the owner" path
  - a CHANNEL's thread whose bridge delivers the owner's rows (core/channels.py: wa:/tg:/dc:/cv:, and any added there)
  - thread LIKE 'tier-%', or delivery carries a release   plan-9139 releases, delivered by the stamped bridge
  - thread LIKE 'ear-%'         ear.py's own sheet marks them (observatory:ear)
Every other named thread (thread 'owner', a proposals thread, obs:*) has no bridge: whatsapp.deliver skips it and
leaves it pending for the observatory. Dependency-free on purpose (core/channels.py is itself pure): the observatory
imports it without the bridges' runtime. A new CHANNEL is covered by its row there; a bridge that starts serving some
other owner thread shape adds it HERE, or the pane marks its rows read first.
"""

from astryx.core.channels import HOME, thread_like_sql  # noqa: E402  the one channel table: every channel's thread

DOORBELL_SQL = "(thread IS NULL OR thread = '' OR thread LIKE 't-%')"     # an owner row that names no conversation
OWNER_ROW_BRIDGED_SQL = (
    "(" + (DOORBELL_SQL + " OR " if HOME else "") + thread_like_sql("thread") + " "
    "OR thread LIKE 'tier-%' OR thread LIKE 'ear-%' OR delivery->'release' IS NOT NULL)"
)

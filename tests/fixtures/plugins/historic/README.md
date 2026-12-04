# The historic channels, as plugins (tests only)

WhatsApp, Telegram and Discord were astryx's own bridges until channel plugins replaced them. These three manifests are
those channels shaped exactly as their rows in `core/channels.py` were (prefixes, group and DM patterns, markup, link),
installed and disabled. An oracle that tests generic logic on wa:/tg:/dc: shapes points `ASTRYX_PLUGINS_DIR` here before
it imports anything, so the channel table holds the same rows it did, and a plugin of that name restores them exactly.

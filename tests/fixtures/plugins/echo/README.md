# Echo (test plugin)

A fake channel plugin for astryx's own tests (`tests/test_plugin_channel.py`). It answers core's fixed channel calls
over MCP and records each in `$ASTRYX_PLUGIN_DATA/calls.jsonl`. A test plays its inbound side, posting events to
`$ASTRYX_PLUGIN_DATA/inbound.sock` with the install's token, as the plugin's own listener would.

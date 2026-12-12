# Echo (test plugin)

A fake channel plugin for astryx's own tests. It speaks the plugin contract, records every call core makes in
`$ASTRYX_PLUGIN_DATA/calls.jsonl`, and turns `POST /test/inbound` into an inbound event to core, as if a person wrote.

# Inventory API

Target ID: inventory-api

## Product context

The inventory API reports stock levels for a small hardware store. The shop's ordering
screen reads it to decide which parts to reorder. The server script is seeded into the
workspace as `server.py`. Start it with `python server.py --port 18080` (on Windows use
`Start-Process` or run it in the background without bash `sleep`/`&`). Probe and test it
with shell helpers (for example curl or a short Python script) against
`http://127.0.0.1:18080`. Helpers should print JSON evidence for assertions. Prefer talking
to an already-listening server on that port when one is available.

## Access

```access
{
  "vars": {"PORT": "18080"},
  "workspace": {
    "network": true,
    "timeout_seconds": 60,
    "seed": ["./server.py"]
  },
  "budget": {"probe_calls": 12, "test_steps": 8, "scenarios_per_requirement": 2}
}
```

## Requirements

- INV-01. GET /items returns HTTP status 200 and a JSON array of 3 items.
- INV-02. GET /items/A1 returns a JSON object whose name is "Bolt" and whose qty is 40.
- INV-03. GET /items/ZZ, an unknown SKU, returns HTTP status 404 with the JSON field
  error equal to "not found".

# jQuery UI Checkboxradio

Target ID: checkboxradio-heldout

## Product context

URL: https://jqueryui.com/resources/demos/checkboxradio/default.html

The Checkboxradio demo presents selectable options using styled form controls. A user chooses a location and can change that choice by selecting another city.

Each scenario starts with a fresh browser session on the default widget demonstration.

## Access

```access
{
  "workspace": {
    "network": true,
    "timeout_seconds": 120,
    "install_timeout_seconds": 600,
    "seed": []
  },
  "budget": {"probe_calls": 24, "test_steps": 12, "scenarios_per_requirement": 2}
}
```

## Requirements

- WID-01. Selecting New York marks New York selected. Switching the location to Paris marks Paris selected and clears New York's selection.

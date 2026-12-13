# The Internet Dynamic Controls

Target ID: dynamic-controls-heldout

## Product context

URL: https://the-internet.herokuapp.com/dynamic_controls

The Dynamic Controls demo lets a user remove and restore a checkbox. The change takes place asynchronously, so the relevant state is the control available to the user once the change completes.

Each scenario starts in a fresh browser session with the demo at its default state.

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

- DYN-01. Activating Remove removes the checkbox once the asynchronous change completes. Activating Add after removal restores the checkbox. The restored checkbox is unchecked.

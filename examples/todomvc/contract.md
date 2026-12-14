# TodoMVC

Target ID: todomvc

## Product context

URL: https://demo.playwright.dev/todomvc/

TodoMVC is a personal task list. A user records work and reviews the listed items.

## Test environment

Each scenario starts in a fresh browser session with no todos and the All filter selected. When a scenario continues from an earlier outcome of the same requirement, rebuild that earlier state in the scenario, then prove only its own outcome.

Each distinct checkable outcome is its own scenario under that requirement. The requirement passes when every scenario planned for it passes.

The todo fixtures are **Buy milk** and **Walk dog**. Stay on the TodoMVC demo page; do not open Download or external links. Submit each new todo by pressing Enter after filling the new-todo field.

## Access

```access
{
  "workspace": {
    "network": true,
    "timeout_seconds": 120,
    "install_timeout_seconds": 600,
    "seed": []
  },
  "budget": {"probe_calls": 16, "test_steps": 12, "scenarios_per_requirement": 2}
}
```

## Requirements

- WEB-01. Adding Buy milk with Enter shows the text Buy milk on the page.
- WEB-02. Adding Buy milk and Walk dog with Enter shows the text Buy milk
  and the text Walk dog on the page.

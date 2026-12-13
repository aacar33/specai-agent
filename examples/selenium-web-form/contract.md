# Selenium Web Form

Target ID: selenium-web-form

## Product context

URL: https://www.selenium.dev/selenium/web/web-form.html

This sample form demonstrates how editable and read-only fields behave during data entry.
A user enters information and submits the form to receive confirmation. Each scenario
starts in a fresh browser session on the web form. Use only the synthetic sample text
specified in this contract.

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

- FORM-01. Entering "Codex sample" in Text input sets that field to exactly "Codex sample".
  Submitting the form after entering that text displays the heading "Form submitted" and
  the confirmation message "Received!".
- FORM-02. When the user focuses Readonly input and presses Space, its value remains
  "Readonly input".

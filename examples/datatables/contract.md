# DataTables employee search

Target ID: datatables-search-fresh

## Product context

URL: https://datatables.net/examples/core/basic_init/zero_configuration.html

DataTables presents an employee directory as a searchable table. A directory user filters the employee list to find a person or see when no employee matches.

## Test environment

Each scenario starts in a fresh browser session at the demo. Use the Search field in the employee table's own controls, beside the entries-per-page selector. The field is labeled Search: and typing into it filters employee rows on the same page. Leave the site-wide search field in the page header untouched.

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

- TABLE-01. Searching for "Airi Satou" leaves exactly one employee result row. That result has the name "Airi Satou".
- TABLE-02. Searching for "zzzxq-no-employee-4738" displays "No matching records found" in the employee table.

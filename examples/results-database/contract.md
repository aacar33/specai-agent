# Dashboard results storage

Target ID: results-database

## Product context

This store preserves the results shown in the SpecAI dashboard. A report consumer uses the saved run and its linked scenarios to determine what was tested and how it ended. The seeded SQLite database file is `clean.sqlite3`.

The `runs` table has columns `id`, `target`, and `status`. The `cases` table has columns `run_id`, `case_id`, and `status`. Read those columns with a short Python script that uses sqlite3, selects the seeded rows, and prints JSON evidence taken from the query results (do not hardcode evidence fields). On Windows write the script with write_file, then run `python` on that file. Do not modify the database.

## Test environment

The seeded run id is framework-contract-fixture. The seeded case id is inventory-check.

## Access

```access
{
  "workspace": {
    "network": false,
    "timeout_seconds": 60,
    "seed": ["./fixture/clean.sqlite3"]
  },
  "budget": {"probe_calls": 10, "test_steps": 8, "scenarios_per_requirement": 1}
}
```

## Requirements

- DB-01. The cases row whose case_id is "inventory-check" and whose run_id is
  "framework-contract-fixture" has status "PASS", and the runs row for that
  same run_id has target "warehouse-demo" and status "PASS".

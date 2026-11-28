# hello

Target ID: hello

## Product context

hello is a program with no arguments. It writes a single word and then exits.

## Access

```access
{
  "vars": {"PRODUCT": "./product"},
  "process": {
    "command": ["python", "-m", "hello"],
    "env": {"PYTHONPATH": "${PRODUCT}"},
    "timeout_seconds": 10
  },
  "budget": {"probe_calls": 4, "test_steps": 2, "scenarios_per_requirement": 1}
}
```

## Requirements

- H-01. Running the program prints "hello".

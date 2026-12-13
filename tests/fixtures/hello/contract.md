# hello

Target ID: hello

## Product context

hello is a program with no arguments. It writes a single word and then exits.
The package lives under `product/`. Run it with `python -m hello` and `PYTHONPATH=product`.

## Access

```access
{
  "vars": {"PRODUCT": "./product"},
  "workspace": {
    "network": false,
    "timeout_seconds": 20,
    "seed": ["${PRODUCT}"]
  },
  "budget": {"probe_calls": 4, "test_steps": 4, "scenarios_per_requirement": 1}
}
```

## Requirements

- H-01. Running the program prints "hello".

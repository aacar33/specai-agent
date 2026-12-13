# wordtool

Target ID: wordtool

## Product context

wordtool is a small command-line utility that summarizes and transforms UTF-8 text files.
Writers use it to check the length of a document before submitting it. The fixture
`sample.txt` contains three lines of plain text. The package lives under `product/`.
Run it with `python -m wordtool` and `PYTHONPATH=product`.

## Access

```access
{
  "vars": {"PRODUCT": "./product"},
  "workspace": {
    "network": false,
    "timeout_seconds": 30,
    "seed": ["./fixtures", "${PRODUCT}"]
  },
  "budget": {"probe_calls": 8, "test_steps": 6, "scenarios_per_requirement": 2}
}
```

## Requirements

- WT-01. Running `count sample.txt` prints the line "lines: 3" and the line "words: 9",
  and exits with code 0.
- WT-02. Running `upper sample.txt` prints the file content converted to uppercase,
  starting with "THE QUICK BROWN FOX".
- WT-03. Running `count missing.txt` when that file does not exist prints
  "error: file not found: missing.txt" to standard error and exits with code 1.

# wordtool

Target ID: wordtool

## Product context

wordtool is a small command-line utility that summarizes and transforms UTF-8 text files.
Writers use it to check the length of a document before submitting it. The fixture
`sample.txt` contains three lines of plain text.

## Access

```access
{
  "vars": {"PRODUCT": "./product"},
  "process": {
    "command": ["python", "-m", "wordtool"],
    "env": {"PYTHONPATH": "${PRODUCT}"},
    "fixtures": "./fixtures",
    "timeout_seconds": 10
  },
  "files": {"root": "./fixtures"},
  "budget": {"probe_calls": 8, "test_steps": 4, "scenarios_per_requirement": 2}
}
```

## Requirements

- WT-01. Running `count sample.txt` prints the line "lines: 3" and the line "words: 9",
  and exits with code 0.
- WT-02. Running `upper sample.txt` prints the file content converted to uppercase,
  starting with "THE QUICK BROWN FOX".
- WT-03. Running `count missing.txt` when that file does not exist prints
  "error: file not found: missing.txt" to standard error and exits with code 1.

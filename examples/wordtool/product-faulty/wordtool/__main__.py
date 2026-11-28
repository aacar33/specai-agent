import sys
from pathlib import Path

USAGE = """usage: wordtool {count,upper} FILE

commands:
  count FILE   print the number of lines and words in FILE
  upper FILE   print FILE converted to uppercase
"""


def main(argv):
    if argv in (["--help"], ["-h"]):
        sys.stdout.write(USAGE)
        return 0
    if len(argv) != 2 or argv[0] not in {"count", "upper"}:
        sys.stderr.write(USAGE)
        return 2
    command, name = argv
    path = Path(name)
    if not path.is_file():
        print(f"error: file not found: {name}", file=sys.stderr)
        return 1
    text = path.read_text(encoding="utf-8")
    if command == "count":
        print(f"lines: {len(text.splitlines())}")
        print(f"words: {len(text.split(' '))}")
    else:
        sys.stdout.write(text.upper())
    return 0


raise SystemExit(main(sys.argv[1:]))

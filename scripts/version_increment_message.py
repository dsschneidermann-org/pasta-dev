"""Write the commit message for the next Version increment, taken from the git history.

A Version increment squashes `main` into the upstream repo. Its message is the title
`Version increment` and then, oldest first, one `* subject` paragraph per commit since the last
increment, which is what this script writes:

    Version increment

    * First commit since the last increment

    * Second commit since the last increment

It walks the first-parent history of REF back to the newest `Version increment (#N)` (or the
`Initial version cut`) and lists the subject of every commit after it. The ` (#NN)` a pasta-dev
PR leaves at the end of a subject is dropped, as in the earlier increments: upstream, that
number would link to a different PR.

    uv run python scripts/version_increment_message.py [REF] [-o PATH]

REF defaults to `main`. The message is written to `version-increment.txt` at the repo root, or
to PATH; `-o -` prints it instead.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

TITLE = "Version increment"
LAST_INCREMENT = re.compile(r"Version increment( \(#\d+\))?|Initial version cut")
PR_SUFFIX = re.compile(r" \(#\d+\)$")


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout


def since_last_increment(ref: str) -> tuple[str, list[str]]:
    """Return the last increment as `<sha> <subject>` and the subjects after it, oldest first."""
    subjects: list[str] = []
    for line in git("log", "--first-parent", "--format=%h %s", ref).splitlines():
        subject = line.partition(" ")[2]
        if LAST_INCREMENT.fullmatch(subject):
            return line, subjects[::-1]
        subjects.append(subject)
    sys.exit(f"No Version increment or Initial version cut in the history of {ref}.")


def message(subjects: list[str]) -> str:
    bullets = [f"* {PR_SUFFIX.sub('', subject)}" for subject in subjects]
    return "\n\n".join([TITLE, *bullets]) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Write the next Version increment's message.")
    _ = parser.add_argument("ref", nargs="?", default="main", help="history to read (default: main)")
    _ = parser.add_argument(
        "-o",
        "--output",
        help="file to write (default: version-increment.txt at the repo root; - prints it)",
    )
    args = parser.parse_args()

    last, subjects = since_last_increment(args.ref)
    if not subjects:
        sys.exit(f"Nothing on {args.ref} since {last}.")
    text = message(subjects)

    if args.output == "-":
        _ = sys.stdout.buffer.write(text.encode())
        return
    root = Path(git("rev-parse", "--show-toplevel").strip())
    path = Path(args.output) if args.output else root / "version-increment.txt"
    _ = path.write_text(text, encoding="utf-8", newline="\n")
    print(f"Wrote {len(subjects)} commits since {last} to {path}", file=sys.stderr)


if __name__ == "__main__":
    main()

"""Move the project version on, and keep the README badge showing it.

pyproject.toml's `[project] version` is the one place the version is declared. It is either a
release, `X.Y.Z`, which is what a Version increment publishes, or a dev build, `X.Y.Z.devN`, for
the work heading for X.Y.Z. A cycle runs:

    release   0.2.0.dev3 -> 0.2.0       just before the Version increment
    next-dev  0.2.0      -> 0.3.0.dev1  once the increment is cut
    next-dev  0.3.0.dev1 -> 0.3.0.dev2  whenever a new dev build is worth marking

`next-dev major` (or `minor`, `patch`) bumps that part instead, which also retargets a dev build
at a larger release. `badge` only rewrites the README badge, for a version set by hand with
`uv version X`.

    uv run python scripts/project_version.py next-dev [major|minor|patch]
    uv run python scripts/project_version.py release
    uv run python scripts/project_version.py badge

The version changes through `uv version`, so uv.lock moves with pyproject.toml. Nothing is
committed: the changed pyproject.toml, uv.lock and README.md are left for you to commit.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path
from typing import Literal

Part = Literal["major", "minor", "patch"]
PARTS: tuple[Part, ...] = ("major", "minor", "patch")
DEV_BUILD = re.compile(r"\.dev\d+$")
BADGE_URL = re.compile(r"https://img\.shields\.io/badge/version-[\w.!+]+-blue")


def is_dev_build(version: str) -> bool:
    """Whether `version` is a dev build (`X.Y.Z.devN`) rather than a release."""
    return DEV_BUILD.search(version) is not None


def next_dev_bumps(version: str, part: Part | None) -> list[str]:
    """The `uv version --bump` values that move `version` on to its next dev build.

    A named part is always bumped, which retargets a dev build at a larger release.
    Otherwise a release starts the next minor's dev builds and a dev build steps its
    dev number.
    """
    if part is not None:
        return [part, "dev"]
    return ["dev"] if is_dev_build(version) else ["minor", "dev"]


def badge_url(version: str) -> str:
    return f"https://img.shields.io/badge/version-{version}-blue"


def with_version_badge(readme: str, version: str) -> str:
    """`readme` with its one version badge showing `version`."""
    updated, count = BADGE_URL.subn(lambda _: badge_url(version), readme)
    if count != 1:
        raise ValueError(f"README.md holds {count} version badges, expected 1")
    return updated


ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"


def uv_version(*args: str) -> str:
    """Run `uv version` on the project; exit with uv's own message if it refuses."""
    done = subprocess.run(
        ["uv", "version", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8"
    )
    if done.returncode != 0:
        sys.exit(done.stderr.strip())
    return done.stdout.strip()


def bump(bumps: list[str]) -> str:
    """Apply `bumps` to pyproject.toml and uv.lock, print uv's `old => new` line, return new."""
    # The script runs from the venv a sync would rewrite, and nothing in it depends on the
    # project's own version.
    print(uv_version("--no-sync", *(f"--bump={b}" for b in bumps)))
    return uv_version("--short")


def write_badge(version: str) -> None:
    readme = README.read_text(encoding="utf-8")
    _ = README.write_text(with_version_badge(readme, version), encoding="utf-8", newline="\n")
    print(f"README.md badge shows {version}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Move the project version on and keep the README badge in step."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    next_dev = commands.add_parser("next-dev", help="move on to the next dev build")
    _ = next_dev.add_argument("part", nargs="?", choices=PARTS, help="bump this part instead")
    _ = commands.add_parser("release", help="drop the dev suffix before a Version increment")
    _ = commands.add_parser("badge", help="rewrite the README badge from the current version")
    args = parser.parse_args()

    current = uv_version("--short")
    if args.command == "next-dev":
        write_badge(bump(next_dev_bumps(current, args.part)))
    elif args.command == "release":
        if not is_dev_build(current):
            sys.exit(f"{current} is already a release.")
        write_badge(bump(["stable"]))
    else:
        write_badge(current)


if __name__ == "__main__":
    main()

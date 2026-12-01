import pytest

from scripts.project_version import (
    Part,
    badge_url,
    is_dev_build,
    next_dev_bumps,
    with_version_badge,
)


@pytest.mark.parametrize(
    ("version", "expected"),
    [("0.2.0.dev1", True), ("0.2.0.dev12", True), ("0.2.0", False), ("1.0.0", False)],
)
def test_is_dev_build(version: str, expected: bool) -> None:
    assert is_dev_build(version) is expected


def test_next_dev_from_a_release_starts_the_next_minor() -> None:
    assert next_dev_bumps("0.1.0", None) == ["minor", "dev"]


def test_next_dev_from_a_dev_build_steps_its_dev_number() -> None:
    assert next_dev_bumps("0.2.0.dev1", None) == ["dev"]


@pytest.mark.parametrize(
    ("version", "part", "expected"),
    [
        ("0.1.0", "patch", ["patch", "dev"]),
        ("0.1.0", "major", ["major", "dev"]),
        ("0.2.0.dev1", "major", ["major", "dev"]),
    ],
)
def test_next_dev_with_a_named_part_bumps_that_part(
    version: str, part: Part, expected: list[str]
) -> None:
    assert next_dev_bumps(version, part) == expected


def test_with_version_badge_rewrites_only_the_badge() -> None:
    readme = "# pasta\n\n![version](https://img.shields.io/badge/version-0.1.0-blue)\n\nBody 0.1.0.\n"
    assert with_version_badge(readme, "0.2.0.dev1") == (
        "# pasta\n\n![version](https://img.shields.io/badge/version-0.2.0.dev1-blue)\n\nBody 0.1.0.\n"
    )


@pytest.mark.parametrize(
    "readme",
    [
        "# pasta\n",
        f"{badge_url('0.1.0')}\n{badge_url('0.1.0')}\n",
    ],
)
def test_with_version_badge_needs_exactly_one_badge(readme: str) -> None:
    with pytest.raises(ValueError, match="version badges, expected 1"):
        _ = with_version_badge(readme, "0.2.0")

#!/usr/bin/env python3
"""Fail when a scoped pnpm override no longer matches any installed parent.

pnpm *warns* — and only warns — when an `overrides:` selector matches no
dependency: the override silently stops binding and the lockfile keeps whatever
the consumer declares. A security pin can therefore lapse on a parent bump while
`check.sh` and CI stay green. That is how `socket@1.16.0>cross-spawn` lost the
cross-spawn pin when socket moved to 1.18.1.

Each `parent@spec>dep` key is cross-checked against the installed versions of
that parent recorded in `pnpm-lock.yaml`. A selector that deliberately targets a
parent version not installed yet belongs in `FORWARD_PINS`, where the intent is
visible instead of hiding in a warning nobody reads.

Usage: python scripts/check_override_selectors.py [--root DIR]
Exit code 1 lists every lapsed or unparseable selector.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

# Selectors that intentionally match no installed parent: forward pins for a
# parent version that has not been pulled in yet. Keep the reason next to the
# entry, in the config, not here.
FORWARD_PINS: frozenset[str] = frozenset({"plist@3.1.1>@xmldom/xmldom"})

_VERSION_COMPONENT = r"[0-9][0-9A-Za-z.+-]*"
# Matches an installed entry key in pnpm-lock.yaml's packages/snapshots blocks,
# e.g. `  cross-spawn@7.1.2:` or `  '@socketsecurity/socket-patch@5.1.0':` or
# `  socket@1.18.1(@types/node@26.6.11):`. A scoped-override metadata line such
# as `  socket@^1>cross-spawn: 7.1.2` does not match: `^` is not a version and
# `>` is not a block opener.
_ENTRY_RE = re.compile(
    rf"^  '?((?:@[^/'\s]+/)?[^@'\s]+)@({_VERSION_COMPONENT})'?(?:\(|:|$)"
)

_SUPPORTED_FORMS = "exact, bare-major, ^, ~, *, and comparator (>=, >, <=, <, =)"


class OverrideSelectorError(ValueError):
    """A selector the gate cannot evaluate — never silently passes."""


@dataclass(frozen=True)
class Violation:
    """One selector that fails the gate, with the message shown to the reader."""

    selector: str
    message: str


def _parts(text: str) -> tuple[int | None, ...]:
    """Parse a version or selector fragment, keeping wildcards as ``None``."""
    tokens = text.strip().split(".")
    if not 1 <= len(tokens) <= 3:
        raise OverrideSelectorError(f"unsupported version fragment {text!r}")
    parsed: list[int | None] = []
    for token in tokens:
        if token in {"x", "X", "*"}:
            parsed.append(None)
        elif token.isdigit():
            parsed.append(int(token))
        else:
            raise OverrideSelectorError(
                f"unsupported version fragment {token!r} in {text!r}"
            )
    return tuple(parsed)


def _floor(parts: tuple[int | None, ...]) -> tuple[int, int, int]:
    """Pad a fragment into a three-component floor, treating wildcards as zero."""
    filled = [0 if part is None else part for part in parts]
    filled.extend([0] * (3 - len(filled)))
    return filled[0], filled[1], filled[2]


def _version_triple(version: str) -> tuple[int, int, int]:
    release = version.split("-", 1)[0].split("+", 1)[0]
    parts = _parts(release)
    if any(part is None for part in parts):
        raise OverrideSelectorError(f"installed version {version!r} is not concrete")
    return _floor(parts)


def _ceil(parts: tuple[int | None, ...]) -> tuple[int, int, int]:
    """Smallest triple above every version a (possibly partial) fragment matches."""
    floor = _floor(parts)
    wildcard = next((index for index, part in enumerate(parts) if part is None), None)
    # `1.x.x` is a partial of three parts whose ceiling is still 2.0.0, so the
    # bump belongs to the component right before the first wildcard.
    bump = len(parts) - 1 if wildcard is None else max(wildcard - 1, 0)
    bumped = [floor[0], floor[1], floor[2]]
    bumped[bump] += 1
    for index in range(bump + 1, 3):
        bumped[index] = 0
    return bumped[0], bumped[1], bumped[2]


def _caret_ceiling(raw: str, floor: tuple[int, int, int]) -> tuple[int, int, int]:
    parts = _parts(raw)
    major = parts[0] if parts[0] is not None else 0
    minor = parts[1] if len(parts) > 1 and parts[1] is not None else 0
    if major > 0:
        return major + 1, 0, 0
    if minor > 0:
        return 0, minor + 1, 0
    if len(parts) >= 3 and parts[2] is not None:
        return 0, 0, parts[2] + 1
    if len(parts) == 2:
        return 0, 1, 0
    return 1, 0, 0


def _tilde_ceiling(raw: str, floor: tuple[int, int, int]) -> tuple[int, int, int]:
    parts = _parts(raw)
    if len(parts) == 1:
        return floor[0] + 1, 0, 0
    return floor[0], floor[1] + 1, 0


def compile_spec(spec: str) -> Callable[[str], bool]:
    """Build a predicate for one selector spec, or raise on a form we cannot judge."""
    text = spec.strip()
    if text in {"*", "x", "X"}:
        return lambda version: _version_triple(version) >= (0, 0, 0)
    for operator in (">=", "<=", ">", "<", "="):
        if text.startswith(operator):
            parts = _parts(text[len(operator) :])
            floor = _floor(parts)
            # A partial operand ("1", "1.2", "1.x") names a range, not a point:
            # "<=1" must admit 1.5.0 and ">1" must reject it, per semver.
            partial = len(parts) < 3 or any(part is None for part in parts)
            ceiling = _ceil(parts)
            if operator == ">=":
                return lambda version: _version_triple(version) >= floor
            if operator == "<":
                return lambda version: _version_triple(version) < floor
            if operator == ">":
                if partial:
                    return lambda version: _version_triple(version) >= ceiling
                return lambda version: _version_triple(version) > floor
            if operator == "<=":
                if partial:
                    return lambda version: _version_triple(version) < ceiling
                return lambda version: _version_triple(version) <= floor
            if partial:
                return lambda version: floor <= _version_triple(version) < ceiling
            return lambda version: _version_triple(version) == floor
    if text.startswith("^"):
        caret_floor = _floor(_parts(text[1:]))
        caret_ceiling = _caret_ceiling(text[1:], caret_floor)
        return lambda version: caret_floor <= _version_triple(version) < caret_ceiling
    if text.startswith("~"):
        tilde_floor = _floor(_parts(text[1:]))
        tilde_ceiling = _tilde_ceiling(text[1:], tilde_floor)
        return lambda version: tilde_floor <= _version_triple(version) < tilde_ceiling

    parts = _parts(text)
    if any(part is None for part in parts):
        first_wildcard = next(index for index, part in enumerate(parts) if part is None)
        if any(part is not None for part in parts[first_wildcard:]):
            raise OverrideSelectorError(f"wildcard must be trailing in {text!r}")
        known = tuple(parts[:first_wildcard])
        return lambda version: _version_triple(version)[: len(known)] == known
    if len(parts) == 3:
        exact = _floor(parts)
        return lambda version: _version_triple(version) == exact
    prefix = tuple(parts)
    return lambda version: _version_triple(version)[: len(prefix)] == prefix


def satisfies(version: str, spec: str) -> bool:
    """Return whether an installed ``version`` satisfies a selector ``spec``."""
    return compile_spec(spec)(version)


def split_selector(selector: str) -> tuple[str, str] | None:
    """Split `parent@spec>dep` into `(parent, spec)`; ``None`` when unscoped.

    The split is on the LAST `>`: a comparator spec such as `>=1` carries a `>`
    that belongs to the version range, not to the parent/child separator.
    """
    parent_part, separator, _child = selector.rpartition(">")
    if not separator:
        return None
    split_at = parent_part.rfind("@")
    if split_at <= 0:
        return None
    return parent_part[:split_at], parent_part[split_at + 1 :]


def parse_overrides(text: str) -> list[tuple[str, str]]:
    """Return the `(selector, value)` pairs inside the `overrides:` block."""
    entries: list[tuple[str, str]] = []
    in_block = False
    for line in text.splitlines():
        if not in_block:
            if line.rstrip() == "overrides:":
                in_block = True
            continue
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith("  "):
            break

        stripped = line.strip()
        if stripped[0] in {"'", '"'}:
            quote = stripped[0]
            closing = stripped.find(quote, 1)
            if closing < 0:
                raise OverrideSelectorError(f"unterminated quoted key in {stripped!r}")
            selector = stripped[1:closing]
            remainder = stripped[closing + 1 :].lstrip()
        else:
            colon = stripped.find(":")
            if colon < 0:
                raise OverrideSelectorError(
                    f"override line without a value: {stripped!r}"
                )
            selector = stripped[:colon].strip()
            remainder = stripped[colon:]

        if not remainder.startswith(":"):
            raise OverrideSelectorError(
                f"override line without ':' after the key: {stripped!r}"
            )
        value = remainder[1:].split("#", 1)[0].strip()
        entries.append((selector, value))
    return entries


def installed_versions(lock_text: str) -> dict[str, set[str]]:
    """Collect installed `name -> {versions}` from the lockfile's package blocks.

    Only `packages:` and `snapshots:` describe installed versions. The
    `overrides:` block also carries `name@spec` keys, and an override target is
    not an installation: counting those would let a selector pass on a package
    that is not installed at all.
    """
    versions: dict[str, set[str]] = {}
    in_package_block = False
    for line in lock_text.splitlines():
        if line and not line[0].isspace():
            in_package_block = line.rstrip() in {"packages:", "snapshots:"}
            continue
        if not in_package_block:
            continue
        match = _ENTRY_RE.match(line)
        if match is None:
            continue
        versions.setdefault(match.group(1), set()).add(match.group(2))
    return versions


def find_lapses(overrides_text: str, lock_text: str) -> list[Violation]:
    """Return every scoped selector that binds to nothing installed."""
    installed = installed_versions(lock_text)
    violations: list[Violation] = []
    for selector, _value in parse_overrides(overrides_text):
        parent = split_selector(selector)
        if parent is None:
            continue
        name, spec = parent
        candidates = installed.get(name, set())
        try:
            matches = compile_spec(spec)
        except OverrideSelectorError as error:
            violations.append(
                Violation(
                    selector,
                    f"{selector}: cannot evaluate parent selector {spec!r} ({error}); "
                    f"supported forms are {_SUPPORTED_FORMS}",
                )
            )
            continue
        if any(matches(version) for version in candidates):
            continue
        if selector in FORWARD_PINS:
            continue
        seen = ", ".join(sorted(candidates)) if candidates else "none"
        violations.append(
            Violation(
                selector,
                f"{selector}: parent {name}@{spec} matches no installed {name} version "
                f"(installed: {seen})",
            )
        )
    return violations


def main(argv: Sequence[str] | None = None) -> int:
    """Run the gate over a repo root and return its exit code."""
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0] if __doc__ else None
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="repo root holding pnpm-workspace.yaml and pnpm-lock.yaml",
    )
    args = parser.parse_args(argv)

    overrides_text = (args.root / "pnpm-workspace.yaml").read_text(encoding="utf-8")
    lock_text = (args.root / "pnpm-lock.yaml").read_text(encoding="utf-8")

    violations = find_lapses(overrides_text, lock_text)
    if violations:
        for violation in violations:
            print(f"error: {violation.message}", file=sys.stderr)
        print(
            "error: a scoped override whose parent selector matches nothing no longer"
            " binds its pin. Re-scope it to a range on the installed parent, delete"
            " it, or list it in FORWARD_PINS with the reason in the config.",
            file=sys.stderr,
        )
        return 1

    scoped = sum(
        1
        for selector, _value in parse_overrides(overrides_text)
        if split_selector(selector)
    )
    print(
        f"==> scoped override selectors ({scoped} checked):"
        " all match an installed parent"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

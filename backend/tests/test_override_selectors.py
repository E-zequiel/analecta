"""Tests for scripts/check_override_selectors.py — the scoped-override lapse gate.

The helper lives outside the backend package, so the `gate` fixture loads it from
its path the way the other `scripts/` tests do.

The rule under test: a `parent@spec>dep` override key must match at least one
installed version of that parent in `pnpm-lock.yaml`. pnpm only *warns* when a
selector matches nothing, so a lapsed pin silently stops binding while the gate
stays green — which is exactly how `socket@1.16.0>cross-spawn` lost its pin when
socket moved to 1.18.1.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

_SCRIPT = (
    Path(__file__).resolve().parents[2] / "scripts" / "check_override_selectors.py"
)


@pytest.fixture(scope="module")
def gate() -> Any:
    """Load scripts/check_override_selectors.py without touching global import state."""
    spec = importlib.util.spec_from_file_location("check_override_selectors", _SCRIPT)
    assert spec is not None, f"cannot build an import spec for {_SCRIPT}"
    assert spec.loader is not None, f"no loader for {_SCRIPT}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _project(tmp_path: Path, overrides: list[str], installed: list[str]) -> Path:
    """Build a throwaway repo root holding only the two files the gate reads."""
    lines = ["overrides:"] + [f"  {entry}" for entry in overrides]
    (tmp_path / "pnpm-workspace.yaml").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )

    snapshot_lines = ["lockfileVersion: '9.0'", "", "snapshots:", ""]
    snapshot_lines.extend(f"  '{entry}': {{}}" for entry in installed)
    (tmp_path / "pnpm-lock.yaml").write_text(
        "\n".join(snapshot_lines) + "\n", encoding="utf-8"
    )
    return tmp_path


def test_lapsed_parent_selector_fails(gate: Any, tmp_path: Path, capsys: Any) -> None:
    root = _project(
        tmp_path,
        overrides=["'socket@1.16.0>cross-spawn': '7.1.2'"],
        installed=["socket@1.18.1", "cross-spawn@7.1.2"],
    )

    assert gate.main(["--root", str(root)]) == 1

    captured = capsys.readouterr()
    assert "socket@1.16.0>cross-spawn" in captured.err
    assert "1.18.1" in captured.err


def test_range_parent_selector_passes(gate: Any, tmp_path: Path, capsys: Any) -> None:
    root = _project(
        tmp_path,
        overrides=["'socket@^1>cross-spawn': '7.1.2'"],
        installed=["socket@1.18.1", "cross-spawn@7.1.2"],
    )

    assert gate.main(["--root", str(root)]) == 0

    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.strip() != ""


def test_allowlisted_forward_pin_passes(
    gate: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gate, "FORWARD_PINS", frozenset({"plist@3.1.1>@xmldom/xmldom"}))
    root = _project(
        tmp_path,
        overrides=["'plist@3.1.1>@xmldom/xmldom': '0.9.12'"],
        installed=["plist@3.1.0", "@xmldom/xmldom@0.8.15"],
    )

    assert gate.main(["--root", str(root)]) == 0


def test_unsupported_spec_fails_loudly(gate: Any, tmp_path: Path, capsys: Any) -> None:
    root = _project(
        tmp_path,
        overrides=["'socket@1.16.0 || 1.17.x>cross-spawn': '7.1.2'"],
        installed=["socket@1.18.1", "cross-spawn@7.1.2"],
    )

    assert gate.main(["--root", str(root)]) == 1

    captured = capsys.readouterr()
    assert "socket@1.16.0 || 1.17.x>cross-spawn" in captured.err
    assert "unsupported" in captured.err.lower()


def test_unqualified_override_is_ignored(gate: Any, tmp_path: Path) -> None:
    root = _project(
        tmp_path,
        overrides=["tmp: '0.2.7'"],
        installed=["cross-spawn@7.1.2"],
    )

    assert gate.main(["--root", str(root)]) == 0


def test_comparator_spec_with_gt_separator_passes(gate: Any, tmp_path: Path) -> None:
    root = _project(
        tmp_path,
        overrides=["'pkg@>=1>child': '1.0.0'"],
        installed=["pkg@2.0.0", "child@1.0.0"],
    )

    assert gate.main(["--root", str(root)]) == 0


@pytest.mark.parametrize(
    ("spec", "version", "expected"),
    [
        ("1.18.1", "1.18.1", True),
        ("1.18.1", "1.18.0", False),
        ("^1", "1.18.1", True),
        ("^1", "2.0.0", False),
        ("1", "1.4.2", True),
        ("1", "2.0.0", False),
        ("*", "2.0.0", True),
        (">=1", "2.0.0", True),
        ("~1.2", "1.2.9", True),
        ("~1.2", "1.3.0", False),
        (">=1", "1.5.0", True),
        ("<=1", "1.5.0", True),
        ("<=1", "2.0.0", False),
        (">1", "1.5.0", False),
        (">1", "2.0.0", True),
        ("=1", "1.5.0", True),
        ("=1", "2.0.0", False),
        ("<1", "1.5.0", False),
        ("<1", "0.9.0", True),
        (">1.2", "1.3.0", True),
        (">1.2", "1.2.9", False),
        (">=1.2", "1.2.9", True),
        ("<=1.2", "1.2.9", True),
        ("<=1.2", "1.3.0", False),
        (">1.x.x", "1.9.9", False),
        (">1.x.x", "2.0.0", True),
        ("<=1.x.x", "1.9.9", True),
        ("<=1.x.x", "2.0.0", False),
    ],
)
def test_spec_matching(gate: Any, spec: str, version: str, expected: bool) -> None:
    assert gate.satisfies(version, spec) is expected


def test_overrides_block_keys_are_not_installed_versions(
    gate: Any, tmp_path: Path
) -> None:
    """A versioned override key in the lockfile is not an installed package."""
    (tmp_path / "pnpm-workspace.yaml").write_text(
        "overrides:\n  'brace-expansion@1>child': '9.9.9'\n", encoding="utf-8"
    )
    lock_text = (
        "lockfileVersion: '9.0'\n"
        "\n"
        "overrides:\n"
        "  'brace-expansion@1': 1.1.21\n"
        "\n"
        "snapshots:\n"
        "\n"
        "  other@1.0.0: {}\n"
    )
    (tmp_path / "pnpm-lock.yaml").write_text(lock_text, encoding="utf-8")

    # The positive half: package blocks are still collected, so an empty result
    # cannot make the lapsed assertion below pass by accident.
    assert gate.installed_versions(lock_text) == {"other": {"1.0.0"}}
    assert gate.main(["--root", str(tmp_path)]) == 1

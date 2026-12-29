"""T9: the vault-root ``AGENTS.md`` manifest (D4).

The manifest documents the vault's own grammar for external agents:
wikilinks/hashtags/``linked:`` semantics, the extra-OKF frontmatter fields,
the description-vs-summary distinction, the flags contract (bots read,
never write), the single-writer rule, and the D9 freshness rule. It is
generated — perpetual voice, never hand-maintained — and rewritten on every
sidecar startup / CLI vault run.
"""

import re
from pathlib import Path

import pytest

from analecta.manifest import MANIFEST_FILE_NAME, write_vault_manifest


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    (tmp_path / "pages").mkdir()
    return tmp_path


def test_manifest_is_written_at_vault_root(vault: Path) -> None:
    write_vault_manifest(vault)
    path = vault / MANIFEST_FILE_NAME
    assert path.name == "AGENTS.md"
    assert path.exists()


def test_manifest_content_covers_the_contract(vault: Path) -> None:
    write_vault_manifest(vault)
    text = (vault / MANIFEST_FILE_NAME).read_text(encoding="utf-8")
    for needle in (
        "[[Wikilink]]",
        "casefold",
        "linked:",
        "read_state",
        "summary_basis",
        "draft|stable|deprecated",
        "bookmark",
        "gem",
        "archive",
        "flock",
        "type: reference",
        "type: synthesis",
        "summary",
        "description",
    ):
        assert needle in text, f"manifest must document {needle!r}"


def test_manifest_flags_are_read_only_for_bots(vault: Path) -> None:
    write_vault_manifest(vault)
    text = (vault / MANIFEST_FILE_NAME).read_text(encoding="utf-8")
    assert "never write" in text.lower() or "must not write" in text.lower()


def test_manifest_is_idempotent_and_regenerated(vault: Path) -> None:
    stale = vault / MANIFEST_FILE_NAME
    stale.write_text("stale content that must be replaced\n", encoding="utf-8")
    write_vault_manifest(vault)
    text = stale.read_text(encoding="utf-8")
    assert "stale content" not in text
    assert write_vault_manifest(vault) == write_vault_manifest(vault)
    assert stale.read_text(encoding="utf-8") == text


# ---------------------------------------------------------------------------
# S24 (T0): generated marker, no run timestamp, content-idempotent
# regeneration, and the manifest documentation owned by T0 (the bundle-root
# and index.md statements land with T2b; the inbox grammar with T3).
# ---------------------------------------------------------------------------


_DATE_LIKE = re.compile(r"\d{4}-\d{2}-\d{2}")


def test_manifest_carries_no_frontmatter(vault: Path) -> None:
    write_vault_manifest(vault)
    text = (vault / MANIFEST_FILE_NAME).read_text(encoding="utf-8")
    assert not text.startswith("---")


def test_manifest_is_marked_generated_without_run_timestamp(vault: Path) -> None:
    write_vault_manifest(vault)
    text = (vault / MANIFEST_FILE_NAME).read_text(encoding="utf-8")
    # A generated-file declaration near the top of the document.
    assert re.search(r"(?i)\bgenerated\b", text[:600]), (
        "manifest must be marked as generated"
    )
    # No run timestamp is embedded in the marker (or anywhere else), so a
    # synced or versioned vault is not dirtied by timestamp churn.
    assert _DATE_LIKE.search(text) is None


def test_manifest_regeneration_is_content_idempotent(vault: Path) -> None:
    """S24: write only when the bytes would change — an unchanged vault is
    not dirtied on every launch (mtime stable across regenerations)."""
    path = vault / MANIFEST_FILE_NAME
    write_vault_manifest(vault)
    first = path.read_bytes()
    mtime = path.stat().st_mtime_ns

    write_vault_manifest(vault)

    assert path.read_bytes() == first
    assert path.stat().st_mtime_ns == mtime


def test_manifest_states_implemented_okf_version(vault: Path) -> None:
    write_vault_manifest(vault)
    text = (vault / MANIFEST_FILE_NAME).read_text(encoding="utf-8")
    opening = text[: text.index("\n## ")]
    # The stale v0.2 conformance claim is dropped; the opening states the
    # OKF version the vault implements (v0.3 — S28's pinned okf_version).
    assert "0.2" not in opening
    assert re.search(r"(?i)\bv?0\.3\b", opening)


def test_manifest_discloses_wikilinks_and_hashtags_as_private_extension(
    vault: Path,
) -> None:
    """S24: the manifest notes that ``[[wikilinks]]`` and hashtags are a
    private extension, not OKF links (§6.1), so a conformant consumer sees
    the edges they carry."""
    write_vault_manifest(vault)
    text = (vault / MANIFEST_FILE_NAME).read_text(encoding="utf-8")
    match = re.search(r"(?i)private extension", text)
    assert match, "manifest must disclose wikilinks/hashtags as a private extension"
    window = text[max(0, match.start() - 300) : match.end() + 300].lower()
    assert "wikilink" in window
    assert "hashtag" in window


def test_manifest_states_conformance_is_conditional(vault: Path) -> None:
    """S24: the manifest declares the target version rather than an
    unconditional conformance guarantee — the bundle is conformant only
    while no observed §4-violating frontmatter remains."""
    write_vault_manifest(vault)
    text = (vault / MANIFEST_FILE_NAME).read_text(encoding="utf-8")
    match = re.search(r"(?i)invalid[- ]frontmatter", text)
    assert match, "manifest must state the invalid-frontmatter condition"
    window = text[max(0, match.start() - 400) : match.end() + 400]
    assert re.search(r"(?i)conforman", window)

"""T2 (S2): the revive publish cleans its temp file on ANY exception.

The synthesis page publish path (``_revive_synthesis_page``, reached
through the public ``synthesize --revive`` CLI flow) writes the complete
new markdown to a sibling dot-prefixed ``.tmp`` file and publishes it
with a single ``os.replace``. At HEAD the tmp cleanup runs only on
``OSError`` — if any OTHER exception class escapes the write/rename
block (e.g. a ``UnicodeEncodeError`` from ``write_text`` with lone
surrogates, or any unexpected failure raised mid-publish), the ``.tmp``
file is left orphaned next to the page: a stray dotfile in the vault's
``pages/`` directory that survives until manual cleanup and can be
mistaken for vault content.

Demonstrated-red note: at HEAD the S2 test fails on the no-tmp
assertion (the orphaned dot-prefixed sibling is found); the OSError
control passes at HEAD by design — it pins the existing cleanup that
the S2 upgrade must not regress.
"""

import asyncio
import os
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
import pytest_asyncio
import yaml
from fastapi import FastAPI

from analecta.api.events import EventBus
from analecta.api.routes.entries import router as entries_router
from analecta.cli import run
from analecta.config import AppConfig
from analecta.storage.index import EntryRecord, VaultIndex
from analecta.storage.vault import VaultManager

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def client(tmp_vault: Path) -> AsyncGenerator[httpx2.AsyncClient]:
    """Full-app async client wired in-process (httpx2 ASGI transport).

    Local mirror of the conftest ``client`` fixture pattern used by
    ``test_synthesis_deprecation.py``: wires ``app.state`` directly,
    because ``ASGITransport`` does not run the FastAPI lifespan.
    """
    config = AppConfig(vault_path=tmp_vault)
    app = FastAPI()
    app.include_router(entries_router, prefix="/api/v1")
    index = VaultIndex(tmp_vault / "analecta.db")
    app.state.config = config
    app.state.index = index
    app.state.event_bus = EventBus()
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://test",
    ) as c:
        yield c
    index.close()


# ---------------------------------------------------------------------------
# Helpers (established shapes from test_synthesis_deprecation.py)
# ---------------------------------------------------------------------------


def _now() -> str:
    return datetime.now(tz=UTC).isoformat()


def _capture(index: VaultIndex, tmp_vault: Path, title: str, body: str) -> EntryRecord:
    """Write a real capture page on disk and index it."""
    manager = VaultManager(tmp_vault)
    manager.ensure_dirs()
    path = manager.page_path(title, datetime.now(tz=UTC))
    path.write_text(f"---\ntitle: '{title}'\n---\n\n{body}\n", encoding="utf-8")
    entry = EntryRecord(
        title=title,
        url=f"https://example.com/{title.lower().replace(' ', '-')}",
        file_path=str(path),
        source_type="article",
        created_at=_now(),
        updated_at=_now(),
    )
    entry.id = index.add_entry(entry)
    return entry


def _synthesize_via_cli(
    tmp_vault: Path, title: str, body: str, source_ids: list[int | None]
) -> None:
    """Create a synthesis through the CLI surface (canonical frontmatter)."""
    argv = ["synthesize", "--title", title, "--body", body, "--by", "bot/x"]
    for sid in source_ids:
        assert sid is not None
        argv += ["--source", str(sid)]
    assert run(argv, vault_path=tmp_vault) == 0


def _synthesis_by_title(index: VaultIndex, title: str) -> EntryRecord:
    matches = [
        r
        for r in index.list_entries()
        if r.source_type == "synthesis" and r.title == title
    ]
    assert len(matches) == 1, f"expected one synthesis named {title!r}"
    return matches[0]


def _flag(index: VaultIndex, entry_id: int | None) -> bool:
    """Read the derived ``deprecated`` flag via SQL."""
    assert entry_id is not None
    row = index._conn.execute(
        "SELECT deprecated FROM entries WHERE id = ?", (entry_id,)
    ).fetchone()
    assert row is not None
    return bool(row["deprecated"])


def _frontmatter(page: Path) -> dict[str, Any]:
    """Parse the YAML frontmatter dict of a page."""
    text = page.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    data = yaml.safe_load(text[4 : text.index("\n---\n")])
    assert isinstance(data, dict)
    return data


def _leftover_dotfiles(pages_dir: Path) -> set[str]:
    """Dot-prefixed files remaining in the pages directory (tmp orphans)."""
    return {p.name for p in pages_dir.iterdir() if p.name.startswith(".")}


async def _deprecated_synthesis(
    index: VaultIndex, tmp_vault: Path, client: httpx2.AsyncClient, *, title: str
) -> tuple[EntryRecord, Path, bytes]:
    """Set up a deprecated synthesis through the real deprecation path.

    Creates a capture, synthesizes citing it via the CLI, deprecates the
    synthesis by deleting the capture through the public ``DELETE
    /api/v1/entries/{id}`` route, and returns the synthesis record, its
    page path, and the exact on-disk bytes at the moment of deprecation.
    """
    capture = _capture(index, tmp_vault, f"Captura {title}", "Cuerpo íntegro.")
    assert capture.id is not None
    _synthesize_via_cli(tmp_vault, title, "Cuerpo de la síntesis.", [capture.id])
    synth = _synthesis_by_title(index, title)
    assert synth.id is not None
    response = await client.delete(f"/api/v1/entries/{capture.id}")
    assert response.status_code == 204
    assert _flag(index, synth.id) is True
    page = Path(synth.file_path)
    return synth, page, await asyncio.to_thread(page.read_bytes)


# ---------------------------------------------------------------------------
# S2: tmp cleanup on non-OSError publish failure (the RED)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_revive_publish_cleans_tmp_on_non_oserror_exception(
    index: VaultIndex,
    tmp_vault: Path,
    client: httpx2.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S2: when the atomic publish raises a NON-OSError exception, the
    sibling dot-prefixed ``.tmp`` file is still cleaned up — no orphaned
    tmp next to the page, page bytes unchanged, and the vault stays
    consistent (no partial write: frontmatter still ``status:
    deprecated`` and the derived flag still 1).

    Entry point pinned: ``_revive_synthesis_page`` through the public
    ``synthesize --revive`` CLI flow. The failure class is simulated at
    the rename step — ``os.replace`` (bound through the ``os`` module
    attribute) is patched to raise ``RuntimeError`` for the tmp→page
    rename, while the tmp write itself completes for real, so the tmp
    file genuinely exists on disk when the cleanup decision fires."""
    synth, page, pre_bytes = await _deprecated_synthesis(
        index, tmp_vault, client, title="Síntesis fugaz"
    )
    pages_dir = page.parent
    assert _leftover_dotfiles(pages_dir) == set()

    real_replace = os.replace

    def _fake_replace(src: object, dst: object) -> None:
        """Raise a non-OSError only for the tmp→page atomic rename."""
        if Path(str(dst)).name == page.name:
            raise RuntimeError("simulated non-OSError publish failure")
        return real_replace(src, dst)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "replace", _fake_replace)

    # run() has no broad except: the RuntimeError escapes the CLI.
    with pytest.raises(RuntimeError, match="non-OSError publish failure"):
        run(["synthesize", "--revive", str(synth.id)], vault_path=tmp_vault)

    # S2: no dot-prefixed tmp sibling remains next to the page.
    assert _leftover_dotfiles(pages_dir) == set()
    # No partial write: the page is byte-for-byte unchanged.
    assert page.read_bytes() == pre_bytes
    assert _frontmatter(page).get("status") == "deprecated"
    # The revive never landed: the derived flag is still 1.
    assert _flag(index, synth.id) is True


# ---------------------------------------------------------------------------
# R3/R4-001: the cleanup unlink must never mask the original exception
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_revive_publish_preserves_original_exception_when_cleanup_unlink_fails(
    index: VaultIndex,
    tmp_vault: Path,
    client: httpx2.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R3/R4-001: when the atomic publish raises AND the cleanup
    ``unlink`` itself fails, the ORIGINAL publish exception propagates
    unchanged — the cleanup failure must not replace it.

    The publish failure class is simulated at the rename step (the same
    ``os.replace`` seam the S2 test uses, bound through the ``os``
    module attribute); the cleanup failure is simulated by patching
    ``Path.unlink`` to raise ``PermissionError`` for the dot-prefixed
    ``.tmp`` sibling only. At HEAD the cleanup runs unprotected inside
    the ``except BaseException`` block, so its ``PermissionError``
    replaces the ``RuntimeError`` — this test is demonstrated-red on
    that masking."""
    synth, page, pre_bytes = await _deprecated_synthesis(
        index, tmp_vault, client, title="Síntesis enmascarada"
    )
    pages_dir = page.parent
    assert _leftover_dotfiles(pages_dir) == set()

    real_replace = os.replace
    real_unlink = Path.unlink

    def _fake_replace(src: object, dst: object) -> None:
        """Raise a non-OSError only for the tmp→page atomic rename."""
        if Path(str(dst)).name == page.name:
            raise RuntimeError("original publish failure")
        return real_replace(src, dst)  # type: ignore[arg-type]

    def _failing_unlink(self: Path, missing_ok: bool = False) -> None:
        """Raise PermissionError only for the publish tmp sibling."""
        if self.name.startswith(".") and self.name.endswith(".tmp"):
            raise PermissionError("simulated cleanup unlink failure")
        return real_unlink(self, missing_ok=missing_ok)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "replace", _fake_replace)
    monkeypatch.setattr(Path, "unlink", _failing_unlink)

    # The caller must observe the ORIGINAL publish exception, not the
    # cleanup's PermissionError.
    with pytest.raises(RuntimeError, match="original publish failure"):
        run(["synthesize", "--revive", str(synth.id)], vault_path=tmp_vault)

    # No partial write: the page is byte-for-byte unchanged.
    assert page.read_bytes() == pre_bytes
    assert _frontmatter(page).get("status") == "deprecated"
    # The revive never landed: the derived flag is still 1.
    assert _flag(index, synth.id) is True


# ---------------------------------------------------------------------------
# Control: the existing OSError cleanup (must stay green through S2)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_revive_publish_cleans_tmp_on_oserror(
    index: VaultIndex,
    tmp_vault: Path,
    client: httpx2.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Control (existing behavior, passes at HEAD): when the atomic
    publish raises an ``OSError`` at the rename step, the ``.tmp`` file
    is cleaned up, the page bytes are unchanged, and the derived flag
    stays 1 — the case the S2 any-exception upgrade must not regress."""
    synth, page, pre_bytes = await _deprecated_synthesis(
        index, tmp_vault, client, title="Síntesis control"
    )
    pages_dir = page.parent
    assert _leftover_dotfiles(pages_dir) == set()

    real_replace = os.replace

    def _fake_replace(src: object, dst: object) -> None:
        """Raise an OSError only for the tmp→page atomic rename."""
        if Path(str(dst)).name == page.name:
            raise OSError("simulated atomic rename failure")
        return real_replace(src, dst)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "replace", _fake_replace)

    with pytest.raises(OSError, match="simulated atomic rename failure"):
        run(["synthesize", "--revive", str(synth.id)], vault_path=tmp_vault)

    assert _leftover_dotfiles(pages_dir) == set()
    assert page.read_bytes() == pre_bytes
    assert _frontmatter(page).get("status") == "deprecated"
    assert _flag(index, synth.id) is True

"""Shared extraction pipeline — the single write path into the vault.

Used by the HTTP route (``POST /extract``) and the CLI standalone mode so
both funnel every write through the same code (D3: one writer, one schema).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from analecta.extraction import extract
from analecta.extraction.assets import AssetDownloader
from analecta.markdown.converter import MarkdownConverter
from analecta.markdown.frontmatter import parse_frontmatter
from analecta.storage.index import EntryRecord

if TYPE_CHECKING:
    from analecta.extraction.core import ExtractedContent
    from analecta.storage.index import VaultIndex
    from analecta.storage.vault import VaultManager


async def extract_to_vault(
    index: VaultIndex,
    vault: VaultManager,
    url: str,
    extract_fn: Callable[[str], Awaitable[ExtractedContent]] | None = None,
) -> EntryRecord:
    """Run the full extraction pipeline for *url* and persist the result.

    Steps: extract → download assets → convert to Markdown → write vault
    file → index entry (+ FTS, backlinks).

    Args:
        index: Vault index singleton (the single writer).
        vault: VaultManager for the configured vault path.
        url: Target URL.
        extract_fn: Extraction coroutine override (tests); defaults to
            :func:`analecta.extraction.extract`.

    Returns:
        The freshly created entry.

    Raises:
        NotImplementedError: Unsupported source type (extractor contract).
        analecta.extraction.core.ExtractionError: Extraction failed.
        sqlite3.IntegrityError: URL already in the vault.
    """
    fn = extract_fn or extract
    await asyncio.to_thread(vault.ensure_dirs)

    created_dt = datetime.now(tz=UTC)
    created_at = created_dt.isoformat()

    content = await fn(url)

    page_path = vault.page_path(content.title, created_dt)
    slug = page_path.stem
    content.html = await AssetDownloader().process(
        content.html,
        slug,
        vault.vault_path,
        base_url=content.url,
    )

    markdown = MarkdownConverter().convert(content, created_at)
    file_path = await asyncio.to_thread(
        vault.write_page, markdown, content.title, created_dt
    )

    entry = EntryRecord(
        title=content.title,
        url=url,
        file_path=str(file_path),
        source_type=content.source_type,
        created_at=created_at,
        updated_at=created_at,
    )
    entry_id = await asyncio.to_thread(index.add_entry, entry)

    await asyncio.to_thread(index.update_fts_content, entry_id, content.title, markdown)
    await asyncio.to_thread(index.index_backlinks, entry_id)

    result = await asyncio.to_thread(index.get_entry, entry_id)
    assert result is not None
    return result


@dataclass(frozen=True)
class _DeprecatedSynthesis:
    """SQL pre-filter record for the standalone deprecated-synthesis scan.

    R2-002: a typed shape instead of the former ``SimpleNamespace`` so
    attribute drift is caught by the static check. Attached mode feeds
    full ``EntryRecord`` objects instead; the scan consumes only the
    shared ``title``/``file_path`` attributes.
    """

    title: str
    file_path: str


def _page_frontmatter(
    record: EntryRecord | _DeprecatedSynthesis,
) -> dict[str, object] | None:
    """Parse a page's frontmatter dict, ``None`` if unreadable or not one.

    The file read stays local; the frontmatter parse itself is the shared
    public parser :func:`analecta.markdown.frontmatter.parse_frontmatter`.
    """
    try:
        text = Path(record.file_path).read_text(encoding="utf-8")
    except OSError, UnicodeDecodeError:
        return None
    return parse_frontmatter(text)


def _cited_resources(data: dict[str, object]) -> list[str]:
    """Vault-relative resources cited by a synthesis's frontmatter.

    Collects the ``resource`` string of every entry of both
    ``sources[]`` and ``sources_basis[]`` (A-T4-5 checks both lists;
    ``sources_basis`` is a superset of the citations in ``sources[]``).
    """
    out: list[str] = []
    for key in ("sources", "sources_basis"):
        cited = data.get(key)
        if not isinstance(cited, list):
            continue
        out += [
            item["resource"]
            for item in cited
            if isinstance(item, dict) and isinstance(item.get("resource"), str)
        ]
    return out


def deprecation_collision_warnings(index: VaultIndex, file_path: str) -> list[str]:
    """Warn on a re-extraction reusing a filename a deprecated synthesis cites.

    S9. A same-day re-extraction of a deleted capture can land on the same
    ``YYYY-MM-DD-`` filename the old capture had. Deprecated syntheses
    citing that path (their frontmatter ``sources[]``/``sources_basis``
    resource) keep pointing at the new entry's file while staying stale
    (S10) and deprecated (S6 — revival is never automatic), so the
    person is warned. The re-extraction itself is a non-error condition:
    nothing is un-deprecated and no automatic revival happens.

    The candidate set is bounded by index availability. Standalone mode
    pre-filters by the derived SQL ``deprecated = 1`` column — only
    deprecated syntheses can ever warn (S5), so fresh synthesis pages are
    never read or parsed — while attached mode (no ``_conn`` reachable)
    keeps the full ``list_entries`` scan.

    Args:
        index: Vault index singleton (single writer).
        file_path: Absolute path of the freshly written entry.

    Returns:
        One warning per citing deprecated synthesis, each naming the
        collision filename and the citing synthesis title. Empty when no
        deprecated synthesis cites the filename.
    """
    filename = Path(file_path).name
    warnings: list[str] = []
    # Standalone pre-filter (S5, the ``_deprecated_synthesis_paths``
    # pattern): ``getattr`` keeps basedpyright clean — ``_conn`` exists
    # only in standalone mode.
    conn = getattr(index, "_conn", None)
    records: list[_DeprecatedSynthesis | EntryRecord]
    if conn is not None:
        records = [
            _DeprecatedSynthesis(title=row["title"], file_path=row["file_path"])
            for row in conn.execute(
                "SELECT title, file_path FROM entries"
                " WHERE source_type = 'synthesis' AND deprecated = 1"
            ).fetchall()
        ]
    else:
        records = list(index.list_entries(source_type="synthesis"))
    for record in records:
        data = _page_frontmatter(record)
        # Frontmatter truth (S2): the derived ``deprecated`` flag mirrors
        # ``status: deprecated``; parsing the page keeps this independent
        # of flag staleness.
        if data is None or data.get("status") != "deprecated":
            continue
        if not any(Path(r).name == filename for r in _cited_resources(data)):
            continue
        warnings.append(
            f"re-extraction reused filename '{filename}', cited by deprecated"
            f" synthesis '{record.title}': its path citation stays stale"
            " until deliberate revival; nothing was un-deprecated"
        )
    return warnings

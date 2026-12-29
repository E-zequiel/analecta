"""First-class synthesis entries (owner decision D10).

A synthesis is an app entry like any capture — indexed by FTS, backlinks, and
the graph — but its content is bot-produced: it cites the capture entries it
synthesizes via OKF ``sources[]``, carries ``type: synthesis`` in its
frontmatter, and uses the synthetic URL ``analecta://synthesis/<slug>``. The
DB discriminator is ``source_type='synthesis'`` (no migration needed; the
four capture origins are untouched).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from analecta.markdown.frontmatter import (
    FM_BLOCK,
    FrontmatterSyntaxError,
    body_sha16,
    merge_frontmatter,
    parse_frontmatter,
    parse_frontmatter_raw_lenient,
)
from analecta.storage.index import EntryRecord
from analecta.storage.page_io import publish_page_atomic
from analecta.storage.vault import VaultManager

if TYPE_CHECKING:
    from analecta.storage.index import VaultIndex


def _now() -> str:
    return datetime.now(tz=UTC).isoformat()


MISSING_BASIS = ""
"""Basis recorded for a cited capture whose page is unreadable at
synthesis or update time. It never matches a real body hash, so the
source is reported stale as soon as its page exists and can be read."""


def create_synthesis_entry(
    index: VaultIndex,
    vault: VaultManager,
    *,
    title: str,
    body: str,
    source_entries: list[EntryRecord],
    generated_by: str,
    created_at: str | None = None,
) -> int:
    """Create a first-class synthesis entry (file + DB row + indexes).

    Args:
        index: Vault index singleton (single writer).
        vault: Vault manager used to write the page.
        title: Human-readable synthesis title; also drives the filename slug.
        body: Markdown body of the synthesis (wikilinks/hashtags allowed).
        source_entries: Capture entries this synthesis derives from; each
            becomes an OKF ``sources[]`` entry pointing at the capture's
            vault-relative page path.
        generated_by: OKF actor convention id of the producing bot
            (``<producer>/<version>`` or ``process:<id>``).
        created_at: Creation timestamp (ISO 8601); defaults to now.

    Returns:
        The new entry's database row id.

    Raises:
        sqlite3.IntegrityError: If the synthesis slug already exists
            (``entries.url`` UNIQUE).
    """
    created = created_at or _now()
    created_dt = datetime.fromisoformat(created)
    page_path = vault.page_path(title, created_dt)
    # The URL slug has no date prefix; the filename does (vault convention).
    slug = re.sub(r"^\d{4}-\d{2}-\d{2}-", "", page_path.stem)
    url = f"analecta://synthesis/{slug}"

    sources, sources_basis = _sources_frontmatter(source_entries)
    data: dict[str, object] = {
        "type": "synthesis",
        "title": title,
        "url": url,
        "source_type": "synthesis",
        "created_at": created,
        "tags": [],
        "read_state": "unread",
        "generated": {"by": generated_by, "at": created},
        "sources": sources,
        "sources_basis": sources_basis,
    }
    frontmatter = f"---\n{yaml.dump(data, allow_unicode=True, sort_keys=False)}---\n"
    markdown = f"{frontmatter}\n{body}\n"
    vault.write_page(markdown, title, created_dt)

    entry = EntryRecord(
        title=title,
        url=url,
        file_path=str(page_path),
        source_type="synthesis",
        created_at=created,
        updated_at=created,
    )
    eid = index.add_entry(entry)
    index.update_fts_content(eid, title, markdown)
    index.index_backlinks(eid)
    return eid


def update_synthesis_entry(
    index: VaultIndex,
    record: EntryRecord,
    *,
    body: str,
    source_entries: list[EntryRecord],
    generated_by: str | None = None,
) -> None:
    """Regenerate an existing synthesis in place.

    Keeps the page path, URL slug, database row id, and title; refreshes
    the body, ``sources[]`` and ``sources_basis[]`` (rewritten together,
    in *source_entries* order, each basis being the cited capture's
    current body hash, D9 convention), and ``generated`` metadata:
    ``generated.at`` is bumped to now and ``generated.by`` is replaced
    only when *generated_by* is given. FTS content and backlink refs are
    re-derived from the rewritten page. The recorded summary is fully
    cleared — frontmatter keys and mirrored DB columns — so a new body
    never lingers with a stale summary, and the DB row's ``updated_at``
    is bumped to now.

    The page is rewritten atomically: the new markdown is written to a
    temporary file in the page's directory and published with a single
    ``os.replace``, so a reader never observes a half-written page. The
    three derived-state mutations (summary clearing with its
    ``updated_at`` bump, FTS content, backlink refs) then land in one
    database transaction. The rename→commit gap is the remaining
    non-atomic step: a crash between them leaves FTS/backlinks derived
    from the previous page revision, which
    :meth:`VaultIndex.reconcile_stale_entries` re-derives from the page.

    When the page's frontmatter parses as a dict it is preserved as the
    base of the rewrite, even if its ``type`` was hand-edited away from
    ``synthesis`` — the DB row already proved the entry is a synthesis;
    only unparseable frontmatter rebuilds from DB defaults. Canonical
    keys (``title``/``url``/``source_type``/``created_at``/``tags``/
    ``read_state``/``generated``/``sources[]``/``sources_basis``) are
    normalized from the DB row and new values (a hand-edited
    non-``synthesis`` ``type`` is carried through), so any extra keys
    the page carried (e.g. ``status``, custom keys) survive the
    rewrite — per S23, as-is with their stored formatting, while the
    keys the update emits are written canonically.

    Args:
        index: Vault index singleton (single writer).
        record: The synthesis row to regenerate; its ``file_path`` is
            rewritten at the same path.
        body: New markdown body of the synthesis.
        source_entries: New citation set, in the requested order.
        generated_by: OKF actor id to record in ``generated.by``;
            ``None`` keeps the existing actor.
    """
    now = _now()
    page_path = Path(record.file_path)
    # Any parseable frontmatter dict is preserved as the rewrite base,
    # even with a hand-edited ``type`` — the DB row already proved the
    # entry is a synthesis. Only unparseable frontmatter rebuilds from
    # DB defaults. The rewrite merges per S23: the keys the update
    # emits are written canonically while values it does not change are
    # carried through as-is, and detectable OKF §4 violations in the
    # carried content are normalized (duplicate keys collapse to the
    # last occurrence, local custom YAML tags are dropped).
    try:
        raw_fm = _read_raw_frontmatter(record)
        existing = parse_frontmatter_raw_lenient(raw_fm) if raw_fm is not None else None
    except FrontmatterSyntaxError:
        raw_fm = None
        existing = None
    base: dict[str, object] = existing if existing is not None else {}
    updates: dict[str, object] = {}
    if "type" not in base:
        updates["type"] = "synthesis"
    updates["title"] = record.title
    updates["url"] = record.url
    updates["source_type"] = "synthesis"
    if not isinstance(base.get("created_at"), str):
        updates["created_at"] = record.created_at
    if "tags" not in base:
        updates["tags"] = []
    if "read_state" not in base:
        updates["read_state"] = record.read_state
    generated = base.get("generated")
    generated = dict(generated) if isinstance(generated, dict) else {}
    generated["at"] = now
    if generated_by is not None:
        generated["by"] = generated_by
    elif "by" not in generated:
        generated["by"] = ""
    updates["generated"] = generated
    updates["sources"], updates["sources_basis"] = _sources_frontmatter(source_entries)
    # The recorded summary never survives a body rewrite — drop the
    # frontmatter keys and null the mirrored DB columns.
    new_fm = merge_frontmatter(
        raw_fm if raw_fm is not None else "",
        updates=updates,
        removals=("summary", "summary_basis"),
    )
    markdown = f"---\n{new_fm}---\n\n{body}\n"
    # Publish the complete new page through a sibling temp file + atomic
    # rename; a crash mid-write never leaves a truncated page behind.
    publish_page_atomic(page_path, markdown)
    assert record.id is not None
    index.clear_summary_and_reindex(record.id, record.title, markdown)


def _sources_frontmatter(
    source_entries: list[EntryRecord],
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Build the ``sources[]`` / ``sources_basis[]`` frontmatter lists.

    Each cited capture contributes one ``sources[]`` entry (its
    vault-relative page resource and title) and one index-aligned
    ``sources_basis[]`` entry whose ``basis`` is the capture's current
    post-frontmatter body hash (D9 convention) at synthesis/update time.
    The two lists share *source_entries* order and are always rewritten
    together, so no cited source is ever left without a verifiable basis.

    Args:
        source_entries: Cited capture entries, in citation order.

    Returns:
        The ``(sources, sources_basis)`` frontmatter lists.
    """
    sources = [
        {"resource": f"/pages/{Path(e.file_path).name}", "title": e.title}
        for e in source_entries
    ]
    sources_basis = [
        {"resource": f"/pages/{Path(e.file_path).name}", "basis": _capture_basis(e)}
        for e in source_entries
    ]
    return sources, sources_basis


def _capture_basis(entry: EntryRecord) -> str:
    """Body hash (D9 convention) of a cited capture page as stored on disk."""
    try:
        text = Path(entry.file_path).read_text(encoding="utf-8")
    except OSError, UnicodeDecodeError:
        return MISSING_BASIS
    return body_sha16(text)


def _read_raw_frontmatter(record: EntryRecord) -> str | None:
    """Return a page's raw frontmatter YAML text, ``None`` if unreadable.

    ``None`` covers an unreadable file and a page without a frontmatter
    block; a block that exists but cannot be parsed syntactically is
    returned as-is and left for the lenient parser to reject.
    """
    try:
        text = Path(record.file_path).read_text(encoding="utf-8")
    except OSError, UnicodeDecodeError:
        return None
    m = FM_BLOCK.match(text)
    return m.group(2) if m else None


def _page_frontmatter(record: EntryRecord) -> dict[str, object] | None:
    """Parse a page's frontmatter dict, ``None`` if unparseable or not a dict.

    The file read stays local; the frontmatter parse itself is the shared
    public parser :func:`analecta.markdown.frontmatter.parse_frontmatter`.
    Deliberately does not inspect ``type``: callers decide whether the
    page qualifies (e.g. :func:`_synthesis_frontmatter` keeps returning
    ``None`` for non-synthesis pages), while the update path takes the
    raw dict so a hand-edited ``type`` never discards the page's extra
    keys.
    """
    try:
        text = Path(record.file_path).read_text(encoding="utf-8")
    except OSError, UnicodeDecodeError:
        return None
    return parse_frontmatter(text)


def _synthesis_frontmatter(record: EntryRecord) -> dict[str, object] | None:
    """Parse the frontmatter of a synthesis page, ``None`` if not one."""
    data = _page_frontmatter(record)
    if data is None or data.get("type") != "synthesis":
        return None
    return data


def _synthesis_source_resources(synth: EntryRecord) -> list[str]:
    """Return the ``sources[].resource`` list of a synthesis page."""
    data = _synthesis_frontmatter(synth)
    if data is None:
        return []
    sources = data.get("sources", [])
    if not isinstance(sources, list):
        return []
    return [
        s["resource"]
        for s in sources
        if isinstance(s, dict) and isinstance(s.get("resource"), str)
    ]


def _resource_path(record: EntryRecord, resource: str) -> Path | None:
    """Resolve a vault-relative ``/pages/<file>.md`` resource to a path.

    Returns ``None`` when the resolved path escapes the vault's
    ``pages/`` directory (frontmatter-supplied ``..`` segments). Callers
    treat such a resource as stale and must never read the file it
    points at — it lies outside the vault.
    """
    pages_dir = Path(record.file_path).parent
    vault_root = pages_dir.parent if pages_dir.name == "pages" else pages_dir
    resolved = (vault_root / resource.lstrip("/")).resolve()
    if not resolved.is_relative_to(pages_dir.resolve()):
        return None
    return resolved


def synthesis_stale_sources(record: EntryRecord) -> list[str]:
    """Return the cited sources of *record* that are stale.

    A cited source is stale when its page no longer exists, when its current
    post-frontmatter body hash differs from the ``basis`` recorded in the
    synthesis page's ``sources_basis`` frontmatter (the single source of
    truth; never the database), when the resource resolves outside the
    vault's ``pages/`` directory (stale on the resource string alone; the
    outside file is never read), or when it lacks a matching
    ``sources_basis`` entry (legacy or hand-edited frontmatter —
    unverifiable):

    - A nonempty ``sources[]`` with an absent or empty ``sources_basis``
      (legacy or hand-edited frontmatter) is stale wholesale: every cited
      resource is returned, since none is verifiable.
    - A ``sources[]`` entry without a matching ``sources_basis`` resource
      is reported stale; an entry *with* a matching basis keeps the usual
      hash-drift / missing-file decision. A synthesis with no sources at
      all is fresh (nothing to verify).

    ``sources_basis`` entries whose resource does not appear in
    ``sources[]`` are verified too (hash drift and missing file make
    them stale): the check runs over the whole ``sources_basis`` list,
    a superset of the citations in ``sources[]``.

    Args:
        record: The synthesis entry record to inspect.

    Returns:
        The ``sources[].resource`` strings that are stale, in frontmatter
        order, without duplicates. Empty list means fresh. Non-synthesis
        records or unreadable frontmatter yield an empty list.
    """
    data = _synthesis_frontmatter(record)
    if data is None:
        return []
    sources = data.get("sources", [])
    if not isinstance(sources, list):
        return []
    source_resources = [
        s["resource"]
        for s in sources
        if isinstance(s, dict) and isinstance(s.get("resource"), str)
    ]
    if not source_resources:
        return []
    basis_entries = data.get("sources_basis", [])
    if not isinstance(basis_entries, list):
        basis_entries = []
    basis_map: dict[str, str] = {}
    for item in basis_entries:
        if not isinstance(item, dict):
            continue
        resource = item.get("resource")
        basis = item.get("basis")
        if isinstance(resource, str) and isinstance(basis, str):
            basis_map[resource] = basis
    if not basis_map:
        # Legacy/hand-edited frontmatter: cited but unverifiable wholesale.
        return list(dict.fromkeys(source_resources))
    stale: list[str] = []
    checked: set[str] = set()

    def _check(resource: str, basis: str) -> None:
        checked.add(resource)
        path = _resource_path(record, resource)
        if path is None:
            # Escapes pages/ containment: stale on the resource string
            # alone, without reading the file outside the vault.
            stale.append(resource)
            return
        try:
            text = path.read_text(encoding="utf-8")
        except OSError, UnicodeDecodeError:
            stale.append(resource)
            return
        if body_sha16(text) != basis:
            stale.append(resource)

    # Pairing-driven check: every cited source is decided by its matching
    # basis entry (hash drift / missing file) or reported as uncovered.
    for resource in source_resources:
        if resource in checked:
            continue
        basis = basis_map.get(resource)
        if basis is None:
            checked.add(resource)
            stale.append(resource)
        else:
            _check(resource, basis)
    # Basis entries outside sources[] keep their original staleness check.
    for item in basis_entries:
        if not isinstance(item, dict):
            continue
        resource = item.get("resource")
        basis = item.get("basis")
        if (
            not isinstance(resource, str)
            or not isinstance(basis, str)
            or resource in checked
        ):
            continue
        _check(resource, basis)
    return list(dict.fromkeys(stale))


def synthesis_staleness(record: EntryRecord) -> list[str]:
    """Classify a synthesis's staleness, including its own page's health.

    :func:`synthesis_stale_sources` only verifies the cited sources, so a
    synthesis whose own page is missing, unreadable, or unparseable would
    silently classify as fresh there. This is the full classification
    shared by every staleness surface (the ``synthesize --stale`` report
    and ``index`` marking): when the synthesis's own page cannot be read
    and parsed, the synthesis is unverifiable and therefore stale, named
    by its own page resource (``/pages/<file>.md``); otherwise the
    cited-source verdict of :func:`synthesis_stale_sources` applies.

    Args:
        record: The synthesis entry record to inspect.

    Returns:
        The stale resources to report, in frontmatter order. Empty list
        means fresh.
    """
    if not record.file_path:
        return []
    if _page_frontmatter(record) is None:
        return [f"/pages/{Path(record.file_path).name}"]
    return synthesis_stale_sources(record)


def find_citing_syntheses(index: VaultIndex, entry: EntryRecord) -> list[EntryRecord]:
    """Find synthesis entries whose ``sources[]`` cite *entry*'s page.

    Matching is by vault-relative page resource (``/pages/<file>.md``), the
    same shape ``create_synthesis_entry`` writes.

    Args:
        index: Vault index singleton.
        entry: The entry whose citations are searched.

    Returns:
        The synthesis ``EntryRecord`` objects citing it.
    """
    target = f"/pages/{Path(entry.file_path).name}"
    out: list[EntryRecord] = []
    for record in index.list_entries():
        if record.source_type != "synthesis" or record.id == entry.id:
            continue
        if target in _synthesis_source_resources(record):
            out.append(record)
    return out


class SynthesisDeprecationError(RuntimeError):
    """A citing synthesis page cannot be rewritten to deprecated state.

    Raised when the page cannot be read, or its frontmatter cannot be
    parsed as a dict, so the ``status: deprecated`` key cannot be added
    while preserving every other key. Abort semantics (owner-ratified
    A3): callers must treat this as fatal for the whole deletion and
    retry later — syntheses already rewritten stay marked (retryable
    partial state).
    """


def deprecate_syntheses_for_entry(index: VaultIndex, entry: EntryRecord) -> None:
    """Deprecate the synthesis entries citing *entry* (owner decision C).

    Replaces the old D13 cascade deletion: deleting a capture no longer
    deletes the syntheses citing it. Each citing synthesis's page gains
    ``status: deprecated`` in its frontmatter — every other frontmatter
    key and the body are preserved — and the page rewrite is atomic
    (sibling temp file + a single ``os.replace``). Database rows are
    preserved. The derived ``deprecated`` flag is then written through
    (page rewrite first, flag second — flag-safe window) so SQL consumers
    see the state immediately; the next reconcile pass re-derives it from
    the page anyway.

    Abort semantics (owner-ratified A3): if any deprecation rewrite
    fails, the exception propagates and the caller must abort the whole
    deletion — the capture row, page, and assets survive untouched, and
    syntheses already rewritten stay marked (retryable partial state).
    The truth of deprecation is the page frontmatter (S17): a rewrite
    that fails or is interrupted leaves the synthesis unmarked, and
    reconcile cannot infer the deprecation after the fact.

    Unidirectional by construction: a synthesis is never cited by another
    synthesis in v1 (single-source), so passing a synthesis is a no-op —
    deleting one never touches its capture.

    Args:
        index: Vault index singleton (single writer).
        entry: The entry whose citing syntheses are deprecated.

    Raises:
        SynthesisDeprecationError: If a citing synthesis's page cannot be
            read or rewritten preserving its frontmatter. The deletion
            must be aborted (A3); syntheses already rewritten stay marked.
        OSError: If the atomic page rewrite itself fails. Same abort
            semantics; any sibling temp file is cleaned up.
    """
    for synth in find_citing_syntheses(index, entry):
        if synth.id is None:
            continue
        _deprecate_synthesis_page(synth)
        index.set_deprecated(synth.id, True)


def _deprecate_synthesis_page(record: EntryRecord) -> None:
    """Rewrite a synthesis page with ``status: deprecated`` frontmatter.

    The rewrite merges per S23: ``status: deprecated`` is emitted as
    canonical YAML while every other frontmatter value is carried
    through as-is (stored quoting and flow style survive verbatim),
    detectable OKF §4 violations in the carried content are normalized
    (duplicate keys collapse to the last occurrence, local custom YAML
    tags are dropped), and the body is preserved byte-for-byte.
    Published atomically: the new markdown is written to a sibling temp
    file and published with a single ``os.replace`` — bound through the
    ``os`` module attribute, never ``from os import replace`` — so a
    reader never observes a half-written page and the injection seam
    used by the crash-window tests holds.

    Args:
        record: The synthesis row whose page is deprecated.

    Raises:
        SynthesisDeprecationError: If the page cannot be read, its
            frontmatter cannot be parsed syntactically, or it is not a
            mapping.
        OSError: If the temp-file write or the atomic rename fails.
    """
    page_path = Path(record.file_path)
    try:
        text = page_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise SynthesisDeprecationError(
            f"Cannot read synthesis page {page_path}: {exc}"
        ) from exc
    m = FM_BLOCK.match(text)
    if m is None:
        raise SynthesisDeprecationError(
            f"Synthesis page {page_path} has no frontmatter block; "
            "cannot add 'status: deprecated' preserving the other keys"
        )
    try:
        parsed = parse_frontmatter_raw_lenient(m.group(2))
    except FrontmatterSyntaxError as exc:
        raise SynthesisDeprecationError(
            f"Cannot parse frontmatter of synthesis page {page_path}: {exc}"
        ) from exc
    if parsed is None:
        raise SynthesisDeprecationError(
            f"Frontmatter of synthesis page {page_path} is not a mapping; "
            "cannot add 'status: deprecated' preserving the other keys"
        )
    try:
        new_fm = merge_frontmatter(m.group(2), updates={"status": "deprecated"})
    except FrontmatterSyntaxError as exc:  # pragma: no cover — already parsed
        raise SynthesisDeprecationError(
            f"Cannot parse frontmatter of synthesis page {page_path}"
        ) from exc
    markdown = f"---\n{new_fm}---\n{text[m.end() :]}"
    # Publish the complete new page through a sibling temp file + atomic
    # rename; a crash mid-write never leaves a truncated page behind.
    publish_page_atomic(page_path, markdown)

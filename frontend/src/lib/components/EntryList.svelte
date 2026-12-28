<script lang="ts">
	import type { Entry } from '#lib/api/client';
	import { navigateInTab, openEntryTab } from '#lib/stores/tabs';
	import { showContextMenu } from '#lib/stores/contextMenu';
	import { tooltip } from '#lib/actions/tooltip';
	import { fromAction } from 'svelte/attachments';
	import { Eye, EyeClosed, Bookmark, Gem, ChartNetwork } from '@lucide/svelte';

	const {
		entries,
		loading = false,
		onitemclick,
		showStatusLabel = false,
		compact = false,
	}: {
		entries: Entry[];
		loading?: boolean;
		onitemclick?: (entry: Entry) => void;
		showStatusLabel?: boolean;
		compact?: boolean;
	} = $props();

	const sourceColors: Record<string, string> = {
		article: 'var(--accent)',
		youtube: 'var(--red)',
		substack: 'var(--accent-warm)',
		x: 'var(--fg-muted)',
	};

	function formatDate(iso: string): string {
		return new Date(iso).toLocaleDateString(undefined, {
			year: 'numeric',
			month: 'short',
			day: 'numeric',
		});
	}
</script>

<div class="entry-list">
	{#if loading}
		<p class="hint">Loading…</p>
	{:else if entries.length === 0}
		<p class="hint">No entries found.</p>
	{:else}
		{#each entries as entry (entry.id)}
			{#if onitemclick}
				<div
					class={['entry-row', 'selectable', compact && 'compact']}
					role="button"
					tabindex="0"
					onclick={() => navigateInTab(entry.id, entry.title, entry.source_type)}
					onkeydown={(e) => {
						if (e.key === 'Enter' || e.key === ' ') {
							e.preventDefault();
							navigateInTab(entry.id, entry.title, entry.source_type);
						}
					}}
					oncontextmenu={(e) => showContextMenu(e, entry)}
				>
					<div class="entry-body">
						<div class="entry-top">
							<span class="entry-title">{entry.title}</span>
						</div>
						{#if entry.summary}
							<div class="entry-summary">{entry.summary}</div>
						{/if}
						<div class="entry-meta">
							<span class="entry-date">{formatDate(entry.created_at)}</span>
							{#if showStatusLabel}
								<span class="entry-status entry-status-{entry.read_state}">
									{#if entry.read_state === 'read'}
										<Eye size={15} />
									{:else}
										<EyeClosed size={15} />
									{/if}
								</span>
							{/if}
							{#if entry.flags.includes('bookmark')}
								<span class="entry-badge entry-badge-bookmark"><Bookmark size={15} /></span>
							{/if}
							{#if entry.flags.includes('gem')}
								<span class="entry-badge entry-badge-gem"><Gem size={15} /></span>
							{/if}
							{#each entry.tags as tag (tag)}
								<span class="entry-tag">#{tag}</span>
							{/each}
						</div>
					</div>
					<div class="entry-controls">
						<span
							class="entry-source"
							style:color={sourceColors[entry.source_type] ?? 'var(--fg-muted)'}
						>
							{entry.source_type}
						</span>
						<button
							class="view-btn"
							{@attach fromAction(tooltip, () => 'View graph')}
							onclick={(e) => {
								e.stopPropagation();
								onitemclick!(entry);
							}}
						>
							<ChartNetwork size={15} />
						</button>
					</div>
				</div>
			{:else}
				<button
					class={['entry-row', compact && 'compact']}
					onclick={() => navigateInTab(entry.id, entry.title, entry.source_type)}
					onmousedown={(e) => {
						if (e.button === 1) {
							e.preventDefault();
							openEntryTab(entry.id, entry.title, true, entry.source_type);
						}
					}}
					oncontextmenu={(e) => showContextMenu(e, entry)}
				>
					<div class="entry-body">
						<div class="entry-top">
							<span class="entry-title">{entry.title}</span>
						</div>
						{#if entry.summary}
							<div class="entry-summary">{entry.summary}</div>
						{/if}
						<div class="entry-meta">
							<span class="entry-date">{formatDate(entry.created_at)}</span>
							{#if showStatusLabel}
								<span class="entry-status entry-status-{entry.read_state}">
									{#if entry.read_state === 'read'}
										<Eye size={15} />
									{:else}
										<EyeClosed size={15} />
									{/if}
								</span>
							{/if}
							{#if entry.flags.includes('bookmark')}
								<span class="entry-badge entry-badge-bookmark"><Bookmark size={15} /></span>
							{/if}
							{#if entry.flags.includes('gem')}
								<span class="entry-badge entry-badge-gem"><Gem size={15} /></span>
							{/if}
							{#each entry.tags as tag (tag)}
								<span class="entry-tag">#{tag}</span>
							{/each}
						</div>
					</div>
					<div class="entry-controls">
						<span
							class="entry-source"
							style:color={sourceColors[entry.source_type] ?? 'var(--fg-muted)'}
						>
							{entry.source_type}
						</span>
					</div>
				</button>
			{/if}
		{/each}
	{/if}
</div>

<style>
	.entry-list {
		display: flex;
		flex-direction: column;
	}

	.hint {
		padding: 2rem 1.25rem;
		color: var(--fg-muted);
		font-size: var(--font-size-sublabel);
		font-style: italic;
	}

	.entry-row {
		position: relative;
		display: flex;
		align-items: center;
		width: 100%;
		padding: 12px 20px;
		border: none;
		border-bottom: 1px solid var(--border);
		background: transparent;
		cursor: pointer;
		text-align: left;
		font-family: inherit;
		transition: background 0.1s;
	}

	.entry-row.compact .entry-body {
		padding-right: 7.76rem;
	}

	.entry-row:hover {
		background: var(--bg-highlight);
	}

	.entry-body {
		flex: 1;
		min-width: 0;
	}

	.entry-top {
		display: flex;
		margin-bottom: 4px;
	}

	.entry-title {
		flex: 1;
		font-size: var(--font-size-label);
		font-weight: 600;
		color: var(--fg);
		line-height: 1.4;
	}

	.entry-source {
		display: flex;
		align-items: center;
		justify-content: center;
		flex-shrink: 0;
		padding: 2px 7px;
		border-radius: 3px;
		background: var(--bg-alt);
		border: 1px solid var(--border);
		font-size: 0.68rem;
	}

	.entry-meta {
		display: flex;
		gap: 8px;
		align-items: center;
		flex-wrap: wrap;
	}

	.entry-date {
		font-size: 0.68rem;
		color: var(--fg-muted);
	}

	.entry-summary {
		font-size: 12px;
		color: var(--fg-muted);
		display: -webkit-box;
		line-clamp: 2;
		-webkit-line-clamp: 2;
		-webkit-box-orient: vertical;
		overflow: hidden;
		margin: 2px 0 0;
	}

	.entry-status,
	.entry-badge {
		display: inline-flex;
		align-items: center;
	}

	.entry-status-read {
		color: var(--yellow);
	}

	.entry-status-unread {
		color: var(--fg-muted);
	}

	.entry-badge-bookmark {
		color: var(--magenta);
	}

	.entry-badge-gem {
		color: var(--cyan);
	}

	.entry-tag {
		font-size: 0.62rem;
		color: var(--fg-muted);
		padding: 1px 5px;
		border-radius: 3px;
		background: var(--bg-alt);
		border: 1px solid var(--border);
	}

	.view-btn {
		display: flex;
		align-items: center;
		justify-content: center;
		flex-shrink: 0;
		padding: 6px;
		background: none;
		border: 1px solid var(--border);
		border-radius: 4px;
		color: var(--fg-muted);
		cursor: pointer;
		transition:
			color 0.12s,
			border-color 0.12s;
	}

	.view-btn:hover {
		color: var(--accent);
		border-color: var(--accent-dark);
	}

	.entry-controls {
		display: flex;
		align-items: center;
		gap: 8px;
		flex-shrink: 0;
		margin-left: 8px;
	}

	.entry-row.compact .entry-controls {
		position: absolute;
		right: 7px;
		bottom: 7px;
		margin-left: 0;
	}
</style>

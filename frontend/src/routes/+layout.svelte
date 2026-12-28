<script lang="ts">
	import '../app.css';
	import { onMount, untrack } from 'svelte';
	import { get } from 'svelte/store';
	import { afterNavigate } from '$app/navigation';
	import {
		getSidecarPort,
		onSidecarReady,
		onDeepLink,
		getInitialDeepLink,
		checkUpdate,
		onUpdateAvailable,
		notify,
		updateVaultScope,
		setCloseToTray,
		onWindowMaximized,
		windowIsMaximized,
		getSessionToken,
	} from '#lib/platform';
	import { port, sessionToken } from '#lib/stores/sidecar';
	import { entryAddedTick, entryChangedTick, vaultRescannedTick } from '#lib/stores/sse';
	import {
		sidebarCollapsed,
		sidebarWidth,
		searchOpen,
		shortcutsOpen,
		rightSidebarOpen,
		rightSidebarWidth,
		pasteUrlSignal,
		selectedTag,
		sidebarTagPreview,
		dashboardPreviewEntryId,
	} from '#lib/stores/ui';
	import {
		tabs,
		activeTabId,
		activateTab,
		closeTab,
		openEntryTab,
		syncActiveTabFromPath,
		restoreTabsFromConfig,
		saveTabs,
		navigateInSectionTab,
	} from '#lib/stores/tabs';
	import { pkm, config as configApi, system as systemApi } from '#lib/api/client';
	import { applyFont } from '#lib/font';
	import SidecarLoadingScreen from '#lib/components/SidecarLoadingScreen.svelte';
	import Sidebar from '#lib/components/Sidebar.svelte';
	import TitleBar from '#lib/components/TitleBar.svelte';
	import RightSidebar from '#lib/components/RightSidebar.svelte';
	import ResizeHandles from '#lib/components/ResizeHandles.svelte';
	import SearchDialog from '#lib/components/SearchDialog.svelte';
	import ShortcutsDialog from '#lib/components/ShortcutsDialog.svelte';
	import ContextMenu from '#lib/components/ContextMenu.svelte';
	import UpdateBanner from '#lib/components/UpdateBanner.svelte';

	const { children } = $props();

	const viewerTabs = $derived(
		$tabs
			.filter((t) => t.kind === 'viewer')
			.map((t) => ({ id: t.id, title: t.title, sourceType: t.sourceType, entryId: t.entryId }))
	);

	const activeViewerEntryId = $derived(
		(() => {
			const tab = $tabs.find((t) => t.id === $activeTabId);
			return tab?.kind === 'viewer' ? (tab.entryId ?? null) : null;
		})()
	);

	const resolvedEntryId = $derived(activeViewerEntryId ?? $dashboardPreviewEntryId);

	$effect(() => {
		if (activeViewerEntryId !== null) {
			sidebarTagPreview.set(null);
			selectedTag.set(null);
			dashboardPreviewEntryId.set(null);
		}
	});

	$effect(() => {
		if ($selectedTag !== null) sidebarTagPreview.set(null);
	});

	let timedOut = $state(false);
	let isFirstRun = $state(true);
	let pendingDeepLink = $state<string | null>(null);
	let pendingUpdateVersion = $state<string | null>(null);
	let isResizing = $state(false);
	let maximized = $state(false);
	let rescanInFlight = false;

	async function triggerRescan() {
		if (rescanInFlight) return;
		rescanInFlight = true;
		try {
			const { updated } = await systemApi.rescan();
			await notify(
				'Analecta',
				updated === 0
					? 'No entries needed updating.'
					: `Updated ${updated} ${updated === 1 ? 'entry' : 'entries'}.`
			);
		} catch {
			// Vault rescan failures are non-critical from a global shortcut — the
			// Settings page surfaces the same action with visible error handling.
		} finally {
			rescanInFlight = false;
		}
	}

	function startResize(e: PointerEvent) {
		if ($sidebarCollapsed) return;
		e.preventDefault();
		isResizing = true;
		const startX = e.clientX;
		const startWidth = $sidebarWidth;

		function onMove(ev: PointerEvent) {
			sidebarWidth.set(Math.max(160, Math.min(480, startWidth + ev.clientX - startX)));
		}
		function onUp() {
			isResizing = false;
			window.removeEventListener('pointermove', onMove);
			window.removeEventListener('pointerup', onUp);
		}
		window.addEventListener('pointermove', onMove);
		window.addEventListener('pointerup', onUp);
	}

	async function handleDeepLink(rawUrl: string) {
		pendingDeepLink = rawUrl;
	}

	onMount(() => {
		getSessionToken().then((t) => sessionToken.set(t));
		const timeout = setTimeout(() => {
			timedOut = true;
		}, 10_000);

		getSidecarPort()
			.then((p) => {
				clearTimeout(timeout);
				port.set(p);
			})
			.catch(() => {});

		const unlistenSidecar = onSidecarReady((p) => {
			clearTimeout(timeout);
			port.set(p);
		});

		getInitialDeepLink()
			.then((url) => {
				if (url) handleDeepLink(url);
			})
			.catch(() => {});

		const unlistenDeepLink = onDeepLink(handleDeepLink);

		const unlistenUpdate = onUpdateAvailable((info) => {
			const i = info as { version: string };
			pendingUpdateVersion = i.version;
		});

		function handleKey(e: KeyboardEvent) {
			if (e.ctrlKey && e.key === 'b') {
				sidebarCollapsed.update((v) => !v);
				e.preventDefault();
			}
			if (e.altKey && e.key === 'b') {
				rightSidebarOpen.update((v) => !v);
				e.preventDefault();
			}
			if (e.ctrlKey && e.key === 'h') {
				navigateInSectionTab('collecta');
				e.preventDefault();
			}
			if (e.ctrlKey && e.key === 'j') {
				shortcutsOpen.update((v) => !v);
				e.preventDefault();
			}
			if (e.ctrlKey && e.key === 'k') {
				searchOpen.set(true);
				e.preventDefault();
			}
			if (e.ctrlKey && e.key === 'l') {
				pasteUrlSignal.update((n) => n + 1);
				e.preventDefault();
			}
			if (e.ctrlKey && e.key === 'r') {
				e.preventDefault();
				triggerRescan();
			}
			if (e.ctrlKey && e.key === 'Tab') {
				e.preventDefault();
				const allTabs = get(tabs);
				if (allTabs.length < 2) return;
				const idx = allTabs.findIndex((t) => t.id === get(activeTabId));
				const next = e.shiftKey
					? (allTabs.length + idx - 1) % allTabs.length
					: (idx + 1) % allTabs.length;
				activateTab(allTabs[next].id);
			}
		}
		window.addEventListener('keydown', handleKey);

		windowIsMaximized()
			.then((v) => {
				maximized = v;
			})
			.catch(() => {});
		const unlistenMaximized = onWindowMaximized((v) => {
			maximized = v;
		});

		return () => {
			clearTimeout(timeout);
			unlistenSidecar();
			unlistenDeepLink();
			unlistenUpdate();
			unlistenMaximized();
			window.removeEventListener('keydown', handleKey);
		};
	});

	afterNavigate(({ to }) => {
		if (to) syncActiveTabFromPath(to.url.pathname);
	});

	$effect(() => {
		const p = $port;
		const url = pendingDeepLink;
		if (p === null || url === null) return;

		pendingDeepLink = null;
		pkm.parseUrl(url).then((result) => {
			if (result.entry_id !== null) {
				openEntryTab(result.entry_id, `Entry #${result.entry_id}`);
			}
		});
	});

	$effect(() => {
		if ($port === null) return;
		checkUpdate().catch(() => {});
	});

	$effect(() => {
		if ($port === null) return;
		configApi
			.get()
			.then(async (cfg) => {
				isFirstRun = cfg.first_run;
				setCloseToTray(cfg.close_to_tray).catch(() => {});
				if (!cfg.first_run) {
					updateVaultScope(cfg.vault_path).catch(() => {});
					applyFont(
						cfg.font_variant,
						cfg.ui_font_size,
						cfg.reading_font_size,
						cfg.theme,
						cfg.accent_color
					);
					await restoreTabsFromConfig(cfg.open_tab_ids, cfg.active_tab_id);
				}
			})
			.catch(() => {});
	});

	let _saveTimer: ReturnType<typeof setTimeout> | null = null;
	$effect(() => {
		void $tabs;
		void $activeTabId;
		if (isFirstRun) return;
		if (_saveTimer) clearTimeout(_saveTimer);
		_saveTimer = setTimeout(() => untrack(() => saveTabs()), 800);
		return () => {
			if (_saveTimer) clearTimeout(_saveTimer);
		};
	});

	$effect(() => {
		const p = $port;
		if (p === null) return;

		// EventSource cannot set headers (D5): the token travels as ?token=.
		const source = new EventSource(
			`http://localhost:${p}/api/v1/system/events?token=${encodeURIComponent($sessionToken ?? '')}`
		);
		source.addEventListener('message', async (ev) => {
			try {
				const data = JSON.parse(ev.data) as { type: string };
				if (data.type === 'entry_added') {
					entryAddedTick.update((n) => n + 1);
					await notify('Analecta', 'New entry saved.');
				} else if (data.type === 'vault_rescanned') {
					entryChangedTick.update((n) => n + 1);
					vaultRescannedTick.update((n) => n + 1);
				}
			} catch {
				// ignore malformed events
			}
		});

		return () => source.close();
	});
</script>

{#if $port === null}
	<SidecarLoadingScreen {timedOut} />
{:else}
	{#if pendingUpdateVersion}
		<UpdateBanner version={pendingUpdateVersion} />
	{/if}
	<div class={['shell', isResizing && 'resizing']}>
		<TitleBar />
		<div class="workspace">
			<Sidebar />
			{#if !$sidebarCollapsed}
				<div
					class="resize-handle"
					role="separator"
					aria-orientation="vertical"
					aria-label="Resize sidebar"
					onpointerdown={startResize}
					ondblclick={() => sidebarWidth.set(240)}
				></div>
			{/if}
			<main>
				{@render children()}
			</main>
			{#if $rightSidebarOpen}
				<RightSidebar
					entries={viewerTabs}
					activeId={$activeTabId}
					width={$rightSidebarWidth}
					onselect={(id) => activateTab(id)}
					onclose={(id) => closeTab(id)}
					onwidthchange={(w) => rightSidebarWidth.set(w)}
					activeEntryId={resolvedEntryId}
					onbacklinksopen={(id, name) => openEntryTab(id, name)}
				/>
			{/if}
		</div>
	</div>
	<ResizeHandles {maximized} />
	<SearchDialog />
	<ShortcutsDialog />
	<ContextMenu />
{/if}

<style>
	.shell {
		display: flex;
		flex-direction: column;
		height: 100vh;
		overflow: hidden;
	}

	.shell.resizing {
		cursor: col-resize;
		user-select: none;
	}

	.workspace {
		display: flex;
		flex: 1;
		overflow: hidden;
	}

	.resize-handle {
		width: 0;
		flex-shrink: 0;
		cursor: col-resize;
		outline: none;
		position: relative;
		z-index: 1;
	}

	.resize-handle::after {
		content: '';
		position: absolute;
		inset: 0 -4px;
		cursor: col-resize;
		transition: background 0.15s;
	}

	.resize-handle:hover::after,
	.shell.resizing .resize-handle::after {
		background: var(--accent);
		opacity: 0.45;
	}

	main {
		flex: 1;
		overflow-y: auto;
		background: var(--bg);
		container-type: inline-size;
	}
</style>

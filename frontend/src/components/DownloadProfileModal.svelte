<!-- Interactive Download Profile modal for bulk Download All on TV & Anime series. -->
<script lang="ts">
  import type {
    DownloadProfileResolution,
    DownloadProfileStrategy,
  } from '../lib/api';

  export interface DownloadProfileChoice {
    resolution: DownloadProfileResolution;
    strategy: DownloadProfileStrategy;
    prefer_packs: boolean;
    scope: 'all' | 'selected';
  }

  let {
    open = false,
    title,
    seasons,
    selectedSeason = null,
    busy = false,
    onClose,
    onConfirm,
  }: {
    open?: boolean;
    title: string;
    seasons: Array<{ season_number: number; episodes: number[]; label?: string }>;
    selectedSeason?: number | null;
    busy?: boolean;
    onClose: () => void;
    onConfirm: (choice: DownloadProfileChoice) => void | Promise<void>;
  } = $props();

  let resolution = $state<DownloadProfileResolution>('1080p');
  let strategy = $state<DownloadProfileStrategy>('score');
  let preferPacks = $state(true);
  let scope = $state<'all' | 'selected'>('all');

  const hasMultipleSeasons = $derived(seasons.length > 1 && selectedSeason !== null);
  const effectiveSeasons = $derived(
    scope === 'selected' && selectedSeason !== null
      ? seasons.filter((s) => s.season_number === selectedSeason)
      : seasons,
  );
  const totalEpisodes = $derived(
    effectiveSeasons.reduce((acc, row) => acc + row.episodes.length, 0),
  );

  const resolutions: Array<{ value: DownloadProfileResolution; label: string }> = [
    { value: 'any', label: 'Any' },
    { value: '2160p', label: '2160p' },
    { value: '1080p', label: '1080p' },
    { value: '720p', label: '720p' },
  ];

  const strategies: Array<{ value: DownloadProfileStrategy; label: string; hint: string }> = [
    { value: 'score', label: 'Best Score', hint: 'Balanced quality & seeders' },
    { value: 'seeds', label: 'Most Seeders', hint: 'Highest swarm speed' },
    { value: 'size', label: 'Smallest Size', hint: 'Saves disk space' },
  ];

  function handleKeydown(event: KeyboardEvent): void {
    if (event.key === 'Escape' && open && !busy) {
      onClose();
    }
  }
</script>

<svelte:window onkeydown={handleKeydown} />

{#if open}
  <div
    class="fixed inset-0 z-50 flex items-center justify-center p-4"
    data-testid="download-profile-backdrop"
  >
    <button
      type="button"
      tabindex="-1"
      aria-label="Close download profile modal"
      class="fixed inset-0 bg-black/75 backdrop-blur-sm cursor-default"
      onclick={() => {
        if (!busy) onClose();
      }}
    ></button>
    <div
      class="relative z-10 w-full max-w-md rounded-2xl border border-onyx-border bg-onyx-surface p-6 shadow-2xl shadow-black/70 space-y-5"
      role="dialog"
      aria-modal="true"
      aria-label={`Download profile for ${title}`}
      data-testid="download-profile-modal"
    >
      <div class="flex items-start justify-between gap-3">
        <div>
          <h2 class="text-lg font-bold text-white tracking-tight">Download Profile</h2>
          <p class="mt-0.5 text-xs text-slate-400">
            Configure release filters for <span class="text-slate-200 font-semibold">{title}</span>
            {#if totalEpisodes > 0}
              ({totalEpisodes} episode{totalEpisodes === 1 ? '' : 's'})
            {/if}
          </p>
        </div>
        <button
          type="button"
          disabled={busy}
          aria-label="Close modal"
          class="w-8 h-8 rounded-lg bg-onyx-raised hover:bg-white/10 text-slate-400 hover:text-white flex items-center justify-center transition-colors cursor-pointer disabled:opacity-50"
          onclick={onClose}
        >
          &times;
        </button>
      </div>

      <!-- Resolution selector -->
      <div class="space-y-2">
        <span class="block text-xs font-semibold uppercase tracking-wider text-slate-400">
          Resolution
        </span>
        <div class="grid grid-cols-4 gap-2">
          {#each resolutions as opt (opt.value)}
            {@const active = resolution === opt.value}
            <button
              type="button"
              disabled={busy}
              data-testid={`profile-res-${opt.value}`}
              aria-pressed={active}
              class="rounded-xl py-2 text-xs font-semibold border transition-colors cursor-pointer {active
                ? 'bg-indigo-600 border-indigo-500 text-white shadow-sm shadow-indigo-950/60'
                : 'bg-onyx-obsidian border-onyx-border text-slate-300 hover:border-slate-500 hover:text-white'}"
              onclick={() => (resolution = opt.value)}
            >
              {opt.label}
            </button>
          {/each}
        </div>
      </div>

      <!-- Strategy selector -->
      <div class="space-y-2">
        <span class="block text-xs font-semibold uppercase tracking-wider text-slate-400">
          Priority
        </span>
        <div class="grid grid-cols-3 gap-2">
          {#each strategies as opt (opt.value)}
            {@const active = strategy === opt.value}
            <button
              type="button"
              disabled={busy}
              data-testid={`profile-strategy-${opt.value}`}
              aria-pressed={active}
              title={opt.hint}
              class="rounded-xl px-2.5 py-2 text-xs font-semibold border transition-colors cursor-pointer {active
                ? 'bg-indigo-600 border-indigo-500 text-white shadow-sm shadow-indigo-950/60'
                : 'bg-onyx-obsidian border-onyx-border text-slate-300 hover:border-slate-500 hover:text-white'}"
              onclick={() => (strategy = opt.value)}
            >
              {opt.label}
            </button>
          {/each}
        </div>
      </div>

      {#if hasMultipleSeasons}
        <div class="space-y-2">
          <span class="block text-xs font-semibold uppercase tracking-wider text-slate-400">
            Scope
          </span>
          <div class="grid grid-cols-2 gap-2">
            <button
              type="button"
              disabled={busy}
              data-testid="profile-scope-all"
              aria-pressed={scope === 'all'}
              class="rounded-xl px-3 py-2 text-xs font-semibold border transition-colors cursor-pointer {scope === 'all'
                ? 'bg-indigo-600 border-indigo-500 text-white'
                : 'bg-onyx-obsidian border-onyx-border text-slate-300 hover:border-slate-500'}"
              onclick={() => (scope = 'all')}
            >
              All Seasons ({seasons.length})
            </button>
            <button
              type="button"
              disabled={busy}
              data-testid="profile-scope-selected"
              aria-pressed={scope === 'selected'}
              class="rounded-xl px-3 py-2 text-xs font-semibold border transition-colors cursor-pointer {scope === 'selected'
                ? 'bg-indigo-600 border-indigo-500 text-white'
                : 'bg-onyx-obsidian border-onyx-border text-slate-300 hover:border-slate-500'}"
              onclick={() => (scope = 'selected')}
            >
              Season {selectedSeason} only
            </button>
          </div>
        </div>
      {/if}

      <!-- Season packs toggle -->
      <label class="flex items-start gap-3 rounded-xl p-3 bg-onyx-obsidian/80 border border-onyx-border cursor-pointer">
        <input
          type="checkbox"
          bind:checked={preferPacks}
          disabled={busy}
          data-testid="profile-prefer-packs"
          class="mt-0.5 rounded border-onyx-border bg-onyx-surface text-indigo-600 focus:ring-indigo-500"
        />
        <span class="space-y-0.5 text-xs">
          <span class="block font-semibold text-slate-200">Prefer season packs</span>
          <span class="block text-slate-400 leading-relaxed">
            Tries matching season packs first, and automatically downloads individual missing episodes when a pack isn't available.
          </span>
        </span>
      </label>

      <div class="flex items-center justify-end gap-2.5 pt-1">
        <button
          type="button"
          disabled={busy}
          data-testid="profile-cancel-btn"
          class="rounded-xl px-4 py-2 bg-onyx-raised hover:bg-white/10 border border-onyx-border text-xs font-semibold text-slate-300 hover:text-white transition-colors cursor-pointer disabled:opacity-50"
          onclick={onClose}
        >
          Cancel
        </button>
        <button
          type="button"
          disabled={busy}
          data-testid="profile-confirm-btn"
          class="rounded-xl px-5 py-2 bg-indigo-600 hover:bg-indigo-500 disabled:opacity-60 text-xs font-semibold text-white shadow-lg shadow-indigo-950/60 transition-colors cursor-pointer"
          onclick={() => void onConfirm({ resolution, strategy, prefer_packs: preferPacks, scope })}
        >
          {busy ? 'Queuing downloads…' : 'Start Download'}
        </button>
      </div>
    </div>
  </div>
{/if}

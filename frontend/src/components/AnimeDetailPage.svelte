<!-- Anime detail page (/anime/:anilistId): AniList hero backdrop, fixed 2:3
     poster, English/Romaji title, studio & genre pills, Monitor toggle via
     TVMaze resolution, Download Best / Choose Release (for both anime series
     and anime movies), full episode catalog, and More Like This rail. -->
<script lang="ts">
  import MediaRail from './MediaRail.svelte';
  import ReleaseDrawer from './ReleaseDrawer.svelte';
  import DownloadProfileModal from './DownloadProfileModal.svelte';
  import type { DownloadProfileChoice } from './DownloadProfileModal.svelte';
  import { ApiError, api, bestRelease, isDuplicateDownload, libraryBadgeLabel, libraryBadgeTone } from '../lib/api';
  import type { AnimeDetails, ReleaseItem } from '../lib/api';
  import { route } from '../lib/router.svelte';
  import { askConfirmation, closeDrawer, drawer, openDrawer, pushToast, setDrawerReleases } from '../lib/stores/ui.svelte';

  const page = $state({
    details: null as AnimeDetails | null,
    error: null as string | null,
    pending: false,
    firedFor: 0,
    monitored: false,
    monitoredTmdbId: null as number | null,
    monitoredSeriesId: null as number | null,
    downloadingBest: false,
    profileOpen: false,
    downloadingAll: false,
    posterBroken: false,
  });

  const match = $derived(route());
  const anilistId = $derived(
    match && match.view === 'animedetail' ? Number(match.params.anilistId ?? '') : Number.NaN,
  );

  $effect(() => {
    const id = anilistId;
    if (!Number.isFinite(id) || id <= 0) return;
    if (page.firedFor !== id) {
      page.firedFor = id;
      page.details = null;
      page.error = null;
      page.posterBroken = false;
      page.monitoredTmdbId = null;
      page.monitoredSeriesId = null;
      page.pending = true;
      closeDrawer();
      void loadAnime(id);
    }
  });

  async function loadAnime(id: number): Promise<void> {
    try {
      const fetched = await api.animeDetails(id);
      if (page.firedFor !== id) return;
      page.details = fetched;
      page.monitored = fetched.monitored;
      page.error = null;
    } catch (failure) {
      if (page.firedFor !== id) return;
      page.details = null;
      page.error = failure instanceof ApiError ? failure.detail : String(failure);
    } finally {
      if (page.firedFor === id) page.pending = false;
    }
  }

  const details = $derived(page.details);
  const isMovie = $derived(details?.format?.toUpperCase() === 'MOVIE');
  const episodes = $derived(details?.episodes_list ?? []);
  const statusLabel = $derived(libraryBadgeLabel(details?.library_status));

  function detailText(failure: unknown): string {
    return failure instanceof ApiError ? failure.detail : String(failure);
  }

  async function submitRelease(row: ReleaseItem, target: Record<string, unknown>): Promise<void> {
    try {
      await api.downloadRelease(row, target, false);
      pushToast({
        message: `Queued ${row.title}`,
        kind: 'success',
        actionLabel: 'Open queue',
        actionPath: '/queue',
      });
    } catch (failure) {
      if (!isDuplicateDownload(failure)) {
        pushToast({ message: `Could not queue ${row.title}: ${detailText(failure)}`, kind: 'error' });
        return;
      }
      const approved = await askConfirmation({
        id: `anime-${row.infohash}`,
        title: 'Already in library',
        message: `"${row.title}" is already in the library. Download it again?`,
        kind: 'duplicate',
        confirmLabel: 'Download again',
      });
      if (!approved) return;
      await api.downloadRelease(row, target, true);
      pushToast({
        message: `Queued ${row.title} again`,
        kind: 'success',
        actionLabel: 'Open queue',
        actionPath: '/queue',
      });
    }
  }

  async function downloadBest(): Promise<void> {
    if (!details || page.downloadingBest) return;
    page.downloadingBest = true;
    const alt = details.romaji_title ?? undefined;
    try {
      const releases = isMovie
        ? await api.releasesMovie(details.title, details.year ?? undefined, undefined, alt)
        : await api.releasesTv(details.title, 1, undefined, true, true, alt);
      const best = bestRelease(releases);
      if (!best) {
        pushToast({ message: `No releases found for ${details.title}`, kind: 'info' });
        return;
      }
      const target = isMovie
        ? { media_type: 'movie', year: details.year, display_title: details.title }
        : { media_type: 'tv', year: details.year, display_title: details.title, season: 1 };
      await submitRelease(best, target);
    } catch (failure) {
      pushToast({ message: `Releases unavailable: ${detailText(failure)}`, kind: 'error' });
    } finally {
      page.downloadingBest = false;
    }
  }

  async function chooseRelease(episodeNum?: number): Promise<void> {
    if (!details) return;
    const alt = details.romaji_title ?? undefined;
    const drawerScope = isMovie ? 'movie' : episodeNum !== undefined ? 'tv-episode' : 'tv-season';
    const target = isMovie
      ? { media_type: 'movie', year: details.year, display_title: details.title }
      : {
          media_type: 'tv',
          year: details.year,
          display_title: details.title,
          season: 1,
          ...(episodeNum !== undefined ? { episode: episodeNum } : {}),
        };
    openDrawer(drawerScope, target, true);
    try {
      const releases = isMovie
        ? await api.releasesMovie(details.title, details.year ?? undefined, undefined, alt)
        : await api.releasesTv(
            details.title,
            1,
            episodeNum,
            episodeNum === undefined,
            true,
            alt,
          );
      setDrawerReleases(releases);
    } catch (failure) {
      pushToast({ message: `Releases unavailable: ${detailText(failure)}`, kind: 'error' });
    }
  }

  async function toggleMonitor(): Promise<void> {
    if (!details || isMovie) return;
    if (page.monitored && page.monitoredSeriesId) {
      page.monitored = false;
      try {
        await api.unmonitorSeries(page.monitoredSeriesId);
        page.monitoredSeriesId = null;
        pushToast({ message: `Stopped monitoring ${details.title}`, kind: 'info' });
      } catch {
        page.monitored = true;
        pushToast({ message: `Could not unmonitor ${details.title}`, kind: 'error' });
      }
      return;
    }
    try {
      const candidates = await api.searchTv(details.title);
      const fallbackCandidates =
        candidates.length === 0 && details.romaji_title
          ? await api.searchTv(details.romaji_title)
          : candidates;
      const matchShow = fallbackCandidates[0];
      const showId = Number(matchShow?.tmdb_id ?? matchShow?.id ?? 0);
      if (!Number.isFinite(showId) || showId <= 0) {
        pushToast({
          message: `No TVMaze match found for "${details.title}" to monitor automatically`,
          kind: 'info',
        });
        return;
      }
      const res = await api.monitorSeries({
        tmdb_id: showId,
        title: String(matchShow?.title ?? details.title),
        status: details.status || 'Returning Series',
      });
      page.monitored = true;
      page.monitoredTmdbId = showId;
      if (res && typeof res.id === 'number') page.monitoredSeriesId = res.id;
      pushToast({ message: `Now monitoring ${details.title}`, kind: 'success' });
    } catch (failure) {
      pushToast({ message: `Monitor failed: ${detailText(failure)}`, kind: 'error' });
    }
  }

  const profileSeasons = $derived.by(() => {
    if (!details || isMovie) return [];
    const epNums = episodes.length
      ? episodes.map((e) => e.episode_number).filter((n) => n > 0)
      : Array.from({ length: Math.max(0, details.episodes ?? 0) }, (_, idx) => idx + 1);
    return [{ season_number: 1, episodes: epNums }];
  });

  async function confirmDownloadAll(choice: DownloadProfileChoice): Promise<void> {
    if (!details || isMovie || page.downloadingAll) return;
    page.downloadingAll = true;
    try {
      const res = await api.downloadAll({
        title: details.title,
        alt_title: details.romaji_title ?? undefined,
        year: details.year,
        anime: true,
        seasons: profileSeasons,
        resolution: choice.resolution,
        strategy: choice.strategy,
        prefer_packs: choice.prefer_packs,
      });
      page.profileOpen = false;
      const parts = [`Queued ${res.queued_count} release${res.queued_count === 1 ? '' : 's'}`];
      if (res.skipped_existing > 0) parts.push(`${res.skipped_existing} already in library`);
      if (res.not_found.length > 0) parts.push(`${res.not_found.length} unavailable`);
      pushToast({
        message: parts.join(' · '),
        kind: res.queued_count > 0 ? 'success' : 'info',
        ...(res.queued_count > 0 ? { actionLabel: 'Open queue', actionPath: '/queue' } : {}),
      });
    } catch (failure) {
      pushToast({ message: `Download All failed: ${detailText(failure)}`, kind: 'error' });
    } finally {
      page.downloadingAll = false;
    }
  }
</script>

<div class="flex flex-col gap-8" data-testid="anime-detail-page">
  {#if details}
    <section
      class="relative overflow-hidden rounded-2xl border border-onyx-border/80 bg-onyx-surface shadow-xl shadow-black/40"
      data-testid="anime-hero"
    >
      {#if details.banner || details.poster}
        <img
          src={details.banner || details.poster}
          alt=""
          aria-hidden="true"
          class="absolute inset-0 w-full h-full object-cover opacity-25 blur-xl scale-110 pointer-events-none"
        />
      {/if}
      <div
        class="absolute inset-0 bg-gradient-to-r from-onyx-obsidian via-onyx-obsidian/90 to-onyx-obsidian/55 pointer-events-none"
        aria-hidden="true"
      ></div>

      <div class="relative p-5 sm:p-8 flex flex-col sm:flex-row items-start gap-6">
        <div class="w-40 sm:w-48 shrink-0 aspect-[2/3] rounded-xl overflow-hidden bg-onyx-raised border border-white/10 shadow-xl">
          {#if details.poster && !page.posterBroken}
            <img
              src={details.poster}
              alt={`${details.title} poster`}
              class="w-full h-full object-cover"
              onerror={() => (page.posterBroken = true)}
            />
          {:else}
            <div class="w-full h-full flex items-center justify-center p-4 text-center text-xs font-semibold text-slate-400">
              {details.title}
            </div>
          {/if}
        </div>

        <div class="flex-1 min-w-0 space-y-3">
          <div class="flex flex-wrap items-center gap-2">
            <span class="px-2.5 py-0.5 rounded-md bg-indigo-600 text-white text-[10px] font-bold uppercase tracking-[0.18em]">
              {details.format || 'Anime'}
            </span>
            {#if details.rating}
              <span class="px-2 py-0.5 rounded-md bg-amber-500/15 border border-amber-500/30 text-amber-300 text-xs font-semibold">
                ★ {details.rating}
              </span>
            {/if}
            {#if details.year}
              <span class="text-xs font-mono text-slate-300">{details.year}</span>
            {/if}
            {#if details.studios?.length}
              <span class="text-xs text-slate-400">{details.studios.join(', ')}</span>
            {/if}
            {#if statusLabel}
              <span
                class="px-2 py-0.5 rounded-md border text-[10px] font-bold uppercase tracking-wide {libraryBadgeTone(details.library_status)}"
                data-testid="anime-library-badge"
              >
                {statusLabel}
              </span>
            {/if}
          </div>

          <h1 class="text-2xl sm:text-3xl font-black text-white tracking-tight leading-tight" data-testid="anime-title">
            {details.title}
          </h1>
          {#if details.romaji_title && details.romaji_title !== details.title}
            <p class="text-xs text-slate-400 font-medium">{details.romaji_title}</p>
          {/if}

          {#if details.genres?.length}
            <div class="flex flex-wrap gap-1.5">
              {#each details.genres as g (g)}
                <span class="rounded-full px-2.5 py-0.5 text-[11px] bg-white/[0.06] border border-white/10 text-slate-300">
                  {g}
                </span>
              {/each}
            </div>
          {/if}

          {#if details.overview}
            <p class="text-xs sm:text-sm text-slate-300 max-w-2xl leading-relaxed line-clamp-4">
              {details.overview}
            </p>
          {/if}

          <div class="pt-2 flex flex-wrap items-center gap-3">
            <button
              type="button"
              disabled={page.downloadingBest}
              class="inline-flex items-center gap-2 rounded-xl px-5 py-2.5 bg-indigo-600 hover:bg-indigo-500 disabled:opacity-60 text-white text-sm font-semibold shadow-lg shadow-indigo-950/60 transition-colors cursor-pointer"
              data-testid="anime-download-best"
              onclick={() => void downloadBest()}
            >
              {page.downloadingBest ? 'Searching…' : 'Download Best'}
            </button>
            <button
              type="button"
              class="rounded-xl px-4 py-2.5 bg-white/[0.06] hover:bg-white/[0.12] border border-white/10 text-slate-200 text-sm font-medium transition-colors cursor-pointer"
              data-testid="anime-choose-release"
              onclick={() => void chooseRelease()}
            >
              {isMovie ? 'Choose Release' : 'Season Pack Releases'}
            </button>
            {#if !isMovie}
              <button
                type="button"
                class="rounded-xl px-4 py-2.5 bg-indigo-500/15 hover:bg-indigo-600 border border-indigo-500/40 text-indigo-200 hover:text-white text-sm font-semibold transition-colors cursor-pointer"
                data-testid="download-all-btn"
                onclick={() => (page.profileOpen = true)}
              >
                Download All
              </button>
              <button
                type="button"
                class="rounded-xl px-4 py-2.5 border text-sm font-semibold transition-colors cursor-pointer {page.monitored
                  ? 'bg-emerald-500/15 border-emerald-500/40 text-emerald-300'
                  : 'bg-onyx-surface border-onyx-border text-slate-300 hover:text-white'}"
                data-testid="anime-monitor-toggle"
                onclick={() => void toggleMonitor()}
              >
                {page.monitored ? 'Monitoring' : '+ Monitor'}
              </button>
            {/if}
          </div>
        </div>
      </div>
    </section>

    {#if !isMovie && episodes.length > 0}
      <section class="space-y-3" data-testid="anime-episodes">
        <div class="flex items-center justify-between">
          <h2 class="text-base sm:text-lg font-bold text-white">
            Episodes <span class="text-xs font-mono text-slate-400">({episodes.length})</span>
          </h2>
        </div>

        <div class="divide-y divide-onyx-border/70 rounded-2xl border border-onyx-border/80 bg-onyx-surface overflow-hidden">
          {#each episodes as ep (ep.episode_number)}
            <div class="px-4 py-3 flex items-center justify-between gap-4 hover:bg-white/[0.02]" data-testid="anime-episode-row">
              <div class="min-w-0 flex items-center gap-3">
                <span class="w-10 shrink-0 text-xs font-mono font-bold text-indigo-300">
                  EP{String(ep.episode_number).padStart(2, '0')}
                </span>
                <div class="min-w-0">
                  <p class="text-sm font-medium text-white truncate">{ep.name}</p>
                  {#if ep.air_date}
                    <p class="text-[11px] text-slate-400 font-mono">{ep.air_date}</p>
                  {/if}
                </div>
              </div>
              <div class="flex items-center gap-2.5 shrink-0">
                {#if ep.available}
                  <span class="rounded-md bg-emerald-500/20 border border-emerald-500/40 px-2 py-0.5 text-[10px] font-bold uppercase text-emerald-300">
                    In Library
                  </span>
                {/if}
                <button
                  type="button"
                  class="rounded-lg px-3 py-1.5 bg-onyx-raised hover:bg-indigo-600 border border-onyx-border hover:border-indigo-500 text-xs font-semibold text-slate-200 hover:text-white transition-colors cursor-pointer"
                  data-testid="anime-episode-releases"
                  onclick={() => void chooseRelease(ep.episode_number)}
                >
                  Releases
                </button>
              </div>
            </div>
          {/each}
        </div>
      </section>
    {/if}

    {#if details.similar?.length}
      <MediaRail title="More Like This" items={details.similar} kind="anime" />
    {/if}
  {:else if page.error}
    <div class="rounded-2xl p-6 bg-onyx-surface border border-rose-800/50 space-y-2" data-testid="anime-error" role="alert">
      <p class="text-sm font-semibold text-rose-300">Could not load anime details</p>
      <p class="text-xs text-slate-400">{page.error}</p>
    </div>
  {:else}
    <div class="space-y-6" aria-busy="true" data-testid="anime-loading">
      <div class="h-64 rounded-2xl skeleton-pulse"></div>
      <div class="h-40 rounded-2xl skeleton-pulse"></div>
    </div>
  {/if}

  {#if drawer()}
    <ReleaseDrawer
      items={drawer()?.releases ?? []}
      scope={isMovie ? 'movie' : 'tv'}
      title={details?.title ?? 'Anime'}
    />
  {/if}

  {#if details && !isMovie}
    <DownloadProfileModal
      open={page.profileOpen}
      title={details.title}
      seasons={profileSeasons}
      busy={page.downloadingAll}
      onClose={() => (page.profileOpen = false)}
      onConfirm={confirmDownloadAll}
    />
  {/if}
</div>

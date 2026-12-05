// Shared navigation table: the sidebar rail and the mobile bottom bar render
// from this single source of truth so labels, paths, and icons never drift.
export type NavIconKey =
  | 'discover'
  | 'movies'
  | 'tv'
  | 'anime'
  | 'music'
  | 'library'
  | 'monitored'
  | 'queue'
  | 'settings';

export interface NavItem {
  label: string;
  shortLabel: string;
  path: string;
  icon: NavIconKey;
  /** The live count this entry carries: active torrents plus in-flight
  * music fetches. Downloaded music is reached from the Library view.
  */
  badge?: 'queue';
}

export const NAV_SECTIONS: Array<{
  key: 'browse' | 'media' | 'system';
  label: string;
  items: NavItem[];
}> = [
  {
    key: 'browse',
    label: 'Browse',
    items: [
      { label: 'Discover', shortLabel: 'Discover', path: '/', icon: 'discover' },
      { label: 'Movies', shortLabel: 'Movies', path: '/movies', icon: 'movies' },
      { label: 'TV Shows', shortLabel: 'TV', path: '/tv', icon: 'tv' },
      { label: 'Anime', shortLabel: 'Anime', path: '/anime', icon: 'anime' },
      { label: 'Music', shortLabel: 'Music', path: '/music', icon: 'music' },
    ],
  },
  {
    key: 'media',
    label: 'My Media',
    items: [
      { label: 'Library', shortLabel: 'Library', path: '/library', icon: 'library' },
      { label: 'Monitored', shortLabel: 'Tracked', path: '/monitored', icon: 'monitored' },
      { label: 'Queue', shortLabel: 'Queue', path: '/queue', icon: 'queue', badge: 'queue' },
    ],
  },
  {
    key: 'system',
    label: 'System',
    items: [{ label: 'Settings', shortLabel: 'Settings', path: '/settings', icon: 'settings' }],
  },
];

/** Whether this entry is the one a person is looking at: the rail paths
 * are plain routes, so the comparison is the route itself.
 */
export function isNavItemActive(itemPath: string, activePath: string): boolean {
  return itemPath === activePath;
}

/** A data-testid has to survive `querySelector`, so the route's leading
 * slash is dropped: `/music` becomes `nav-music`.
 */
export function navTestId(itemPath: string): string {
  return itemPath === '/' ? 'nav-discover' : `nav-${itemPath.slice(1)}`;
}

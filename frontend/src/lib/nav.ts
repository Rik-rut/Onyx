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
  /** The live count this entry carries. `queue` is the daemon's list; `music`
   * counts downloaded tracks. An entry marked `hideWhenEmpty` leaves the
   * rail out entirely at zero, because a section with nothing in it is a
   * dead end rather than a destination.
   */
  badge?: 'queue' | 'music';
  hideWhenEmpty?: boolean;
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
      { label: 'Queue', shortLabel: 'Queue', path: '/queue', icon: 'queue' },
      // The music a person already owns, as its own My Media destination:
      // `/music` is what you can get, this is what you have got, and the
      // filter makes the Library view answer to it.
      {
        label: 'Music',
        shortLabel: 'Music',
        path: '/library?kind=music',
        icon: 'music',
        badge: 'music',
        hideWhenEmpty: true,
      },
    ],
  },
  {
    key: 'system',
    label: 'System',
    items: [{ label: 'Settings', shortLabel: 'Settings', path: '/settings', icon: 'settings' }],
  },
];

/** Whether this entry is the one a person is looking at.

 * An entry that carries a query is only active while that filter is on, and
 * the plain view of the same route is only active without it: otherwise the
 * Library rail and the Music rail would both light up on `/library?kind=music`
 * and tell nobody which one they are on.
 */
export function isNavItemActive(itemPath: string, activePath: string, params: Record<string, string>): boolean {
  const [pathname, query = ''] = itemPath.split('?');
  if (pathname === '/') return activePath === '/';
  if (activePath !== pathname) return false;
  if (query === '') return params.kind === undefined;
  const filter = new URLSearchParams(query);
  for (const [key, value] of filter) {
    if (params[key] !== value) return false;
  }
  return true;
}

/** A data-testid has to survive `querySelector`, and a raw query string
 * would not: an entry's filter is folded into a readable, safe name.
 */
export function navTestId(itemPath: string): string {
  const [pathname, query = ''] = itemPath.split('?');
  if (pathname === '/') return 'nav-discover';
  const base = pathname.slice(1);
  const filter = new URLSearchParams(query).toString().replace(/=/g, '-');
  return `nav-${filter === '' ? base : `${base}-${filter}`}`;
}

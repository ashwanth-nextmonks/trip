// Route params arrive from deep links (tripcompanion://trip/<id>/...) and are attacker-controllable.
// They are interpolated into API paths and offline-cache keys, so only server-issued ids are accepted:
// anything else ("..", "x/reservations/y", repeated params, encoded separators) fails closed.
// The server issues lowercase uuid4 strings, so other casings are rejected rather than normalised.
const SERVER_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

export function routeId(value: string | string[] | undefined): string | null {
  return typeof value === 'string' && SERVER_ID.test(value) ? value : null;
}

// The longest legitimate link is tripcompanion://trip/<36>/draft/<36> (~100 chars). Anything far longer is
// refused before expo-router parses it: decode-uri-component 0.5.0 is still super-linear when a query holds
// many distinct malformed %-runs (~26 s for 320 KB on desktop Node), so length is the effective bound.
export const MAX_LINK_LENGTH = 2048;

export function safeSystemPath(path: string): string {
  return typeof path === 'string' && path.length <= MAX_LINK_LENGTH ? path : '/';
}

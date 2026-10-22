// Route params arrive from deep links (tripcompanion://trip/<id>/...) and are attacker-controllable.
// They are interpolated into API paths and offline-cache keys, so only server-issued ids are accepted:
// anything else ("..", "x/reservations/y", repeated params, encoded separators) fails closed.
const SERVER_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function routeId(value: string | string[] | undefined): string | null {
  return typeof value === 'string' && SERVER_ID.test(value) ? value : null;
}

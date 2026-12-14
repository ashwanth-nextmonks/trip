/**
 * Native Android acceptance defect D2 (WP-OFFLINE-GAPS): an ONLINE cold start with an active binding stayed
 * `offline_trusted` although GET /v1/session answered 200. Android's AppStateModule emits `appStateDidChange: active`
 * on every host resume, including the cold start, and the root layout listens for it before session.boot() has
 * resolved. That background verify captured the generation of the not-yet-booted session; boot's restore then bumped
 * the generation, the 200 answer was discarded as stale, and the post-boot verify joined the same in-flight check.
 *
 * These tests render the REAL root layout (app/_layout.tsx) against a fresh module graph (fresh `session`, auth
 * client and AppState mock; the secure store persists like the keystore), so the layout's own call order is what is
 * exercised. Synthetic identities and a fake server only.
 */
import type * as ReactNS from 'react';
import type * as RNTL from '@testing-library/react-native/pure';

jest.mock('expo-router', () => {
  const Stack = Object.assign(() => null, { Screen: () => null });
  return {
    Stack,
    useRouter: () => ({ push: jest.fn(), replace: jest.fn(), back: jest.fn() }),
    useLocalSearchParams: () => ({}),
    useFocusEffect: (effect: () => void) => jest.requireActual<typeof ReactNS>('react').useEffect(effect, [effect]),
    Link: ({ children }: { children: unknown }) => children,
  };
});

/** AppState 'change' listeners of whichever module graph registered them (the fresh one, in these tests). */
const mockAppStateHandlers: ((s: string) => void)[] = [];
jest.mock('react-native/Libraries/AppState/AppState', () => ({
  __esModule: true,
  default: {
    currentState: 'active',
    addEventListener: (type: string, fn: (s: string) => void) => {
      if (type === 'change') mockAppStateHandlers.push(fn);
      return { remove: () => void mockAppStateHandlers.splice(mockAppStateHandlers.indexOf(fn), 1) };
    },
  },
}));

/**
 * The secure store is jest.setup.js's in-memory mock. It was instantiated outside the fresh module graphs, so it is
 * shared by them (as the keystore outlives the process); its keys are cleared before every test. While
 * `gate.binding` is set, reading the binding waits for it (on a device the keystore read is a native round trip).
 * The wrapper is installed before each fresh graph is required (Babel's namespace interop copies the functions then).
 */
type SecureStoreMock = typeof import('expo-secure-store');
const sharedSecureStore = jest.requireMock<SecureStoreMock>('expo-secure-store');
const realGetItem = sharedSecureStore.getItemAsync;
const gate: { binding: Promise<void> | null } = { binding: null };
const BINDING_STORE_KEY = 'trip.auth.offline_binding.v1';

const INSTANCE = 'synthetic-instance-1';

type Deferred = { promise: Promise<void>; resolve: () => void };
const deferred = (): Deferred => {
  let resolve!: () => void;
  const promise = new Promise<void>((r) => (resolve = r));
  return { promise, resolve };
};

type Fresh = {
  React: typeof ReactNS;
  rtl: typeof RNTL;
  Layout: () => ReactNS.ReactElement;
  session: typeof import('../auth/session').session;
  sessionMod: typeof import('../auth/session');
  SecureStore: typeof import('expo-secure-store');
  appStateHandlers: ((s: string) => void)[];
  DEV_USER: string;
  apiBase: string;
};

let current: Fresh | null = null;

/** A fresh module graph, as on a cold start of the process. */
function freshApp(): Fresh {
  let out!: Fresh;
  sharedSecureStore.getItemAsync = async (k: string, o?: Parameters<SecureStoreMock['getItemAsync']>[1]) => {
    if (k === BINDING_STORE_KEY && gate.binding) await gate.binding;
    return realGetItem(k, o);
  };
  jest.isolateModules(() => {
    const React = jest.requireActual<typeof ReactNS>('react');
    const rtl = jest.requireActual<typeof RNTL>('@testing-library/react-native/pure');
    const sessionMod = jest.requireActual<typeof import('../auth/session')>('../auth/session');
    const client = jest.requireActual<typeof import('../api/client')>('../api/client');
    const SecureStore = jest.requireMock<SecureStoreMock>('expo-secure-store');
    const Layout = jest.requireActual<{ default: () => ReactNS.ReactElement }>('../../app/_layout').default;
    mockAppStateHandlers.length = 0;
    out = {
      React,
      rtl,
      Layout,
      session: sessionMod.session,
      sessionMod,
      SecureStore,
      appStateHandlers: mockAppStateHandlers,
      DEV_USER: client.DEV_USER,
      apiBase: sessionMod.normalizeBaseUrl(client.API_URL),
    };
  });
  current = out;
  return out;
}

/** Fake server: GET /v1/session answers 200 for the development user; everything else is unavailable. */
function serveSession(app: Fresh, gate?: Deferred) {
  const calls: string[] = [];
  const fetchMock = jest.fn(async (url: string, init?: { headers?: Record<string, string> }) => {
    calls.push(url);
    if (url.endsWith('/v1/session')) {
      await gate?.promise;
      const user = init?.headers?.['X-Dev-User'];
      if (user !== app.DEV_USER) return { ok: false, status: 401, json: async () => ({ detail: { code: 'UNAUTHENTICATED' } }) };
      return { ok: true, status: 200, json: async () => ({ owner_id: app.DEV_USER, server_instance_id: INSTANCE, auth_mode: 'dev' }) };
    }
    return { ok: false, status: 503, json: async () => null };
  });
  global.fetch = fetchMock as unknown as typeof fetch;
  return { sessionCalls: () => calls.filter((u) => u.endsWith('/v1/session')).length };
}

async function seedBinding(app: Fresh, status: 'active' | 'rejected') {
  await app.SecureStore.setItemAsync(
    app.sessionMod.BINDING_KEY,
    JSON.stringify({
      v: 1,
      api_base_url: app.apiBase,
      owner_id: app.DEV_USER,
      server_instance_id: INSTANCE,
      auth_mode: 'dev',
      verified_at: '2026-10-22T07:00:00.000Z',
      status,
    }),
  );
}

/** Holds the boot's read of the binding until released. */
function gateBindingRead(app: Fresh): Deferred {
  expect(app.sessionMod.BINDING_KEY).toBe(BINDING_STORE_KEY);
  const d = deferred();
  gate.binding = d.promise;
  return d;
}

const settle = async (app: Fresh) => {
  for (let i = 0; i < 5; i++) {
    await app.rtl.act(async () => {
      await new Promise((r) => setTimeout(r, 0));
    });
  }
};

/** Each test renders a fresh React (pure RNTL entry, no auto hooks): set up act() as RNTL's main entry would. */
type ActGlobal = { IS_REACT_ACT_ENVIRONMENT?: boolean };
const prevActEnv = (globalThis as ActGlobal).IS_REACT_ACT_ENVIRONMENT;
beforeAll(() => {
  (globalThis as ActGlobal).IS_REACT_ACT_ENVIRONMENT = true;
});
afterAll(() => {
  (globalThis as ActGlobal).IS_REACT_ACT_ENVIRONMENT = prevActEnv;
});

/** Renders the root layout; resolves once its AppState listener is registered (boot may still be pending). */
async function launch(app: Fresh) {
  app.rtl.render(<app.Layout />);
  await app.rtl.waitFor(() => expect(app.appStateHandlers).toHaveLength(1));
}
const foreground = (app: Fresh) => app.rtl.act(() => app.appStateHandlers[0]('active'));

const realFetch = global.fetch;
beforeEach(async () => {
  const { BINDING_KEY, SIGNED_OUT_MARKER_KEY } = jest.requireActual<typeof import('../auth/session')>('../auth/session');
  const { DEV_USER_KEY, DEV_SIGNED_OUT_KEY } = jest.requireActual<typeof import('../auth')>('../auth');
  for (const k of [BINDING_KEY, SIGNED_OUT_MARKER_KEY, DEV_USER_KEY, DEV_SIGNED_OUT_KEY]) await sharedSecureStore.deleteItemAsync(k);
});
afterEach(() => {
  current?.rtl.cleanup();
  current = null;
  gate.binding = null;
  sharedSecureStore.getItemAsync = realGetItem;
  global.fetch = realFetch;
});

describe('D2: online cold start with an active binding', () => {
  it('the root layout promotes offline_trusted to verified when GET /v1/session answers 200', async () => {
    const app = freshApp();
    await seedBinding(app, 'active');
    const server = serveSession(app);
    app.rtl.render(<app.Layout />);
    await app.rtl.waitFor(() => expect(app.session.getAccessContext().state).toBe('verified'));
    expect(server.sessionCalls()).toBe(1);
  });

  it("device timing: AppState 'active' during boot(), the 200 answer after boot restored offline_trusted -> verified", async () => {
    const app = freshApp();
    await seedBinding(app, 'active');
    const answer = deferred();
    const server = serveSession(app, answer);
    const bindingRead = gateBindingRead(app);
    await launch(app);
    foreground(app); // AppStateModule.onHostResume() on the cold start, before boot() resolved
    await settle(app);
    bindingRead.resolve(); // boot restores offline_trusted (new generation); the layout then calls verify()
    await app.rtl.waitFor(() => expect(server.sessionCalls()).toBe(1));
    await settle(app);
    answer.resolve(); // GET /v1/session -> 200
    await settle(app);
    expect(app.session.getAccessContext().state).toBe('verified');
    expect(server.sessionCalls()).toBe(1); // the AppState check and the post-boot check share one request
  });

  it("an AppState 'active' event fired while boot() is still reading does not bypass boot (one request, verified)", async () => {
    const app = freshApp();
    await seedBinding(app, 'active');
    const server = serveSession(app);
    const bindingRead = gateBindingRead(app);
    await launch(app);
    foreground(app); // AppStateModule.onHostResume() on the cold start, before boot() resolved
    await settle(app);
    bindingRead.resolve();
    await app.rtl.waitFor(() => expect(app.session.getAccessContext().state).toBe('verified'));
    await settle(app);
    expect(app.session.getAccessContext().binding?.owner_id).toBe(app.DEV_USER);
    // No double run: the AppState check and the post-boot check share one request.
    expect(server.sessionCalls()).toBe(1);
  });

  it("an AppState 'active' event while the post-boot check is in flight joins it (one request)", async () => {
    const app = freshApp();
    await seedBinding(app, 'active');
    const answer = deferred();
    const server = serveSession(app, answer);
    await launch(app);
    await app.rtl.waitFor(() => expect(server.sessionCalls()).toBe(1));
    foreground(app);
    answer.resolve();
    await app.rtl.waitFor(() => expect(app.session.getAccessContext().state).toBe('verified'));
    await settle(app);
    expect(server.sessionCalls()).toBe(1);
  });
});

describe('D2: the security rules still hold on an online cold start', () => {
  it('a persisted rejection stays rejected although the server answers 200 (no explicit sign-in)', async () => {
    const app = freshApp();
    await seedBinding(app, 'rejected');
    serveSession(app);
    const bindingRead = gateBindingRead(app);
    await launch(app);
    foreground(app); // fired before boot has read the rejected binding
    await settle(app); // the 200 answer arrives before boot's read completes
    bindingRead.resolve();
    await settle(app);
    expect(app.session.getAccessContext().state).toBe('rejected');
    const stored = app.sessionMod.parseBinding(await app.SecureStore.getItemAsync(app.sessionMod.BINDING_KEY));
    expect(stored?.status).toBe('rejected');
    foreground(app); // a later foreground check does not lift it either
    await settle(app);
    expect(app.session.getAccessContext().state).toBe('rejected');
  });

  it('after an explicit sign-out the cold start stays signed out and sends no session check', async () => {
    const app = freshApp();
    await app.SecureStore.setItemAsync(app.sessionMod.SIGNED_OUT_MARKER_KEY, '1');
    const server = serveSession(app);
    const bindingRead = gateBindingRead(app);
    await launch(app);
    foreground(app);
    await settle(app);
    bindingRead.resolve();
    await settle(app);
    expect(app.session.getAccessContext().state).toBe('signed_out');
    foreground(app);
    await settle(app);
    expect(app.session.getAccessContext().state).toBe('signed_out');
    expect(server.sessionCalls()).toBe(0);
  });
});

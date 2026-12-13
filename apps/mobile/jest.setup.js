/* global jest */
let mockCounter = 0;
jest.mock('expo-crypto', () => {
  const nodeCrypto = require('crypto');
  return {
    randomUUID: () => `uuid-${++mockCounter}`,
    CryptoDigestAlgorithm: { SHA256: 'SHA-256' },
    digestStringAsync: async (_alg, text) => nodeCrypto.createHash('sha256').update(text, 'utf8').digest('hex'),
    getRandomBytes: (n) => new Uint8Array(nodeCrypto.randomBytes(n)),
  };
});

// Keystore-backed secure storage, in memory for tests.
jest.mock('expo-secure-store', () => {
  const store = new Map();
  return {
    WHEN_UNLOCKED_THIS_DEVICE_ONLY: 'WHEN_UNLOCKED_THIS_DEVICE_ONLY',
    getItemAsync: async (k) => (store.has(k) ? store.get(k) : null),
    setItemAsync: async (k, v) => void store.set(k, v),
    deleteItemAsync: async (k) => void store.delete(k),
  };
});

// Free space is controllable per test via global.__freeDiskBytes (default: plenty).
jest.mock('expo-file-system', () => ({
  Paths: {
    get availableDiskSpace() {
      return global.__freeDiskBytes ?? 50 * 1024 * 1024 * 1024;
    },
  },
}));

// The SQLite package store needs the native module; tests use the in-memory store with the same contract.
jest.mock('./src/offline/sqliteStore', () => ({ sqliteStore: require('./src/offline/memoryStore').memoryStore() }));

jest.mock('expo-sqlite/kv-store', () => {
  const store = new Map();
  return {
    __esModule: true,
    default: {
      setItem: async (k, v) => void store.set(k, v),
      getItem: async (k) => (store.has(k) ? store.get(k) : null),
      removeItem: async (k) => void store.delete(k),
    },
  };
});

jest.mock('expo-router', () => ({
  useRouter: () => ({ push: jest.fn(), replace: jest.fn(), back: jest.fn() }),
  useLocalSearchParams: () => ({}),
  // Without a navigator a rendered screen counts as focused for as long as it is mounted. Focus changes are tested
  // with the real expo-router Stack (jest.unmock('expo-router')).
  useFocusEffect: (effect) => require('react').useEffect(effect, [effect]),
  Link: ({ children }) => children,
}));

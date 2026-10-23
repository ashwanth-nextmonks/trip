import { gcm } from '@noble/ciphers/aes';
import { bytesToUtf8, utf8ToBytes } from '@noble/ciphers/utils';
import { CryptoDigestAlgorithm, digestStringAsync, getRandomBytes } from 'expo-crypto';
import * as SecureStore from 'expo-secure-store';

// Offline data is sealed with AES-256-GCM using one random key PER TRIP, kept by expo-secure-store (Android:
// encrypted with an Android Keystore key; iOS: keychain item with WHEN_UNLOCKED_THIS_DEVICE_ONLY, an option that has
// no Android equivalent). Destroying a trip's key makes everything left of that trip on disk unreadable
// (crypto-shredding). Each ciphertext is bound to its trip, package and part via associated data, so a stored blob
// cannot be swapped into another slot.
const PREFIX = 'offline-key-v2.';
const INDEX = 'offline-key-v2-index';
const OPTS: SecureStore.SecureStoreOptions = { keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY };

const toHex = (b: Uint8Array) => Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('');
const fromHex = (h: string) => new Uint8Array(h.match(/../g)!.map((x) => parseInt(x, 16)));
const B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';

export function toBase64(bytes: Uint8Array): string {
  let out = '';
  for (let i = 0; i < bytes.length; i += 3) {
    const n = (bytes[i] << 16) | ((bytes[i + 1] ?? 0) << 8) | (bytes[i + 2] ?? 0);
    out += B64[(n >> 18) & 63] + B64[(n >> 12) & 63];
    out += i + 1 < bytes.length ? B64[(n >> 6) & 63] : '=';
    out += i + 2 < bytes.length ? B64[n & 63] : '=';
  }
  return out;
}

export function fromBase64(s: string): Uint8Array {
  const clean = s.replace(/=+$/, '');
  const out = new Uint8Array(Math.floor((clean.length * 3) / 4));
  let o = 0;
  for (let i = 0; i < clean.length; i += 4) {
    const n = [0, 1, 2, 3].reduce((acc, k) => (acc << 6) | (i + k < clean.length ? B64.indexOf(clean[i + k]) : 0), 0);
    out[o++] = (n >> 16) & 255;
    if (i + 2 < clean.length) out[o++] = (n >> 8) & 255;
    if (i + 3 < clean.length) out[o++] = n & 255;
  }
  return out.slice(0, o);
}

export class KeyMissingError extends Error {}
/** The ciphertext failed authentication: altered, moved to another slot, or sealed with a different key. */
export class IntegrityError extends Error {}

const keyName = (tripId: string) => `${PREFIX}${tripId}`;
const cache = new Map<string, Promise<Uint8Array>>();

/** Drops keys held in memory (they are re-read from the keystore on next use), e.g. to simulate an app restart. */
export function forgetCachedKeys(): void {
  cache.clear();
}

async function readIndex(): Promise<string[]> {
  try {
    const raw = await SecureStore.getItemAsync(INDEX, OPTS);
    return raw ? (JSON.parse(raw) as string[]) : [];
  } catch {
    return [];
  }
}

let indexChain: Promise<unknown> = Promise.resolve();

/** Read-modify-write of the key index, serialised so concurrent key creation for two trips cannot lose one. */
function updateIndex(change: (ids: string[]) => string[]): Promise<void> {
  const next = indexChain.then(async () => {
    await SecureStore.setItemAsync(INDEX, JSON.stringify([...new Set(change(await readIndex()))]), OPTS);
  });
  indexChain = next.catch(() => undefined);
  return next;
}

/**
 * Existing key for the trip, or (only when `create`) a new one. Single-flight per trip so two concurrent first
 * uses cannot each generate a key and overwrite each other. Never silently replaces a key that is unreadable:
 * callers find out (KeyMissingError) and purge that trip's data explicitly.
 */
function tripKey(tripId: string, create: boolean): Promise<Uint8Array> {
  const cached = cache.get(tripId);
  if (cached) return cached;
  const p = (async () => {
    const stored = await SecureStore.getItemAsync(keyName(tripId), OPTS);
    if (stored && /^[0-9a-f]{64}$/.test(stored)) return fromHex(stored);
    if (!create) throw new KeyMissingError('The key for this offline copy is not available on this device.');
    const fresh = getRandomBytes(32);
    await updateIndex((ids) => [...ids, tripId]);
    await SecureStore.setItemAsync(keyName(tripId), toHex(fresh), OPTS);
    return fresh;
  })();
  cache.set(tripId, p);
  p.catch(() => cache.delete(tripId));
  return p;
}

const aad = (tripId: string, packageId: string, slot: string) => utf8ToBytes(`${tripId}|${packageId}|${slot}`);

export async function seal(tripId: string, packageId: string, slot: string, plain: string): Promise<string> {
  const nonce = getRandomBytes(12);
  const ct = gcm(await tripKey(tripId, true), nonce, aad(tripId, packageId, slot)).encrypt(utf8ToBytes(plain));
  const out = new Uint8Array(nonce.length + ct.length);
  out.set(nonce);
  out.set(ct, nonce.length);
  return toBase64(out);
}

/**
 * Definitive failures: KeyMissingError (no key on this device) and IntegrityError (altered, moved or foreign data).
 * Anything else (e.g. the keystore being temporarily unavailable) propagates unchanged: it says nothing about the
 * stored data and must never lead to deleting it.
 */
export async function open(tripId: string, packageId: string, slot: string, payload: string): Promise<string> {
  const key = await tripKey(tripId, false);
  try {
    const raw = fromBase64(payload);
    return bytesToUtf8(gcm(key, raw.slice(0, 12), aad(tripId, packageId, slot)).decrypt(raw.slice(12)));
  } catch (e) {
    throw new IntegrityError(e instanceof Error ? e.message : String(e));
  }
}

export async function destroyKey(tripId: string): Promise<void> {
  cache.delete(tripId);
  await SecureStore.deleteItemAsync(keyName(tripId), OPTS);
  await updateIndex((ids) => ids.filter((t) => t !== tripId));
}

/** Destroys every offline key this app ever created (index kept in the keystore itself). */
export async function destroyAllKeys(extraTripIds: string[] = []): Promise<void> {
  const ids = new Set([...(await readIndex()), ...extraTripIds]);
  for (const id of ids) {
    cache.delete(id);
    try {
      await SecureStore.deleteItemAsync(keyName(id), OPTS);
    } catch {
      // keep going: every other key must still be destroyed
    }
  }
  cache.clear();
  try {
    await SecureStore.deleteItemAsync(INDEX, OPTS);
  } catch {
    // ignore
  }
}

export async function sha256Hex(text: string): Promise<string> {
  return (await digestStringAsync(CryptoDigestAlgorithm.SHA256, text)).toLowerCase();
}

/** UTF-8 byte length, compared with the manifest's `bytes` alongside the hash. */
export function utf8Length(text: string): number {
  return utf8ToBytes(text).length;
}

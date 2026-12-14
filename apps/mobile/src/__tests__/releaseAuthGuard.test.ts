/**
 * WP-OFFLINE-GAPS-FINAL, section 8: until real OIDC exists, production and preview builds fail closed (NoAuthClient).
 * The build configuration itself must not be able to switch development authentication on for such a build: an EAS
 * production/preview profile whose public variant says "development", that carries a development user, or that is
 * also a local test build is refused at config time (prebuild / EAS build), before anything is compiled.
 */
type Env = Record<string, string | undefined>;
type Plugin = ((c: { name: string; slug: string }) => unknown) & { releaseAuthGuardError: (env: Env) => string | null };
const plugin = jest.requireActual<Plugin>('../../plugins/withReleaseAuthGuard');
const guard = plugin.releaseAuthGuardError;

describe('release auth guard (build configuration)', () => {
  it.each(['production', 'preview'])('the %s EAS profile as configured in eas.json passes', (v) => {
    expect(guard({ APP_VARIANT: v, EXPO_PUBLIC_APP_VARIANT: v, EAS_BUILD_PROFILE: v })).toBeNull();
  });

  it.each(['production', 'preview'])('%s with a public variant of "development" is refused', (v) => {
    expect(guard({ APP_VARIANT: v, EXPO_PUBLIC_APP_VARIANT: 'development' })).toMatch(/development authentication/);
    expect(guard({ EAS_BUILD_PROFILE: v, EXPO_PUBLIC_APP_VARIANT: 'development' })).toMatch(/development authentication/);
  });

  it.each(['production', 'preview'])('%s with a missing or different public variant is refused', (v) => {
    expect(guard({ APP_VARIANT: v })).toMatch(/EXPO_PUBLIC_APP_VARIANT/);
    expect(guard({ EAS_BUILD_PROFILE: v, APP_VARIANT: v, EXPO_PUBLIC_APP_VARIANT: v === 'production' ? 'preview' : 'production' })).toMatch(
      /EXPO_PUBLIC_APP_VARIANT/,
    );
  });

  it.each(['production', 'preview'])('%s with a development user or a local test build is refused', (v) => {
    const base = { APP_VARIANT: v, EXPO_PUBLIC_APP_VARIANT: v };
    expect(guard({ ...base, EXPO_PUBLIC_DEV_USER: 'qa-owner-a' })).toMatch(/EXPO_PUBLIC_DEV_USER/);
    expect(guard({ ...base, TRIP_LOCAL_TEST_BUILD: '1' })).toMatch(/TRIP_LOCAL_TEST_BUILD/);
  });

  it('any other EAS profile (not development*) is a release too; local-test flags are refused there', () => {
    expect(guard({ EAS_BUILD_PROFILE: 'staging', EXPO_PUBLIC_APP_VARIANT: 'development' })).toMatch(/development authentication/);
    expect(guard({ EAS_BUILD_PROFILE: 'staging', EXPO_PUBLIC_APP_VARIANT: 'staging' })).toBeNull();
    expect(guard({ APP_VARIANT: 'production', EXPO_PUBLIC_APP_VARIANT: 'production', EXPO_PUBLIC_LOCAL_TEST_BUILD: '1' })).toMatch(
      /EXPO_PUBLIC_LOCAL_TEST_BUILD/,
    );
    expect(guard({ EAS_BUILD_PROFILE: 'development-simulator', EXPO_PUBLIC_APP_VARIANT: 'development' })).toBeNull();
  });

  it('development profiles and the local test build are not affected', () => {
    expect(guard({ APP_VARIANT: 'development', EXPO_PUBLIC_APP_VARIANT: 'development', EAS_BUILD_PROFILE: 'development' })).toBeNull();
    expect(guard({ TRIP_LOCAL_TEST_BUILD: '1', EXPO_PUBLIC_APP_VARIANT: 'development', EXPO_PUBLIC_DEV_USER: 'qa-owner-a' })).toBeNull();
    expect(guard({})).toBeNull();
  });

  it('the plugin throws at config time for a refused combination and passes the config through otherwise', () => {
    const saved = { ...process.env };
    try {
      process.env.APP_VARIANT = 'production';
      process.env.EXPO_PUBLIC_APP_VARIANT = 'development';
      expect(() => plugin({ name: 'x', slug: 'x' })).toThrow(/development authentication/);
      process.env.EXPO_PUBLIC_APP_VARIANT = 'production';
      delete process.env.EXPO_PUBLIC_DEV_USER;
      delete process.env.TRIP_LOCAL_TEST_BUILD;
      const cfg = { name: 'x', slug: 'x' };
      expect(plugin(cfg)).toBe(cfg);
    } finally {
      process.env = saved;
    }
  });

  it('is registered in app.json', () => {
    const app = jest.requireActual<{ expo: { plugins: unknown[] } }>('../../app.json');
    expect(app.expo.plugins).toContain('./plugins/withReleaseAuthGuard');
  });
});

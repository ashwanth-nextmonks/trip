/**
 * Independent QA (WP-OFFLINE-GAPS-FINAL, scratch file): edge cases of plugins/withReleaseAuthGuard.js. Config-time
 * logic only; says nothing about what an installed release build does on a device.
 *
 * Invariant: whenever ANY signal says "release" (an EAS profile that is not a development profile, in any spelling,
 * or APP_VARIANT production/preview), a development public variant or a development user is refused.
 * The "custom or differently-cased profile" cases FAIL against the committed plugin at 14f8939 (only the exact names
 * production/preview were recognised) and pass with the uncommitted working-tree edit seen during this QA run.
 */
type Env = Record<string, string | undefined>;
const { releaseAuthGuardError: guard } = jest.requireActual<{ releaseAuthGuardError: (env: Env) => string | null }>(
  '../../plugins/withReleaseAuthGuard',
);

describe('QA: release auth guard edge cases', () => {
  it('EAS production profile with APP_VARIANT unset and no public variant is refused (fail closed)', () => {
    expect(guard({ EAS_BUILD_PROFILE: 'production' })).toMatch(/needs EXPO_PUBLIC_APP_VARIANT=production \(got nothing\)/);
  });

  it('an empty public variant is refused for a release profile', () => {
    expect(guard({ EAS_BUILD_PROFILE: 'production', APP_VARIANT: 'production', EXPO_PUBLIC_APP_VARIANT: '' })).toMatch(/got ""/);
  });

  it.each(['Production', 'PRODUCTION', 'Development'])('a public variant %j for a production profile is refused', (pub) => {
    expect(guard({ EAS_BUILD_PROFILE: 'production', APP_VARIANT: 'production', EXPO_PUBLIC_APP_VARIANT: pub })).not.toBeNull();
  });

  it('preview with an EMPTY development user passes (empty is falsy and bundles nothing usable)', () => {
    expect(guard({ EAS_BUILD_PROFILE: 'preview', APP_VARIANT: 'preview', EXPO_PUBLIC_APP_VARIANT: 'preview', EXPO_PUBLIC_DEV_USER: '' })).toBeNull();
  });

  it('development-simulator (extends development) is not affected', () => {
    expect(guard({ EAS_BUILD_PROFILE: 'development-simulator', APP_VARIANT: 'development', EXPO_PUBLIC_APP_VARIANT: 'development', EXPO_PUBLIC_DEV_USER: 'qa' })).toBeNull();
  });

  it('conflicting profile and APP_VARIANT: a development public variant is refused either way', () => {
    expect(guard({ EAS_BUILD_PROFILE: 'development', APP_VARIANT: 'production', EXPO_PUBLIC_APP_VARIANT: 'development' })).not.toBeNull();
    expect(guard({ EAS_BUILD_PROFILE: 'preview', APP_VARIANT: 'production', EXPO_PUBLIC_APP_VARIANT: 'development' })).not.toBeNull();
  });

  it('TRIP_LOCAL_TEST_BUILD=0 is refused although withLocalTestCleartext only treats "1" as on (fail closed, inconsistent)', () => {
    expect(guard({ APP_VARIANT: 'preview', EXPO_PUBLIC_APP_VARIANT: 'preview', TRIP_LOCAL_TEST_BUILD: '0' })).toMatch(/TRIP_LOCAL_TEST_BUILD/);
  });

  it.each(['Production', 'PRODUCTION', 'store', 'production-ios', 'release', 'staging'])(
    'a custom or differently-cased EAS profile %j with a development public variant is refused',
    (profile) => {
      expect(guard({ EAS_BUILD_PROFILE: profile, EXPO_PUBLIC_APP_VARIANT: 'development', EXPO_PUBLIC_DEV_USER: 'qa-owner-a' })).not.toBeNull();
    },
  );

  it.each([' production', 'Preview'])(
    'REMAINING GAP (documents current behaviour): APP_VARIANT=%j without an EAS profile is not recognised as a release',
    (value) => {
      // Covered only at runtime by resolveAppVariant (uncommitted at the time of this QA run) for non-__DEV__ bundles.
      expect(guard({ APP_VARIANT: value, EXPO_PUBLIC_APP_VARIANT: 'development', EXPO_PUBLIC_DEV_USER: 'qa-owner-a' })).toBeNull();
    },
  );
});

/**
 * RELEASE BUILDS. Until real OIDC exists, production and preview builds fail closed: they get NoAuthClient (no
 * identity, no sign-in, no offline copy unlocks) and the API refuses development authentication outside
 * development/test. This is an MVP release blocker, not a production capability (docs/adr/0004).
 *
 * This plugin makes sure the build configuration cannot switch development authentication back on for such a build.
 * Every EAS profile whose name does not start with "development", and any config whose private APP_VARIANT (set by
 * eas.json) is production or preview, is a release: it is refused if its public variant is development, if a
 * production/preview public variant differs from it, if a development user is baked in, if it asks for development
 * or an unknown sign-in mode (EXPO_PUBLIC_AUTH_MODE other than unset or "oidc"), or if it is a local test build. It
 * runs at config time (prebuild, EAS build, export), before anything is compiled. A release bundle built
 * outside EAS is covered at runtime instead (resolveAppVariant in src/api/client.ts).
 */
const RELEASE = new Set(['production', 'preview']);

function releaseAuthGuardError(env) {
  const profile = env.EAS_BUILD_PROFILE;
  const release = RELEASE.has(env.APP_VARIANT)
    ? env.APP_VARIANT
    : profile && !profile.startsWith('development')
      ? profile
      : null;
  if (!release) return null;
  const pub = env.EXPO_PUBLIC_APP_VARIANT;
  if (pub === 'development') {
    return `withReleaseAuthGuard: a ${release} build must not enable development authentication (EXPO_PUBLIC_APP_VARIANT=development).`;
  }
  if (RELEASE.has(release) && pub !== release) {
    return `withReleaseAuthGuard: a ${release} build needs EXPO_PUBLIC_APP_VARIANT=${release} (got ${pub === undefined ? 'nothing' : JSON.stringify(pub)}).`;
  }
  const authMode = env.EXPO_PUBLIC_AUTH_MODE;
  if (authMode !== undefined && authMode !== '' && authMode !== 'oidc') {
    // A release never uses development sign-in (the app would refuse it at runtime too: CLIENT_MISCONFIGURED); an
    // unknown mode is refused here rather than shipped. Unset or oidc fail closed at runtime until OIDC exists.
    return `withReleaseAuthGuard: a ${release} build must not set EXPO_PUBLIC_AUTH_MODE=${JSON.stringify(authMode)} (only "oidc" or unset).`;
  }
  if (env.EXPO_PUBLIC_DEV_USER) return `withReleaseAuthGuard: a ${release} build must not set EXPO_PUBLIC_DEV_USER.`;
  if (env.TRIP_LOCAL_TEST_BUILD) return `withReleaseAuthGuard: a ${release} build must not set TRIP_LOCAL_TEST_BUILD.`;
  if (env.EXPO_PUBLIC_LOCAL_TEST_BUILD) return `withReleaseAuthGuard: a ${release} build must not set EXPO_PUBLIC_LOCAL_TEST_BUILD.`;
  return null;
}

module.exports = function withReleaseAuthGuard(config) {
  const error = releaseAuthGuardError(process.env);
  if (error) throw new Error(error);
  return config;
};
module.exports.releaseAuthGuardError = releaseAuthGuardError;

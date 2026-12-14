/* global beforeEach */
// Every test starts verified as the synthetic development identity (src/test-utils/session.ts), as a signed-in
// development build would after GET /v1/session. Access-control tests set other states explicitly. Also applied once
// at load, for test files that read the identity at module level.
require('./src/test-utils/session').resetTestAccess();
beforeEach(async () => {
  // A signed-out marker written by an earlier test's sign-out (always written since review round 2, L-b) would
  // contradict this starting state; it lives in the mocked secure store, which persists within a test file.
  await require('expo-secure-store').deleteItemAsync(require('./src/auth/session').SIGNED_OUT_MARKER_KEY);
  require('./src/test-utils/session').resetTestAccess();
});

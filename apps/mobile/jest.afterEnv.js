/* global beforeEach */
// Every test starts verified as the synthetic development identity (src/test-utils/session.ts), as a signed-in
// development build would after GET /v1/session. Access-control tests set other states explicitly. Also applied once
// at load, for test files that read the identity at module level.
require('./src/test-utils/session').resetTestAccess();
beforeEach(() => {
  require('./src/test-utils/session').resetTestAccess();
});

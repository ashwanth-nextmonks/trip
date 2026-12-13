// https://docs.expo.dev/guides/using-eslint/
const { defineConfig } = require('eslint/config');
const expoConfig = require('eslint-config-expo/flat');

module.exports = defineConfig([
  expoConfig,
  { ignores: ['dist/*', 'node_modules/*', 'src/api/schema.d.ts'] },
  {
    // Decryption of offline copies happens only in src/offline/package.ts, after the access decision
    // (src/offline/access.ts). Nothing else may import `open` (named or via a namespace import).
    files: ['**/*.{js,jsx,ts,tsx}'],
    ignores: ['src/offline/package.ts', 'src/offline/crypto.ts', '**/__tests__/**', 'src/test-utils/**'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          patterns: [
            {
              group: ['**/offline/crypto', './crypto', '../crypto'],
              importNames: ['open'],
              message: 'Only src/offline/package.ts may decrypt offline copies (after decideAccess).',
            },
          ],
        },
      ],
    },
  },
]);

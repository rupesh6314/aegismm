import { defineConfig } from 'vitest/config';

export default defineConfig({
  test: {
    include: [
      '../../tests/unit/**/*.ts',
      '../../tests/invariants/**/*.ts',
      '../../tests/chaos/**/*.ts',
    ],
    fileParallelism: process.env.AEGIS_VITEST_PARALLEL === '1',
    testTimeout: 45000,
  },
});

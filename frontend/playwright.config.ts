import { defineConfig } from '@playwright/test';
import { createServer } from 'node:net';

async function freePort(): Promise<number> {
  const server = createServer();
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', (): void => {
      const address = server.address();
      if (!address || typeof address === 'string') { server.close(); reject(new Error('Loopback port unavailable')); return; }
      server.close(error => { if (error) reject(error); else resolve(address.port); });
    });
  });
}
const apiOrigin = process.env['BH_BROWSER_API_ORIGIN'] ?? `http://127.0.0.1:${String(await freePort())}`;
const consoleOrigin = process.env['BH_BROWSER_CONSOLE_ORIGIN'] ?? `http://127.0.0.1:${String(await freePort())}`;
process.env['BH_BROWSER_API_ORIGIN'] = apiOrigin;
process.env['BH_BROWSER_CONSOLE_ORIGIN'] = consoleOrigin;
export default defineConfig({
  testDir: './e2e', workers: 1, fullyParallel: false, retries: 0, timeout: 90_000,
  expect: { timeout: 15_000 }, reporter: 'dot', forbidOnly: true,
  preserveOutput: 'never', outputDir: './test-results',
  use: { actionTimeout: 10_000, navigationTimeout: 15_000, baseURL: consoleOrigin, browserName: 'chromium', headless: true, trace: 'off', screenshot: 'off', video: 'off' },
  webServer: { command: `pnpm dev --port ${new URL(consoleOrigin).port} --strictPort`, url: consoleOrigin, reuseExistingServer: false, stdout: 'ignore', stderr: 'ignore', timeout: 30_000,
    env: { PNPM_CONFIG_IGNORE_WORKSPACE: 'true', VITE_API_BASE_URL: apiOrigin } },
});

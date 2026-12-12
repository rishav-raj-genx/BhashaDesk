import { test as base, expect } from '@playwright/test';
import type { Page, APIRequestContext } from '@playwright/test';
import { spawn, execFile } from 'node:child_process';
import type { ChildProcess } from 'node:child_process';
import { once } from 'node:events';
import { mkdtemp, readFile, rm, writeFile, mkdir } from 'node:fs/promises';
import { tmpdir, arch, cpus, platform } from 'node:os';
import { resolve, join } from 'node:path';
import { promisify } from 'node:util';
import { z } from 'zod';
import { auditSchema } from '../src/api/client';

const execute = promisify(execFile);
const apiOrigin = z.url().parse(process.env['BH_BROWSER_API_ORIGIN']);
const consoleOrigin = z.url().parse(process.env['BH_BROWSER_CONSOLE_ORIGIN']);
const repository = resolve('..');
const credentialsSchema = z.object({ username: z.string(), password: z.string() });
const runSchema = z.object({ run_id: z.uuid(), cards: z.array(auditSchema).length(4), ticket: z.object({ ticket_id: z.uuid(), document_id: z.uuid() }) });
type Run = z.infer<typeof runSchema>;
interface Harness { root: string; credentials: z.infer<typeof credentialsSchema>; restart: () => Promise<void>; count: (runId: string | null) => Promise<number> }
let stage = 'setup';
async function safe(action: () => Promise<void>): Promise<void> {
  try { await action(); } catch { throw new Error(`Browser scenario failed at ${stage}; sensitive request and DOM details suppressed.`); }
}
async function json(response: { json: () => Promise<unknown> }): Promise<unknown> { const value: unknown = await response.json(); return value; }
const test = base.extend<{ backend: Harness }>({
  backend: async ({ browserName }, provide): Promise<void> => {
    if (browserName !== 'chromium') throw new Error('Chromium is required');
    const root = await mkdtemp(join(tmpdir(), 'bhashadesk-browser-'));
    let child: ChildProcess | null = null;
    async function start(): Promise<void> {
      child = spawn('uv', ['run', 'python', 'scripts/smoke.py', '--browser-server', '--root', root, '--api-origin', apiOrigin, '--console-origin', consoleOrigin], { cwd: repository, stdio: 'ignore', detached: true });
      await expect.poll(async (): Promise<boolean> => {
        try { return (await fetch(`${apiOrigin}/health/ready`, { signal: AbortSignal.timeout(1000) })).ok; } catch { return false; }
      }, { timeout: 30_000, intervals: [100, 250, 500] }).toBe(true);
    }
    async function stop(): Promise<void> {
      const serverProcess = child;
      if (serverProcess && serverProcess.exitCode === null && serverProcess.signalCode === null) {
        const exited = once(serverProcess, 'exit');
        let forced = false;
        const timeout = setTimeout((): void => { forced = true; if (serverProcess.pid) process.kill(-serverProcess.pid, 'SIGKILL'); }, 10_000);
        try { if (serverProcess.pid) process.kill(-serverProcess.pid, 'SIGTERM'); await exited; } finally { clearTimeout(timeout); }
        const shutDownCleanly = (): boolean => !forced;
        if (!shutDownCleanly()) throw new Error('Browser server shutdown deadline');
      }
      child = null;
    }
    try {
      await start();
      const credentials = credentialsSchema.parse(JSON.parse(await readFile(join(root, 'credentials.json'), 'utf8')));
      await provide({ root, credentials, restart: async (): Promise<void> => { await stop(); await start(); }, count: async (runId): Promise<number> => {
        const code = `import sys,json; from pathlib import Path; from uuid import UUID; from bhashadesk.store import Store; root=Path(sys.argv[1]).resolve()/'data'; run=sys.argv[2]; path=root/'demo'/UUID(run).hex if run else root; store=Store(path/'bhashadesk.sqlite3'); store.initialize();
with store.connection() as c:
 assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok'; assert c.execute('PRAGMA foreign_key_check').fetchall()==[]; assert c.execute("SELECT count(*) FROM approval_tickets WHERE status != 'PENDING' AND encrypted_code IS NOT NULL").fetchone()[0]==0; print(json.dumps(c.execute('SELECT count(*) FROM ledger_entries').fetchone()[0]))`;
        const result = await execute('uv', ['run', 'python', '-c', code, root, runId ?? ''], { cwd: repository });
        return z.number().int().parse(JSON.parse(result.stdout));
      } });
    } finally { try { await stop(); } finally { await rm(root, { recursive: true, force: true }); } }
  },
});
async function login(page: Page, backend: Harness): Promise<string> {
  stage = 'login page'; await page.goto('/');
  stage = 'username input';
  await page.getByLabel('Operator username').fill(backend.credentials.username);
  stage = 'password input';
  await page.getByLabel('Password', { exact: true }).fill(backend.credentials.password);
  page.on('requestfailed', req => { if (req.url().endsWith('/api/v1/operator/login')) stage = 'login transport ' + (req.failure()?.errorText ?? 'unknown'); });
  page.on('response', response => { if (response.url().endsWith('/api/v1/operator/login')) stage = 'login HTTP ' + String(response.status()); });
  stage = 'login response';
  await expect(page.getByRole('button', { name: 'Sign in', exact: true })).toBeEnabled();
  const response = page.waitForResponse(value => value.url().endsWith('/api/v1/operator/login'), { timeout: 10_000 });
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  const loginResponse = await response;
  stage = 'login parse ' + String(loginResponse.status());
  const session = z.object({ token: z.string().regex(/^[0-9a-f]{64}$/) }).parse(await json(loginResponse));
  stage = 'authenticated console';
  await expect(page.getByRole('button', { name: 'Sign out' })).toBeVisible();
  return session.token;
}
async function demo(page: Page): Promise<Run> {
  stage = 'real four-receipt demo';
  const response = page.waitForResponse(value => value.url().endsWith('/api/v1/demo/runs') && value.request().method() === 'POST');
  await page.getByRole('button', { name: 'Start synthetic demo', exact: true }).click();
  const run = runSchema.parse(await json(await response));
  await expect(page.getByTestId('demo-card')).toHaveCount(4);
  await expect(page.getByLabel('Displayed approval code')).toBeVisible();
  return run;
}
function headers(token: string, runId: string): Record<string, string> { return { Authorization: `Bearer ${token}`, 'X-Demo-Run': runId }; }
async function pendingKey(request: APIRequestContext, token: string, run: Run): Promise<string> {
  const response = await request.get(`${apiOrigin}/api/v1/elicitations/pending`, { headers: headers(token, run.run_id) });
  const pending = z.object({ tickets: z.array(z.object({ ticket_id: z.uuid(), idempotency_key: z.string() })) }).parse(await json(response));
  const ticket = pending.tickets.find(value => value.ticket_id === run.ticket.ticket_id);
  if (!ticket) throw new Error('Expected bound pending operation');
  return ticket.idempotency_key;
}
async function manualCode(page: Page): Promise<string> {
  const code = (await page.getByLabel('Displayed approval code').textContent())?.trim();
  if (!code || !/^\d{4}$/.test(code)) throw new Error('Expected active visible code');
  return code;
}
async function approve(page: Page, code: string): Promise<void> {
  stage = 'manual approval';
  await page.getByLabel('Enter the four-digit code manually').fill(code);
  await page.getByLabel('I confirm this invoice should be approved.').check();
  await page.getByRole('button', { name: 'Approve invoice', exact: true }).click();
  await expect(page.getByText('Request outcome: APPROVED')).toBeVisible();
  await expect(page.getByText('Loaded ledger entries: 1')).toBeVisible();
  await expect(page.getByLabel('Displayed approval code')).toHaveCount(0);
}

test('real HTTP/SQLite four-card demo, manual approval, retry and restart persistence', async ({ page, request, backend }): Promise<void> => {
  await safe(async (): Promise<void> => {
    const token = await login(page, backend); const started = performance.now(); const run = await demo(page); const fourCardMs = performance.now() - started;
    await writeFile(resolve('../artifacts/phase-5/browser-observed.json'), JSON.stringify(run.cards.map(card => ({ status: card.status, total: card.invoice?.total ?? null, candidateTotal: card.candidate?.total ?? null, issues: card.issues.map(issue => issue.code) })), null, 2));
    stage = 'exact fixture amounts and policy issues';
    const expected = [ ['1416.00', 'PASS', null], ['3068.00', 'NEEDS_REVIEW', 'GSTIN_REQUIRED'], ['1400.00', 'NEEDS_REVIEW', 'ARITHMETIC_MISMATCH'], ['15000.01', 'NEEDS_REVIEW', 'BILL_CAP_EXCEEDED'] ] as const;
    for (const [amount, status, issue] of expected) {
      stage = 'fixture status and issue ' + amount;
      const card = run.cards.find(value => value.invoice?.total === amount);
      expect(card?.status).toBe(status); expect(card?.issues.map(value => value.code)).toEqual(issue ? [issue, 'MISSING_EVIDENCE'] : []);
      const view = page.getByTestId('demo-card').filter({ hasText: card?.invoice?.invoice_number ?? 'missing' }); await expect(view).toContainText(`₹${amount.replace(/\B(?=(\d{3})+(?!\d))/g, ',')}`);
    }
    stage = 'warm timing bound'; expect(fourCardMs).toBeLessThanOrEqual(15_000); stage = 'initial SQLite counts'; expect(await backend.count(null)).toBe(0); expect(await backend.count(run.run_id)).toBe(0);
    const code = await manualCode(page); const key = await pendingKey(request, token, run); await approve(page, code);
    const clickToLedgerMs = performance.now() - started;
    stage = 'same-operation network replay';
    const replay = await request.post(`${apiOrigin}/api/v1/elicitations/${run.ticket.ticket_id}/approve`, { headers: { ...headers(token, run.run_id), 'Idempotency-Key': key }, data: { code, confirmed: true } }); expect(replay.status()).toBe(200);
    expect(await backend.count(run.run_id)).toBe(1); expect(await backend.count(null)).toBe(0);
    stage = 'dedicated backend restart fixture'; await backend.restart(); expect(await backend.count(run.run_id)).toBe(1);
    const ledger = await request.get(`${apiOrigin}/api/v1/ledger`, { headers: headers(token, run.run_id) }); expect(ledger.status()).toBe(200); expect(z.object({ entries: z.array(z.unknown()).length(1) }).safeParse(await json(ledger)).success).toBe(true);
    await mkdir(resolve('../artifacts/phase-5'), { recursive: true });
    await writeFile(resolve('../artifacts/phase-5/browser-timing.json'), JSON.stringify({ fourCardMs, clickToLedgerMs, humanTime: 'automated test-human typing included; not a human speed guarantee', warm: 'authenticated click; backend readiness warms OCR before timing', platform: platform(), arch: arch(), cpu: cpus()[0]?.model ?? 'unavailable', providerMode: 'offline', ledgerRowsAfterReplayAndRestart: 1 }, null, 2) + '\n');
  });
});
test('blocked submissions and cross-run documents stay isolated; exit clears transient state', async ({ page, request, backend }): Promise<void> => {
  await safe(async (): Promise<void> => {
    const token = await login(page, backend); const first = await demo(page);
    stage = 'blocked submit UI and endpoint';
    for (const card of first.cards.filter(value => value.status !== 'PASS')) {
      await page.getByRole('button', { name: `Review invoice ${card.invoice?.invoice_number ?? 'missing'}`, exact: true }).click();
      await expect(page.getByRole('button', { name: 'Request human approval', exact: true })).toBeDisabled();
      const response = await request.post(`${apiOrigin}/api/v1/documents/${card.document_id}/submit`, { headers: { ...headers(token, first.run_id), 'Idempotency-Key': crypto.randomUUID() } }); expect(response.status()).toBe(422);
    }
    await page.getByLabel('Enter the four-digit code manually').fill(await manualCode(page)); await page.getByRole('button', { name: 'Exit demo' }).click(); await expect(page.getByTestId('demo-card')).toHaveCount(0); await expect(page.getByLabel('Displayed approval code')).toHaveCount(0);
    const second = await demo(page); stage = 'cross-run ownership';
    const response = await request.get(`${apiOrigin}/api/v1/documents/${first.ticket.document_id}`, { headers: headers(token, second.run_id) }); expect(response.status()).toBe(404);
    await expect(page.getByLabel('Enter the four-digit code manually')).toHaveValue(''); expect(await backend.count(first.run_id)).toBe(0); expect(await backend.count(second.run_id)).toBe(0); expect(await backend.count(null)).toBe(0);
    const anonymous = await request.get(`${apiOrigin}/api/v1/elicitations/pending`); expect(anonymous.status()).toBe(401);
  });
});
test('wrong codes consume attempts and lock without writing the ledger', async ({ page, backend }): Promise<void> => {
  await safe(async (): Promise<void> => {
    await login(page, backend); const run = await demo(page); const correct = await manualCode(page); const wrong = correct === '0000' ? '0001' : '0000'; stage = 'wrong-code and lock handling';
    for (let attempt = 1; attempt <= 3; attempt += 1) {
      await page.getByLabel('Enter the four-digit code manually').fill(wrong); await page.getByLabel('I confirm this invoice should be approved.').check(); await page.getByRole('button', { name: 'Approve invoice', exact: true }).click();
      if (attempt < 3) await expect(page.getByText(`Attempts remaining: ${String(3 - attempt)}`, { exact: true })).toBeVisible();
    }
    await expect(page.getByText('Request outcome: LOCKED')).toBeVisible(); await expect(page.getByLabel('Displayed approval code')).toHaveCount(0); expect(await backend.count(run.run_id)).toBe(0);
  });
});
test('real rejection clears the active code and writes no ledger entry', async ({ page, backend }): Promise<void> => {
  await safe(async (): Promise<void> => { await login(page, backend); const run = await demo(page); stage = 'rejection'; await page.getByRole('button', { name: 'Reject request', exact: true }).click(); await expect(page.getByText('Request outcome: REJECTED')).toBeVisible(); await expect(page.getByLabel('Displayed approval code')).toHaveCount(0); expect(await backend.count(run.run_id)).toBe(0); });
});
test('expiry uses the real transaction with an injected test clock and unchanged five-minute TTL', async ({ page, backend }): Promise<void> => {
  await safe(async (): Promise<void> => {
    await login(page, backend); const run = await demo(page); const code = await manualCode(page); stage = 'server expiry clock fixture'; await writeFile(join(backend.root, 'clock-offset'), '301', { mode: 0o600 });
    await page.getByLabel('Enter the four-digit code manually').fill(code); await page.getByLabel('I confirm this invoice should be approved.').check(); await page.getByRole('button', { name: 'Approve invoice', exact: true }).click(); await expect(page.getByText('Request outcome: EXPIRED')).toBeVisible(); await expect(page.getByLabel('Displayed approval code')).toHaveCount(0); expect(await backend.count(run.run_id)).toBe(0);
  });
});
test('language, hostile corrected text, keyboard and responsive layouts', async ({ page, backend }): Promise<void> => {
  await safe(async (): Promise<void> => {
    await login(page, backend); const run = await demo(page); const card = run.cards.find(value => value.status === 'PASS'); if (!card?.invoice) throw new Error('Expected eligible invoice'); stage = 'hostile correction through actual endpoint';
    stage = 'select hostile-correction invoice'; await page.getByRole('button', { name: `Review invoice ${card.invoice.invoice_number}`, exact: true }).click(); const hostile = '<img src=x onerror=alert(1)>'; stage = 'fill hostile vendor'; await page.getByLabel('Vendor name', { exact: true }).fill(hostile); stage = 'submit correction'; const correction = page.waitForResponse(response => response.url().endsWith('/fields'), { timeout: 10_000 }); await page.getByRole('button', { name: 'Save corrections and re-audit', exact: true }).click(); const corrected = await correction; stage = 'corrected response ' + String(corrected.status()); const correctedAudit = auditSchema.safeParse(await json(corrected)); await writeFile(resolve('../artifacts/phase-5/correction-validation.json'), JSON.stringify(correctedAudit.success ? { valid: true, vendorMatches: correctedAudit.data.invoice?.vendor_name === hostile, revision: correctedAudit.data.revision } : { valid: false, issues: correctedAudit.error.issues.map(issue => ({ path: issue.path, code: issue.code })) })); await expect(page.getByRole('region', { name: 'Audit', exact: true }).locator('dd').filter({ hasText: hostile })).toHaveText(hostile); await expect(page.locator('img')).toHaveCount(0);
    stage = 'language and viewport overflow';
    for (const language of ['English', 'हिन्दी']) {
      await page.getByRole('button', { name: language, exact: true }).click(); await expect(page.locator('html')).toHaveAttribute('lang', language === 'English' ? 'en-IN' : 'hi-IN');
      for (const width of [360, 768, 1440]) { await page.setViewportSize({ width, height: 1000 }); expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true); }
    }
    stage = 'keyboard navigation'; await page.getByRole('button', { name: 'English', exact: true }).click(); await page.getByRole('button', { name: 'Exit demo' }).click(); await page.getByRole('button', { name: 'Sign out' }).click(); await page.reload(); await expect(page.getByRole('button', { name: 'Sign in', exact: true })).toBeVisible(); await page.keyboard.press('Tab'); await expect(page.getByRole('link', { name: 'Skip to workspace' })).toBeFocused(); await page.keyboard.press('Enter'); await expect(page.locator('main')).toBeFocused();
  });
});
test('simulated no-microphone capability uses typed commands with the real offline API', async ({ page, request, backend }): Promise<void> => {
  await safe(async (): Promise<void> => {
    await page.addInitScript((): void => { Object.defineProperty(window, 'SpeechRecognition', { value: undefined }); Object.defineProperty(window, 'webkitSpeechRecognition', { value: undefined }); Object.defineProperty(window, 'MediaRecorder', { value: undefined }); });
    const token = await login(page, backend); stage = 'typed fallback'; await expect(page.getByRole('button', { name: 'Start browser speech' })).toBeDisabled(); await page.getByLabel('Transcript or typed command').fill('audit'); await page.getByRole('button', { name: 'Review command', exact: true }).click(); await expect(page.getByText('Suggested intent: AUDIT')).toBeVisible();
    await page.getByLabel('Transcript or typed command').fill('approve this invoice'); await page.getByRole('button', { name: 'Review command', exact: true }).click(); await expect(page.getByText('Suggested intent: UNKNOWN')).toBeVisible();
    stage = 'real offline audio dependency outcome'; const wav = Buffer.alloc(48); wav.write('RIFF'); wav.writeUInt32LE(40, 4); wav.write('WAVEfmt ', 8); wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22); wav.writeUInt32LE(8000, 24); wav.writeUInt32LE(16000, 28); wav.writeUInt16LE(2, 32); wav.writeUInt16LE(16, 34); wav.write('data', 36); wav.writeUInt32LE(4, 40);
    const response = await request.post(`${apiOrigin}/api/v1/voice/audio`, { headers: { Authorization: `Bearer ${token}` }, multipart: { file: { name: 'synthetic.wav', mimeType: 'audio/wav', buffer: wav }, locale: 'en-IN', consent: 'true' } }); expect(response.status()).toBe(200); expect(z.object({ status: z.literal('transcript_needed'), reason: z.enum(['offline', 'missing_ffprobe']) }).safeParse(await json(response)).success).toBe(true); expect(await backend.count(null)).toBe(0);
  });
});

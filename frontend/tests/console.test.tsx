import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import App from '../src/App';
import AuditCard from '../src/components/AuditCard';
import { ApiClient, auditSchema, failure, issueCodes } from '../src/api/client';
import type { Audit, DocumentInfo, PublicSession } from '../src/api/client';
import { formatMoney, issueLabels, translations } from '../src/i18n';
import { consoleReducer, initialState } from '../src/state';

const documentId = '00000000-0000-4000-8000-000000000001';
const auditId = '00000000-0000-4000-8000-000000000002';
const ticketId = '00000000-0000-4000-8000-000000000003';
const session: PublicSession = {
  operator: {
    operator_id: documentId,
    workspace_id: auditId,
    session_id: ticketId,
    subject: 'unit-operator',
  },
  expiresAt: new Date(Date.now() + 1_800_000).toISOString(),
};
const receipt: DocumentInfo = {
  document_id: documentId,
  file_hash: 'b'.repeat(64),
  filename: 'synthetic.pdf',
  media_type: 'application/pdf',
  size_bytes: 10,
  created_at: '2026-01-01T00:00:00Z',
};
const token = Array.from(crypto.getRandomValues(new Uint8Array(32)), (byte) =>
  byte.toString(16).padStart(2, '0'),
).join('');
function loginBody(): object {
  return {
    token,
    token_type: 'Bearer',
    expires_at: new Date(Date.now() + 1_800_000).toISOString(),
    operator: session.operator,
  };
}
function makeAudit(status: Audit['status'] = 'PASS'): Audit {
  const invoice = {
    document_id: documentId,
    file_hash: receipt.file_hash,
    vendor_name: 'Synthetic Vendor',
    vendor_gstin: '99AAAAA0000A1ZR',
    invoice_number: 'SYN-0001',
    invoice_date: '2026-01-01',
    subtotal: '1200.00',
    gst: '216.00',
    total: '1416.00',
    currency: 'INR',
    evidence: [
      {
        field: 'total',
        source_page: 1,
        source_line: 8,
        text_span: 'Total INR 1416.00',
        extraction_method: 'pdf_text',
      },
    ],
  };
  return auditSchema.parse({
    audit_id: auditId,
    document_id: documentId,
    revision: 1,
    status,
    invoice: status === 'NEEDS_REVIEW' ? null : invoice,
    candidate: invoice,
    issues:
      status === 'PASS'
        ? []
        : [
            {
              code:
                status === 'BLOCKED' ? 'GSTIN_REQUIRED' : 'MISSING_EVIDENCE',
              message: 'Synthetic policy issue.',
            },
          ],
    created_at: receipt.created_at,
    provider_attempts: [{ provider: 'regex', outcome: 'success' }],
  });
}
function json(value: unknown, status = 200): Response {
  return Response.json(value, { status });
}
function errorResponse(status: number, code = 'CONFLICT'): Response {
  return json(
    {
      error: {
        code,
        message: 'Synthetic request failure.',
        trace_id: 'b'.repeat(32),
        retryable: status >= 500,
      },
    },
    status,
  );
}
interface UnitCall {
  path: string;
  init: RequestInit | undefined;
}
interface UnitBackendOptions {
  audit?: Audit;
  correctionConflict?: boolean;
  uploadUnauthorized?: boolean;
  submitErrorOnce?: boolean;
}
function unitBackend(options: UnitBackendOptions = {}): {
  fetcher: typeof fetch;
  calls: UnitCall[];
} {
  const calls: UnitCall[] = [];
  let submitFailed = false;
  const fetcher = vi.fn<typeof fetch>(
    async (input, init): Promise<Response> => {
      await Promise.resolve();
      const path = new URL(
        typeof input === 'string'
          ? input
          : input instanceof URL
            ? input.href
            : input.url,
      ).pathname;
      calls.push({ path, init });
      if (path.endsWith('/operator/login')) return json(loginBody());
      if (path.endsWith('/operator/logout')) return json({ status: 'ok' });
      if (path.endsWith('/elicitations/pending')) return json({ tickets: [] });
      if (path.endsWith('/operator/me')) return json(session.operator);
      if (path === '/api/v1/documents')
        return options.uploadUnauthorized
          ? errorResponse(401, 'INVALID_OPERATOR_SESSION')
          : json(receipt, 201);
      if (path.endsWith('/audit')) return json(options.audit ?? makeAudit());
      if (path.endsWith('/fields'))
        return options.correctionConflict
          ? errorResponse(409)
          : json({ ...makeAudit(), audit_id: ticketId, revision: 2 });
      if (path.endsWith('/submit')) {
        if (options.submitErrorOnce && !submitFailed) {
          submitFailed = true;
          return errorResponse(503, 'STORAGE_BUSY');
        }
        return json({
          ticket_id: ticketId,
          document_id: documentId,
          audit_id: auditId,
          status: 'PENDING',
          created_at: receipt.created_at,
          expires_at: '2026-01-01T00:05:00Z',
        });
      }
      if (path.endsWith('/content'))
        return new Response('synthetic', {
          headers: { 'Content-Type': 'application/pdf' },
        });
      return errorResponse(404, 'DOCUMENT_NOT_FOUND');
    },
  );
  return { fetcher, calls };
}
const clients: ApiClient[] = [];
function client(
  fetcher: typeof fetch,
  onUnauthorized: () => void = (): void => {},
  timeoutMs = 30_000,
): ApiClient {
  const api = new ApiClient({
    baseUrl: 'http://127.0.0.1:8000',
    fetcher,
    onUnauthorized,
    timeoutMs,
  });
  clients.push(api);
  return api;
}
afterEach((): void => {
  for (const api of clients) api.clearSession();
  clients.length = 0;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});
async function signIn(): Promise<void> {
  const user = userEvent.setup();
  await user.type(screen.getByLabelText('Operator username'), 'unit-operator');
  await user.type(screen.getByLabelText('Password'), crypto.randomUUID());
  await user.click(screen.getByRole('button', { name: 'Sign in' }));
  await screen.findByRole('button', { name: 'Sign out' });
}
async function uploadAndAudit(): Promise<void> {
  const user = userEvent.setup();
  await user.upload(
    screen.getByLabelText('Receipt file'),
    new File(['synthetic'], 'synthetic.pdf', { type: 'application/pdf' }),
  );
  await user.click(screen.getByRole('button', { name: 'Upload receipt' }));
  await screen.findByText('synthetic.pdf');
  await user.click(screen.getByRole('button', { name: 'Run audit' }));
  await screen.findByRole('button', { name: 'Request human approval' });
}

describe('unit API transport tests — requests are stubbed, not browser integration', (): void => {
  it('rejects invalid configuration before transmitting credentials', async (): Promise<void> => {
    const fetcher = vi.fn<typeof fetch>();
    for (const baseUrl of [
      '',
      'http://remote.example',
      'https://user:password@example.test',
      'https://example.test/path',
    ]) {
      const api = new ApiClient({
        baseUrl,
        fetcher,
        onUnauthorized: (): void => {},
      });
      expect(
        await api.login('unit-operator', crypto.randomUUID()),
      ).toMatchObject({ ok: false, error: { kind: 'configuration' } });
    }
    expect(fetcher).not.toHaveBeenCalled();
  });
  it('validates success and error envelopes and rejects malformed JSON', async (): Promise<void> => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(json({ token: 'wrong' }))
      .mockResolvedValueOnce(new Response('{'))
      .mockResolvedValueOnce(json({ detail: 'untrusted' }, 500));
    const api = client(fetcher);
    for (let index = 0; index < 3; index += 1)
      expect(
        await api.login('unit-operator', crypto.randomUUID()),
      ).toMatchObject({ ok: false, error: { kind: 'schema' } });
  });
  it('authenticates requests without cookies and only returns public session data', async (): Promise<void> => {
    const backend = unitBackend();
    const api = client(backend.fetcher);
    const login = await api.login('unit-operator', crypto.randomUUID());
    expect(login).toMatchObject({
      ok: true,
      value: { operator: session.operator },
    });
    expect(JSON.stringify(login)).not.toContain(token);
    expect(await api.me()).toMatchObject({ ok: true, value: session.operator });
    expect(
      new Headers(backend.calls[1]?.init?.headers).get('Authorization'),
    ).toBe(`Bearer ${token}`);
    expect(backend.calls[1]?.init).toMatchObject({
      credentials: 'omit',
      mode: 'cors',
      redirect: 'error',
      cache: 'no-store',
    });
    await api.logout();
    expect(await api.me()).toMatchObject({ ok: false });
    expect(backend.calls).toHaveLength(3);
  });
  it('invalidates the session even when a 401 has an invalid envelope', async (): Promise<void> => {
    const unauthorized = vi.fn<() => void>();
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(json(loginBody()))
      .mockResolvedValueOnce(json({}, 401));
    const api = client(fetcher, unauthorized);
    await api.login('unit-operator', crypto.randomUUID());
    await api.me();
    expect(unauthorized).toHaveBeenCalledOnce();
    expect(await api.me()).toMatchObject({ ok: false });
    expect(fetcher).toHaveBeenCalledTimes(2);
  });
  it('clears local session even if logout revocation fails', async (): Promise<void> => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(json(loginBody()))
      .mockRejectedValueOnce(new TypeError('unit transport offline'));
    const api = client(fetcher);
    await api.login('unit-operator', crypto.randomUUID());
    expect(await api.logout()).toMatchObject({
      ok: false,
      error: { kind: 'network' },
    });
    expect(await api.me()).toMatchObject({ ok: false });
  });
  it('rejects wrong document IDs and unsafe PASS results', async (): Promise<void> => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(json(loginBody()))
      .mockResolvedValueOnce(json({ ...makeAudit(), document_id: ticketId }))
      .mockResolvedValueOnce(json({ ...makeAudit(), invoice: null }))
      .mockResolvedValueOnce(
        json({
          ...makeAudit(),
          invoice: { ...makeAudit().invoice, total: 1416 },
        }),
      );
    const api = client(fetcher);
    await api.login('unit-operator', crypto.randomUUID());
    for (let index = 0; index < 3; index += 1)
      expect(await api.audit(documentId)).toMatchObject({
        ok: false,
        error: { kind: 'schema' },
      });
  });
  it('does not accept a late response after document/run context cancellation', async (): Promise<void> => {
    let resolveResponse: (response: Response) => void = (): void => {
      throw new Error('request not started');
    };
    const delayed = new Promise<Response>((resolve) => {
      resolveResponse = resolve;
    });
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(json(loginBody()))
      .mockReturnValueOnce(delayed);
    const api = client(fetcher);
    await api.login('unit-operator', crypto.randomUUID());
    const request = api.audit(documentId);
    api.selectRun(ticketId);
    resolveResponse(json(makeAudit()));
    expect(await request).toMatchObject({
      ok: false,
      error: { kind: 'aborted' },
    });
    expect(fetcher.mock.calls[1]?.[1]?.signal?.aborted).toBe(true);
  });
  it('aborts external signals and enforces finite request timeouts', async (): Promise<void> => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(json(loginBody()))
      .mockImplementation(
        async (_input, init): Promise<Response> =>
          new Promise((_resolve, reject) => {
            if (init?.signal?.aborted)
              reject(new DOMException('cancelled', 'AbortError'));
            else
              init?.signal?.addEventListener(
                'abort',
                (): void => {
                  reject(new DOMException('cancelled', 'AbortError'));
                },
                { once: true },
              );
          }),
      );
    const api = client(fetcher, (): void => {}, 20);
    await api.login('unit-operator', crypto.randomUUID());
    expect(await api.me()).toMatchObject({
      ok: false,
      error: { kind: 'timeout', retryable: true },
    });
    const controller = new AbortController();
    const request = api.me(controller.signal);
    controller.abort();
    expect(await request).toMatchObject({
      ok: false,
      error: { kind: 'aborted' },
    });
  });
  it('sends revision preconditions and refuses invalid correction amounts locally', async (): Promise<void> => {
    const backend = unitBackend();
    const api = client(backend.fetcher);
    await api.login('unit-operator', crypto.randomUUID());
    expect(await api.correct(documentId, 1, { total: '1.234' })).toMatchObject({
      ok: false,
    });
    expect(backend.calls).toHaveLength(1);
    expect(
      await api.correct(documentId, 1, { total: '1416.00' }),
    ).toMatchObject({ ok: true, value: { revision: 2 } });
    expect(backend.calls[1]?.init).toMatchObject({
      method: 'PATCH',
      body: JSON.stringify({
        expected_revision: 1,
        fields: { total: '1416.00' },
      }),
    });
  });
  it('expires and clears authenticated requests without another server round trip', async (): Promise<void> => {
    vi.useFakeTimers();
    try {
      const backend = unitBackend();
      const expired = vi.fn<() => void>();
      const api = client(backend.fetcher, expired);
      await api.login('unit-operator', crypto.randomUUID());
      await vi.advanceTimersByTimeAsync(1_800_001);
      expect(expired).toHaveBeenCalledOnce();
      expect(await api.me()).toMatchObject({ ok: false });
      expect(backend.calls).toHaveLength(1);
    } finally {
      vi.useRealTimers();
    }
  });
  it('validates every future client response and sends bound run, pagination and multipart fields', async (): Promise<void> => {
    const ticket = {
      ticket_id: ticketId,
      document_id: documentId,
      audit_id: auditId,
      status: 'PENDING',
      created_at: receipt.created_at,
      expires_at: '2026-01-01T00:05:00Z',
    };
    const key = crypto.randomUUID();
    const code = String(crypto.getRandomValues(new Uint16Array(1))[0] ?? 0)
      .padStart(4, '0')
      .slice(-4);
    const responses = [
      loginBody(),
      receipt,
      { tickets: [{ ...ticket, code, idempotency_key: key }] },
      { entries: [], next_cursor: null },
      { run_id: ticketId, cards: Array.from({ length: 4 }, () => makeAudit()), ticket, elapsed_seconds: 1 },
      {
        text: 'audit',
        locale: 'en-IN',
        source: 'typed',
        intent: 'AUDIT',
        confirmation_required: true,
        guidance: 'Review first.',
      },
      {
        status: 'transcript_needed',
        reason: 'offline',
        guidance: 'Type a command.',
      },
    ];
    const fetcher = vi.fn<typeof fetch>();
    for (const response of responses)
      fetcher.mockResolvedValueOnce(json(response));
    const api = client(fetcher);
    await api.login('unit-operator', crypto.randomUUID());
    api.selectRun(ticketId);
    expect(await api.getDocument(documentId)).toMatchObject({ ok: true });
    expect(await api.pending()).toMatchObject({
      ok: true,
      value: { tickets: [{ code, idempotency_key: key }] },
    });
    expect(await api.ledger(documentId)).toMatchObject({ ok: true });
    expect(await api.demo(ticketId)).toMatchObject({ ok: true });
    expect(
      await api.transcript({ text: 'audit', locale: 'en-IN', source: 'typed' }),
    ).toMatchObject({ ok: true });
    expect(
      await api.audio(
        new File(['unit'], 'unit.wav', { type: 'audio/wav' }),
        'hi-IN',
        false,
      ),
    ).toMatchObject({ ok: true, value: { reason: 'offline' } });
    const ledgerUrl = fetcher.mock.calls[3]?.[0];
    expect(typeof ledgerUrl === 'string' ? ledgerUrl : '').toContain(
      `cursor=${documentId}`,
    );
    expect(
      new Headers(fetcher.mock.calls[2]?.[1]?.headers).get('X-Demo-Run'),
    ).toBe(ticketId);
    const audioBody = fetcher.mock.calls[6]?.[1]?.body;
    expect(audioBody).toBeInstanceOf(FormData);
    if (!(audioBody instanceof FormData))
      throw new Error('Expected multipart audio');
    expect(audioBody.get('locale')).toBe('hi-IN');
    expect(audioBody.get('consent')).toBe('false');
    const roundTrip = await api.approve(ticketId, code, true, key);
    expect(roundTrip).toMatchObject({ ok: false, error: { kind: 'network' } });
    expect(fetcher.mock.calls[7]?.[1]).toMatchObject({
      method: 'POST',
      body: JSON.stringify({ code, confirmed: true }),
    });
    expect(
      new Headers(fetcher.mock.calls[7]?.[1]?.headers).get('Idempotency-Key'),
    ).toBe(key);
    fetcher.mockResolvedValueOnce(json({ ...ticket, status: 'REJECTED' }));
    expect(await api.reject(ticketId)).toMatchObject({ ok: true });
    expect(fetcher.mock.calls[8]?.[1]?.method).toBe('POST');
    api.selectRun(null);
    fetcher.mockResolvedValueOnce(
      json({
        run_id: ticketId,
        cards: Array.from({ length: 4 }, () => makeAudit()),
        ticket,
        elapsed_seconds: 1,
      }),
    );
    expect(await api.demo()).toMatchObject({ ok: true });
    expect(fetcher.mock.calls[9]?.[1]?.method).toBe('POST');
  });
  it('classifies a timeout during response parsing as retryable, not cancelled', async (): Promise<void> => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(json(loginBody()))
      .mockImplementation((_input, init): Promise<Response> => {
        const stream = new ReadableStream<Uint8Array>({
          start(controller): void {
            init?.signal?.addEventListener(
              'abort',
              (): void => {
                controller.error(new DOMException('timeout', 'AbortError'));
              },
              { once: true },
            );
          },
        });
        return Promise.resolve(
          new Response(stream, {
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      });
    const api = client(fetcher, (): void => {}, 20);
    await api.login('unit-operator', crypto.randomUUID());
    expect(await api.me()).toMatchObject({
      ok: false,
      error: { kind: 'timeout', retryable: true },
    });
  });
});

describe('unit console components — real handlers with stubbed fetch', (): void => {
  it('renders named empty regions and blocks unconfigured sign-in', (): void => {
    render(<App apiBaseUrl="" />);
    for (const name of ['Upload', 'Audit', 'Approval'])
      expect(screen.getByRole('region', { name })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeDisabled();
    expect(screen.getByText('No document selected.')).toBeVisible();
  });
  it('logs in, clears password, uploads, audits, requests a ticket and logs out without browser storage', async (): Promise<void> => {
    const backend = unitBackend();
    const local = vi.spyOn(Storage.prototype, 'setItem');
    render(
      <App apiBaseUrl="http://127.0.0.1:8000" fetcher={backend.fetcher} />,
    );
    await signIn();
    await uploadAndAudit();
    expect(screen.getByText('₹1,416.00')).toBeVisible();
    await userEvent.click(
      screen.getByRole('button', { name: 'Request human approval' }),
    );
    await screen.findByText(/Approval request received/);
    const submitCall = backend.calls.find((call) =>
      call.path.endsWith('/submit'),
    );
    expect(
      new Headers(submitCall?.init?.headers).get('Idempotency-Key'),
    ).toMatch(/^[0-9a-f-]{36}$/);
    expect(
      backend.calls.some((call) => /\/approve$|\/reject$/.test(call.path)),
    ).toBe(false);
    await userEvent.click(screen.getByRole('button', { name: 'Sign out' }));
    await screen.findByRole('button', { name: 'Sign in' });
    expect(screen.getByLabelText('Password')).toHaveValue('');
    expect(screen.queryByText('Synthetic Vendor')).not.toBeInTheDocument();
    expect(screen.queryByText(ticketId)).not.toBeInTheDocument();
    expect(local).not.toHaveBeenCalled();
  });
  it.each(['BLOCKED', 'NEEDS_REVIEW'] as const)(
    'prevents %s submission',
    async (status): Promise<void> => {
      const backend = unitBackend({ audit: makeAudit(status) });
      render(
        <App apiBaseUrl="http://127.0.0.1:8000" fetcher={backend.fetcher} />,
      );
      await signIn();
      await uploadAndAudit();
      const submit = screen.getByRole('button', {
        name: 'Request human approval',
      });
      expect(submit).toBeDisabled();
      await userEvent.click(submit);
      expect(backend.calls.some((call) => call.path.endsWith('/submit'))).toBe(
        false,
      );
    },
  );
  it('erases the console session on unauthorized upload', async (): Promise<void> => {
    const backend = unitBackend({ uploadUnauthorized: true });
    render(
      <App apiBaseUrl="http://127.0.0.1:8000" fetcher={backend.fetcher} />,
    );
    await signIn();
    await userEvent.upload(
      screen.getByLabelText('Receipt file'),
      new File(['unit'], 'unit.pdf', { type: 'application/pdf' }),
    );
    await userEvent.click(
      screen.getByRole('button', { name: 'Upload receipt' }),
    );
    await screen.findByRole('button', { name: 'Sign in' });
    expect(screen.getByRole('alert')).toHaveTextContent('Your session ended.');
    expect(screen.queryByLabelText('Receipt file')).not.toBeInTheDocument();
  });
  it('keeps failed login passwords cleared and displays typed errors', async (): Promise<void> => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValue(errorResponse(401, 'OPERATOR_LOGIN_FAILED'));
    render(<App apiBaseUrl="http://127.0.0.1:8000" fetcher={fetcher} />);
    await userEvent.type(
      screen.getByLabelText('Operator username'),
      'unit-operator',
    );
    await userEvent.type(
      screen.getByLabelText('Password'),
      crypto.randomUUID(),
    );
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    await screen.findByRole('alert');
    expect(screen.getByLabelText('Password')).toHaveValue('');
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeEnabled();
  });
  it('requires a fresh audit after a correction conflict and preserves the draft', async (): Promise<void> => {
    const backend = unitBackend({ correctionConflict: true });
    render(
      <App apiBaseUrl="http://127.0.0.1:8000" fetcher={backend.fetcher} />,
    );
    await signIn();
    await uploadAndAudit();
    await userEvent.clear(screen.getByLabelText('Total'));
    await userEvent.type(screen.getByLabelText('Total'), '1400.00');
    await userEvent.click(
      screen.getByRole('button', { name: 'Save corrections and re-audit' }),
    );
    await waitFor((): void => {
      expect(
        screen.getAllByText(translations['en-IN'].conflict).length,
      ).toBeGreaterThan(0);
    });
    expect(screen.getByLabelText('Total')).toHaveValue('1400.00');
    expect(
      screen.getByRole('button', { name: 'Request human approval' }),
    ).toBeDisabled();
    expect(
      screen.getByRole('button', { name: 'Save corrections and re-audit' }),
    ).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Run audit' })).toBeEnabled();
  });
  it('replaces the audit with the new server revision after a real correction handler', async (): Promise<void> => {
    const backend = unitBackend();
    render(
      <App apiBaseUrl="http://127.0.0.1:8000" fetcher={backend.fetcher} />,
    );
    await signIn();
    await uploadAndAudit();
    await userEvent.clear(screen.getByLabelText('Vendor name'));
    await userEvent.type(
      screen.getByLabelText('Vendor name'),
      'Corrected vendor',
    );
    await userEvent.click(
      screen.getByRole('button', { name: 'Save corrections and re-audit' }),
    );
    await screen.findByText(/Revision: 2/);
    expect(
      backend.calls.find((call) => call.path.endsWith('/fields'))?.init?.body,
    ).toContain('"expected_revision":1');
    expect(screen.getByLabelText('Vendor name')).toHaveValue(
      'Synthetic Vendor',
    );
  });
  it('retains a stable submission key for an explicit retry and never retries automatically', async (): Promise<void> => {
    const backend = unitBackend({ submitErrorOnce: true });
    render(
      <App apiBaseUrl="http://127.0.0.1:8000" fetcher={backend.fetcher} />,
    );
    await signIn();
    await uploadAndAudit();
    await userEvent.click(
      screen.getByRole('button', { name: 'Request human approval' }),
    );
    await screen.findByRole('alert');
    expect(
      backend.calls.filter((call) => call.path.endsWith('/submit')),
    ).toHaveLength(1);
    await userEvent.click(
      screen.getByRole('button', { name: 'Request human approval' }),
    );
    await screen.findByText(/Approval request received/);
    const keys = backend.calls
      .filter((call) => call.path.endsWith('/submit'))
      .map((call) => new Headers(call.init?.headers).get('Idempotency-Key'));
    expect(keys).toHaveLength(2);
    expect(keys[0]).toBe(keys[1]);
  });
  it('downloads through authenticated fetch and revokes the private object URL on logout', async (): Promise<void> => {
    const create = vi
      .fn<(blob: Blob) => string>()
      .mockReturnValue('blob:unit-receipt');
    const revoke = vi.fn<(url: string) => void>();
    vi.stubGlobal(
      'URL',
      class extends URL {
        static override createObjectURL = create;
        static override revokeObjectURL = revoke;
      },
    );
    const backend = unitBackend();
    render(
      <App apiBaseUrl="http://127.0.0.1:8000" fetcher={backend.fetcher} />,
    );
    await signIn();
    await uploadAndAudit();
    await userEvent.click(
      screen.getByRole('button', { name: 'Prepare original download' }),
    );
    const link = await screen.findByRole('link', {
      name: 'Download original receipt',
    });
    expect(link).toHaveAttribute('download', 'synthetic.pdf');
    expect(link).toHaveAttribute('href', 'blob:unit-receipt');
    expect(
      new Headers(
        backend.calls.find((call) => call.path.endsWith('/content'))?.init
          ?.headers,
      ).get('Authorization'),
    ).toBe(`Bearer ${token}`);
    await userEvent.click(screen.getByRole('button', { name: 'Sign out' }));
    await screen.findByRole('button', { name: 'Sign in' });
    expect(revoke).toHaveBeenCalledWith('blob:unit-receipt');
  });
  it('invalidates previous PASS eligibility when a re-audit fails', async (): Promise<void> => {
    const backend = unitBackend();
    let calls = 0;
    const fetcher = vi.fn<typeof fetch>((input, init): Promise<Response> => {
      if (
        (typeof input === 'string'
          ? input
          : input instanceof URL
            ? input.href
            : input.url
        ).endsWith('/audit')
      ) {
        calls += 1;
        if (calls > 1) return Promise.resolve(errorResponse(503, 'OCR_BUSY'));
      }
      return backend.fetcher(input, init);
    });
    render(<App apiBaseUrl="http://127.0.0.1:8000" fetcher={fetcher} />);
    await signIn();
    await uploadAndAudit();
    await userEvent.click(screen.getByRole('button', { name: 'Run audit' }));
    await screen.findByText(translations['en-IN'].refresh);
    expect(
      screen.getByRole('button', { name: 'Request human approval' }),
    ).toBeDisabled();
    expect(
      screen.getByRole('button', { name: 'Save corrections and re-audit' }),
    ).toBeDisabled();
  });
  it('escapes hostile text and renders every issue label in both languages', (): void => {
    const audit = makeAudit('BLOCKED');
    const hostile = '<img src=x onerror=alert(1)>';
    const invoice = audit.invoice;
    if (!invoice) throw new Error('Fixture requires invoice');
    const allIssues: Audit = {
      ...audit,
      invoice: { ...invoice, vendor_name: hostile },
      issues: issueCodes.map((code) => ({
        code,
        message: hostile,
        field: null,
        evidence: [],
      })),
    };
    const props = {
      audit: allIssues,
      hasDocument: true,
      busy: false,
      conflict: false,
      needsRefresh: false,
      onAudit: vi.fn<() => Promise<void>>(),
      onCorrect: vi.fn<() => Promise<void>>(),
    };
    const { rerender, container } = render(
      <AuditCard {...props} language="en-IN" />,
    );
    expect(container.querySelector('img')).toBeNull();
    expect(screen.getAllByText(hostile).length).toBeGreaterThan(0);
    for (const label of Object.values(issueLabels['en-IN']))
      expect(screen.getByText(label)).toBeVisible();
    rerender(<AuditCard {...props} language="hi-IN" />);
    for (const label of Object.values(issueLabels['hi-IN']))
      expect(screen.getByText(label)).toBeVisible();
    expect(
      within(screen.getByRole('region', { name: 'जाँच' })).getByText(
        '₹1,416.00',
      ),
    ).toBeVisible();
  });
  it('switches language with an equal keyset and preserves exact decimal money', async (): Promise<void> => {
    render(<App apiBaseUrl="" />);
    await userEvent.click(screen.getByRole('button', { name: 'हिन्दी' }));
    expect(document.documentElement.lang).toBe('hi-IN');
    expect(screen.getByRole('region', { name: 'अपलोड' })).toBeVisible();
    expect(Object.keys(translations['en-IN']).sort()).toEqual(
      Object.keys(translations['hi-IN']).sort(),
    );
    expect(formatMoney('15000.01')).toBe('₹15,000.01');
    expect(formatMoney('9007199254740993.01')).toBe(
      '₹9,007,199,254,740,993.01',
    );
  });
  it('rejects an oversized upload before invoking the endpoint', async (): Promise<void> => {
    const backend = unitBackend();
    render(
      <App apiBaseUrl="http://127.0.0.1:8000" fetcher={backend.fetcher} />,
    );
    await signIn();
    const file = new File(['unit'], 'large.pdf', { type: 'application/pdf' });
    Object.defineProperty(file, 'size', { value: 10_000_001 });
    fireEvent.change(screen.getByLabelText('Receipt file'), {
      target: { files: [file] },
    });
    await userEvent.click(
      screen.getByRole('button', { name: 'Upload receipt' }),
    );
    expect(screen.getByRole('alert')).toHaveTextContent(
      translations['en-IN'].fileInvalid,
    );
    expect(
      backend.calls.filter((call) => call.path === '/api/v1/documents'),
    ).toHaveLength(0);
  });
  it('renders busy login state and suppresses duplicate clicks', async (): Promise<void> => {
    let finish: (response: Response) => void = (): void => {
      throw new Error('not started');
    };
    const fetcher = vi.fn<typeof fetch>(
      () =>
        new Promise<Response>((resolve) => {
          finish = resolve;
        }),
    );
    render(<App apiBaseUrl="http://127.0.0.1:8000" fetcher={fetcher} />);
    await userEvent.type(
      screen.getByLabelText('Operator username'),
      'unit-operator',
    );
    await userEvent.type(
      screen.getByLabelText('Password'),
      crypto.randomUUID(),
    );
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(screen.getByRole('button', { name: 'Working…' })).toBeDisabled();
    expect(screen.getByLabelText('Password')).toHaveValue('');
    expect(fetcher).toHaveBeenCalledOnce();
    finish(json(loginBody()));
    await screen.findByRole('button', { name: 'Sign out' });
  });
  it('clears audit and run state on session termination', (): void => {
    let state = consoleReducer(initialState, { type: 'login', session });
    state = consoleReducer(state, {
      type: 'context',
      context: { kind: 'demo', runId: ticketId },
    });
    state = consoleReducer(state, { type: 'uploaded', document: receipt });
    state = consoleReducer(state, { type: 'audited', audit: makeAudit() });
    expect(
      consoleReducer(state, {
        type: 'signed-out',
        error: failure('http', 'SESSION_ENDED'),
      }),
    ).toEqual({
      status: 'signedOut',
      language: 'en-IN',
      login: 'idle',
      error: failure('http', 'SESSION_ENDED'),
    });
  });
});

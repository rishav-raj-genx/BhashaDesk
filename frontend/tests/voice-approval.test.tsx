import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
} from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiClient } from '../src/api/client';
import type { Locale, PendingTicket } from '../src/api/client';
import ApprovalQueue from '../src/components/ApprovalQueue';
import type { ApprovalQueueProps } from '../src/components/ApprovalQueue';
import VoiceControls from '../src/components/VoiceControls';
import App from '../src/App';
import { useVoice } from '../src/hooks/useVoice';

const documentId = '00000000-0000-4000-8000-000000000011';
const auditId = '00000000-0000-4000-8000-000000000012';
const ticketId = '00000000-0000-4000-8000-000000000013';
const sessionId = '00000000-0000-4000-8000-000000000014';
const key = crypto.randomUUID();
const code = String(crypto.getRandomValues(new Uint16Array(1))[0] ?? 0)
  .padStart(4, '0')
  .slice(-4);
const clients: ApiClient[] = [];
const originalDevices = Object.getOwnPropertyDescriptor(
  navigator,
  'mediaDevices',
);
function ticket(): PendingTicket {
  return {
    ticket_id: ticketId,
    document_id: documentId,
    audit_id: auditId,
    status: 'PENDING',
    created_at: new Date().toISOString(),
    expires_at: new Date(Date.now() + 300_000).toISOString(),
    attempts: 0,
    max_attempts: 3,
    code,
    idempotency_key: key,
  };
}
function json(value: unknown, status = 200): Response {
  return Response.json(value, { status });
}
function error(
  status: number,
  errorCode: string,
  remaining: number | null = null,
): Response {
  return json(
    {
      error: {
        code: errorCode,
        message: 'Synthetic failure.',
        trace_id: 'a'.repeat(32),
        retryable: status >= 500,
        remaining_attempts: remaining,
      },
    },
    status,
  );
}
function path(input: Parameters<typeof fetch>[0]): string {
  return new URL(
    typeof input === 'string'
      ? input
      : input instanceof URL
        ? input.href
        : input.url,
  ).pathname;
}
interface Call {
  path: string;
  init: RequestInit | undefined;
}
interface Transport {
  fetcher: typeof fetch;
  calls: Call[];
}
function transport(
  handler: (
    route: string,
    init: RequestInit | undefined,
  ) => Promise<Response> = (): Promise<Response> => Promise.resolve(json({})),
): Transport {
  const calls: Call[] = [];
  const fetcher = vi.fn<typeof fetch>((input, init): Promise<Response> => {
    const route = path(input);
    calls.push({ path: route, init });
    if (route.endsWith('/operator/login'))
      return Promise.resolve(
        json({
          token: 'a'.repeat(64),
          token_type: 'Bearer',
          expires_at: new Date(Date.now() + 1_800_000).toISOString(),
          operator: {
            operator_id: documentId,
            workspace_id: auditId,
            session_id: sessionId,
            subject: 'unit-operator',
          },
        }),
      );
    return handler(route, init);
  });
  return { fetcher, calls };
}
async function apiFor(backend: Transport): Promise<ApiClient> {
  const api = new ApiClient({
    baseUrl: 'http://127.0.0.1:8000',
    fetcher: backend.fetcher,
    onUnauthorized: (): void => {},
  });
  clients.push(api);
  await api.login('unit-operator', crypto.randomUUID());
  return api;
}
function queueProps(api: ApiClient): ApprovalQueueProps {
  return {
    api,
    tickets: [],
    invoices: [
      {
        auditId,
        invoiceNumber: 'SYN-001',
        vendor: 'Synthetic vendor',
        total: '1416.00',
      },
    ],
    selectedRunId: null,
    workspaceId: auditId,
    sessionId,
    locale: 'en-IN',
    clockEstimate: { offsetMs: 0 },
    disabled: false,
    onBusyChange: vi.fn<(value: boolean) => void>(),
    onApproved: vi
      .fn<ApprovalQueueProps['onApproved']>()
      .mockResolvedValue(undefined),
    onRejected: vi
      .fn<ApprovalQueueProps['onRejected']>()
      .mockResolvedValue(undefined),
    onTerminal: vi
      .fn<ApprovalQueueProps['onTerminal']>()
      .mockResolvedValue(undefined),
  };
}
function fillManual(): void {
  fireEvent.change(
    screen.getByLabelText('Enter the four-digit code manually'),
    { target: { value: code } },
  );
  fireEvent.click(
    screen.getByLabelText('I confirm this invoice should be approved.'),
  );
}
async function tick(ms: number): Promise<void> {
  await act(async (): Promise<void> => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}
afterEach((): void => {
  for (const api of clients) api.clearSession();
  clients.length = 0;
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  if (originalDevices)
    Object.defineProperty(navigator, 'mediaDevices', originalDevices);
  else Reflect.deleteProperty(navigator, 'mediaDevices');
  FakeSpeech.instances = [];
  FakeRecorder.instances = [];
  FakeRecorder.isTypeSupported.mockReset().mockReturnValue(true);
});

describe('unit manual approvals — stubbed HTTP, no live backend', (): void => {
  it('only polls with an authenticated session, no faster than five seconds, and pauses when hidden', async (): Promise<void> => {
    vi.useFakeTimers();
    const backend = transport(
      (): Promise<Response> => Promise.resolve(json({ tickets: [ticket()] })),
    );
    const api = await apiFor(backend);
    const visibility = vi
      .spyOn(document, 'visibilityState', 'get')
      .mockReturnValue('visible');
    const props = queueProps(api);
    const { unmount } = render(<ApprovalQueue {...props} />);
    await tick(0);
    expect(screen.getByLabelText('Displayed approval code')).toHaveTextContent(
      code,
    );
    expect(
      screen.getByLabelText('Enter the four-digit code manually'),
    ).toHaveValue('');
    expect(
      backend.calls.filter((call) => call.path.endsWith('/pending')),
    ).toHaveLength(1);
    await tick(4_999);
    expect(
      backend.calls.filter((call) => call.path.endsWith('/pending')),
    ).toHaveLength(1);
    await tick(1);
    expect(
      backend.calls.filter((call) => call.path.endsWith('/pending')),
    ).toHaveLength(2);
    visibility.mockReturnValue('hidden');
    fireEvent(document, new Event('visibilitychange'));
    expect(
      screen.queryByLabelText('Displayed approval code'),
    ).not.toBeInTheDocument();
    await tick(15_000);
    expect(
      backend.calls.filter((call) => call.path.endsWith('/pending')),
    ).toHaveLength(2);
    visibility.mockReturnValue('visible');
    fireEvent(document, new Event('visibilitychange'));
    await tick(0);
    expect(
      backend.calls.filter((call) => call.path.endsWith('/pending')),
    ).toHaveLength(3);
    unmount();
    api.clearSession();
    render(<ApprovalQueue {...props} />);
    await tick(10_000);
    expect(
      backend.calls.filter((call) => call.path.endsWith('/pending')),
    ).toHaveLength(3);
  });
  it('requires separate manual input and confirmation, uses a stable bound retry key and disables duplicates', async (): Promise<void> => {
    const backend = transport(
      (route): Promise<Response> =>
        Promise.resolve(
          route.endsWith('/pending')
            ? json({ tickets: [ticket()] })
            : error(503, 'STORAGE_BUSY'),
        ),
    );
    const api = await apiFor(backend);
    const storage = vi.spyOn(Storage.prototype, 'setItem');
    render(<ApprovalQueue {...queueProps(api)} />);
    await screen.findByLabelText('Displayed approval code');
    expect(
      screen.getByRole('button', { name: 'Approve invoice' }),
    ).toBeDisabled();
    expect(
      backend.calls.filter((call) => call.path.endsWith('/approve')),
    ).toHaveLength(0);
    fillManual();
    fireEvent.click(screen.getByRole('button', { name: 'Approve invoice' }));
    expect(
      screen.getByRole('button', { name: 'Approve invoice' }),
    ).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Approve invoice' }));
    await screen.findByRole('alert');
    expect(
      screen.getByLabelText('Enter the four-digit code manually'),
    ).toHaveValue('');
    expect(
      screen.getByLabelText('I confirm this invoice should be approved.'),
    ).not.toBeChecked();
    fillManual();
    fireEvent.click(screen.getByRole('button', { name: 'Approve invoice' }));
    await waitFor((): void => {
      expect(
        backend.calls.filter((call) => call.path.endsWith('/approve')),
      ).toHaveLength(2);
    });
    const actions = backend.calls.filter((call) =>
      call.path.endsWith('/approve'),
    );
    expect(
      actions.map((call) =>
        new Headers(call.init?.headers).get('Idempotency-Key'),
      ),
    ).toEqual([key, key]);
    expect(actions[0]?.init?.body).toBe(
      JSON.stringify({ code, confirmed: true }),
    );
    expect(storage).not.toHaveBeenCalled();
    expect(actions.every((call) => !call.path.includes(code))).toBe(true);
  });
  it.each([
    [410, 'TICKET_EXPIRED', 'EXPIRED'],
    [423, 'TICKET_LOCKED', 'LOCKED'],
    [409, 'TICKET_INVALIDATED', 'INVALIDATED'],
    [404, 'TICKET_NOT_FOUND', 'INVALIDATED'],
  ] as const)(
    'clears code/input for terminal HTTP %s and refreshes public state',
    async (status, errorCode, terminal): Promise<void> => {
      const backend = transport(
        (route): Promise<Response> =>
          Promise.resolve(
            route.endsWith('/pending')
              ? json({ tickets: [ticket()] })
              : error(status, errorCode),
          ),
      );
      const api = await apiFor(backend);
      const props = queueProps(api);
      render(<ApprovalQueue {...props} />);
      await screen.findByLabelText('Displayed approval code');
      fillManual();
      fireEvent.click(screen.getByRole('button', { name: 'Approve invoice' }));
      await screen.findByText(`Request outcome: ${terminal}`);
      expect(
        screen.queryByLabelText('Displayed approval code'),
      ).not.toBeInTheDocument();
      expect(
        screen.queryByLabelText('Enter the four-digit code manually'),
      ).not.toBeInTheDocument();
      expect(props.onTerminal).toHaveBeenCalledWith(
        expect.objectContaining({ status: terminal }),
        expect.any(AbortSignal),
      );
      expect(
        JSON.stringify(vi.mocked(props.onTerminal).mock.calls),
      ).not.toContain(`"code"`);
    },
  );
  it('updates remaining attempts for a wrong code without terminating a pending ticket', async (): Promise<void> => {
    const backend = transport(
      (route): Promise<Response> =>
        Promise.resolve(
          route.endsWith('/pending')
            ? json({ tickets: [ticket()] })
            : error(422, 'WRONG_CODE', 2),
        ),
    );
    const api = await apiFor(backend);
    const props = queueProps(api);
    render(<ApprovalQueue {...props} />);
    await screen.findByLabelText('Displayed approval code');
    fillManual();
    fireEvent.click(screen.getByRole('button', { name: 'Approve invoice' }));
    await screen.findByText('Attempts remaining: 2');
    expect(screen.getByText('Attempts used: 1 / 3')).toBeVisible();
    expect(
      screen.getByLabelText('Enter the four-digit code manually'),
    ).toHaveValue('');
    expect(props.onTerminal).not.toHaveBeenCalled();
  });
  it('handles rejection explicitly, clears secrets and invokes the rejection refresh callback', async (): Promise<void> => {
    const current = ticket();
    const {
      code: ignoredCode,
      idempotency_key: ignoredKey,
      ...publicValue
    } = current;
    expect(ignoredCode).toBe(code);
    expect(ignoredKey).toBe(key);
    const backend = transport(
      (route): Promise<Response> =>
        Promise.resolve(
          route.endsWith('/pending')
            ? json({ tickets: [current] })
            : json({ ...publicValue, status: 'REJECTED' }),
        ),
    );
    const api = await apiFor(backend);
    const props = queueProps(api);
    render(<ApprovalQueue {...props} />);
    await screen.findByLabelText('Displayed approval code');
    fireEvent.click(screen.getByRole('button', { name: 'Reject request' }));
    await screen.findByText('Request outcome: REJECTED');
    expect(props.onRejected).toHaveBeenCalledOnce();
    expect(
      screen.queryByLabelText('Displayed approval code'),
    ).not.toBeInTheDocument();
    const call = backend.calls.find((value) => value.path.endsWith('/reject'));
    expect(new Headers(call?.init?.headers).get('Idempotency-Key')).toMatch(
      /^[0-9a-f-]{36}$/,
    );
  });
  it('accepts an already-approved replay only with its committed ledger entry', async (): Promise<void> => {
    const invoice = {
      document_id: documentId,
      file_hash: 'a'.repeat(64),
      vendor_name: 'Synthetic vendor',
      vendor_gstin: null,
      invoice_number: 'SYN-001',
      invoice_date: '2026-01-01',
      subtotal: '1200.00',
      gst: '216.00',
      total: '1416.00',
    };
    const result = {
      ticket_id: ticketId,
      status: 'APPROVED',
      remaining_attempts: 2,
      ledger_entry: {
        ledger_id: sessionId,
        workspace_id: auditId,
        ticket_id: ticketId,
        audit_id: auditId,
        subject: 'unit-operator',
        client_id: 'unit-console',
        idempotency_key: key,
        invoice,
        created_at: new Date().toISOString(),
      },
    };
    const backend = transport(
      (route): Promise<Response> =>
        Promise.resolve(
          route.endsWith('/pending')
            ? json({ tickets: [ticket()] })
            : json(result),
        ),
    );
    const api = await apiFor(backend);
    const props = queueProps(api);
    render(<ApprovalQueue {...props} />);
    await screen.findByLabelText('Displayed approval code');
    fillManual();
    fireEvent.click(screen.getByRole('button', { name: 'Approve invoice' }));
    await screen.findByText('Request outcome: APPROVED');
    expect(props.onApproved).toHaveBeenCalledOnce();
    expect(
      screen.queryByLabelText('Displayed approval code'),
    ).not.toBeInTheDocument();
  });
  it('hides expired codes, aborts in-flight work on logout and clears form state on run remount', async (): Promise<void> => {
    vi.useFakeTimers();
    const current = {
      ...ticket(),
      expires_at: new Date(Date.now() + 2000).toISOString(),
    };
    const backend = transport(
      (): Promise<Response> => Promise.resolve(json({ tickets: [current] })),
    );
    const api = await apiFor(backend);
    const props = queueProps(api);
    const { unmount } = render(<ApprovalQueue {...props} />);
    await tick(0);
    fillManual();
    await tick(2000);
    expect(
      screen.queryByLabelText('Displayed approval code'),
    ).not.toBeInTheDocument();
    unmount();
    const freshBackend = transport(
      (): Promise<Response> => Promise.resolve(json({ tickets: [ticket()] })),
    );
    const fresh = await apiFor(freshBackend);
    render(
      <ApprovalQueue
        {...queueProps(fresh)}
        key="new-run"
        selectedRunId={ticketId}
      />,
    );
    await tick(0);
    expect(
      screen.getByLabelText('Enter the four-digit code manually'),
    ).toHaveValue('');
  });
  it('cancels a late pending fetch on unmount and never publishes its codes', async (): Promise<void> => {
    let finish: (response: Response) => void = (): void => {
      throw new Error('not started');
    };
    const pending = new Promise<Response>((resolve) => {
      finish = resolve;
    });
    const backend = transport((): Promise<Response> => pending);
    const api = await apiFor(backend);
    const props = queueProps(api);
    const view = render(<ApprovalQueue {...props} />);
    await waitFor((): void => {
      expect(backend.calls).toHaveLength(2);
    });
    const signal = backend.calls[1]?.init?.signal;
    view.unmount();
    expect(signal?.aborted).toBe(true);
    await act(async (): Promise<void> => {
      finish(json({ tickets: [ticket()] }));
      await Promise.resolve();
    });
    expect(
      screen.queryByLabelText('Displayed approval code'),
    ).not.toBeInTheDocument();
    expect(props.onApproved).not.toHaveBeenCalled();
  });
  it('refreshes public state when polling observes a ticket disappear on the server', async (): Promise<void> => {
    vi.useFakeTimers();
    let reads = 0;
    const backend = transport((): Promise<Response> => {
      reads += 1;
      return Promise.resolve(json({ tickets: reads === 1 ? [ticket()] : [] }));
    });
    const api = await apiFor(backend);
    const props = queueProps(api);
    render(<ApprovalQueue {...props} />);
    await tick(0);
    await tick(5000);
    expect(props.onTerminal).toHaveBeenCalledOnce();
    expect(
      screen.queryByLabelText('Displayed approval code'),
    ).not.toBeInTheDocument();
    expect(
      JSON.stringify(vi.mocked(props.onTerminal).mock.calls),
    ).not.toContain('"code"');
  });
  it('clears displayed/manual codes and stops browser capture on console logout', async (): Promise<void> => {
    const mic = microphone();
    vi.stubGlobal('SpeechRecognition', FakeSpeech);
    const backend = transport(
      (route): Promise<Response> =>
        Promise.resolve(
          route.endsWith('/pending')
            ? json({ tickets: [ticket()] })
            : json({ status: 'ok' }),
        ),
    );
    render(
      <App apiBaseUrl="http://127.0.0.1:8000" fetcher={backend.fetcher} />,
    );
    fireEvent.change(screen.getByLabelText('Operator username'), {
      target: { value: 'unit-operator' },
    });
    fireEvent.change(screen.getByLabelText('Password'), {
      target: { value: crypto.randomUUID() },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    await screen.findByLabelText('Displayed approval code');
    fillManual();
    fireEvent.click(
      screen.getByRole('button', { name: 'Start browser speech' }),
    );
    await waitFor((): void => {
      expect(FakeSpeech.instances).toHaveLength(1);
    });
    const capture = speech();
    fireEvent.click(screen.getByRole('button', { name: 'Sign out' }));
    await screen.findByRole('button', { name: 'Sign in' });
    expect(
      screen.queryByLabelText('Displayed approval code'),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByLabelText('Enter the four-digit code manually'),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByLabelText('Transcript or typed command'),
    ).not.toBeInTheDocument();
    expect(capture.abort).toHaveBeenCalled();
    expect(mic.stop).toHaveBeenCalled();
  });
  it('refreshes the real console ledger and selected audit after a manual approval handler', async (): Promise<void> => {
    const current = ticket();
    const publicValue = {
      ticket_id: ticketId,
      document_id: documentId,
      audit_id: auditId,
      status: 'PENDING',
      created_at: current.created_at,
      expires_at: current.expires_at,
    };
    const invoice = {
      document_id: documentId,
      file_hash: 'a'.repeat(64),
      vendor_name: 'Synthetic vendor',
      vendor_gstin: '99AAAAA0000A1ZR',
      invoice_number: 'SYN-001',
      invoice_date: '2026-01-01',
      subtotal: '1200.00',
      gst: '216.00',
      total: '1416.00',
    };
    const entry = {
      ledger_id: sessionId,
      workspace_id: auditId,
      ticket_id: ticketId,
      audit_id: auditId,
      subject: 'unit-operator',
      client_id: 'unit-console',
      idempotency_key: key,
      invoice,
      created_at: current.created_at,
    };
    let approved = false;
    const backend = transport((route): Promise<Response> => {
      if (route.endsWith('/pending'))
        return Promise.resolve(json({ tickets: approved ? [] : [current] }));
      if (route === '/api/v1/documents')
        return Promise.resolve(
          json(
            {
              document_id: documentId,
              file_hash: invoice.file_hash,
              filename: 'synthetic.pdf',
              media_type: 'application/pdf',
              size_bytes: 4,
              created_at: current.created_at,
            },
            201,
          ),
        );
      if (route.endsWith('/audit'))
        return Promise.resolve(
          json({
            audit_id: approved ? sessionId : auditId,
            document_id: documentId,
            revision: approved ? 2 : 1,
            status: approved ? 'BLOCKED' : 'PASS',
            invoice,
            issues: approved
              ? [{ code: 'DUPLICATE_FILE', message: 'Already committed.' }]
              : [],
            created_at: current.created_at,
          }),
        );
      if (route.endsWith('/submit')) return Promise.resolve(json(publicValue));
      if (route.endsWith('/approve')) {
        approved = true;
        return Promise.resolve(
          json({
            ticket_id: ticketId,
            status: 'APPROVED',
            remaining_attempts: 2,
            ledger_entry: entry,
          }),
        );
      }
      if (route.endsWith('/ledger'))
        return Promise.resolve(json({ entries: [entry], next_cursor: null }));
      return Promise.resolve(error(404, 'DOCUMENT_NOT_FOUND'));
    });
    render(
      <App apiBaseUrl="http://127.0.0.1:8000" fetcher={backend.fetcher} />,
    );
    fireEvent.change(screen.getByLabelText('Operator username'), {
      target: { value: 'unit-operator' },
    });
    fireEvent.change(screen.getByLabelText('Password'), {
      target: { value: crypto.randomUUID() },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    await screen.findByLabelText('Receipt file');
    fireEvent.change(screen.getByLabelText('Receipt file'), {
      target: {
        files: [
          new File(['unit'], 'synthetic.pdf', { type: 'application/pdf' }),
        ],
      },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Upload receipt' }));
    await screen.findByText('synthetic.pdf');
    fireEvent.click(screen.getByRole('button', { name: 'Run audit' }));
    await screen.findByRole('button', { name: 'Request human approval' });
    fireEvent.click(
      screen.getByRole('button', { name: 'Request human approval' }),
    );
    await screen.findByText(/Approval request received/);
    await screen.findByLabelText('Displayed approval code');
    fillManual();
    fireEvent.click(screen.getByRole('button', { name: 'Approve invoice' }));
    await screen.findByText('Loaded ledger entries: 1');
    await screen.findByText('BLOCKED · Blocked');
    expect(
      backend.calls.filter((call) => call.path.endsWith('/audit')),
    ).toHaveLength(2);
    expect(
      screen.queryByLabelText('Displayed approval code'),
    ).not.toBeInTheDocument();
  });
});

interface TestStream {
  getTracks: () => { stop: () => void }[];
}
function microphone(): {
  stream: TestStream;
  stop: ReturnType<typeof vi.fn<() => void>>;
  getUserMedia: ReturnType<typeof vi.fn<() => Promise<TestStream>>>;
} {
  const stop = vi.fn<() => void>();
  const stream = { getTracks: (): { stop: () => void }[] => [{ stop }] };
  const getUserMedia = vi
    .fn<() => Promise<TestStream>>()
    .mockResolvedValue(stream);
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true,
    value: { getUserMedia },
  });
  return { stream, stop, getUserMedia };
}
interface TestSpeechEvent {
  resultIndex: number;
  results: { isFinal: boolean; length: number; 0: { transcript: string } }[];
}
class FakeSpeech {
  static instances: FakeSpeech[] = [];
  lang = '';
  continuous = false;
  interimResults = false;
  onresult: ((event: TestSpeechEvent) => void) | null = null;
  onerror: ((event: { error: string }) => void) | null = null;
  onend: (() => void) | null = null;
  start = vi.fn<() => void>();
  stop = vi.fn<() => void>(() => {
    this.onend?.();
  });
  abort = vi.fn<() => void>();
  constructor() {
    FakeSpeech.instances.push(this);
  }
  emit(text: string, final = true): void {
    this.onresult?.({
      resultIndex: 0,
      results: [{ isFinal: final, length: 1, 0: { transcript: text } }],
    });
  }
}
class FakeRecorder {
  static instances: FakeRecorder[] = [];
  static isTypeSupported = vi
    .fn<(mime: string) => boolean>()
    .mockReturnValue(true);
  state: RecordingState = 'inactive';
  ondataavailable: ((event: { data: Blob }) => void) | null = null;
  onstop: (() => void) | null = null;
  onerror: (() => void) | null = null;
  start = vi.fn<(timeslice: number) => void>(() => {
    this.state = 'recording';
  });
  stop = vi.fn<() => void>(() => {
    this.state = 'inactive';
    this.ondataavailable?.({ data: new Blob(['unit audio']) });
    this.onstop?.();
  });
  constructor(
    _stream: unknown,
    readonly options: MediaRecorderOptions,
  ) {
    FakeRecorder.instances.push(this);
  }
}
function speech(): FakeSpeech {
  const instance = FakeSpeech.instances.at(-1);
  if (!instance) throw new Error('Expected speech adapter');
  return instance;
}
function recorder(): FakeRecorder {
  const instance = FakeRecorder.instances.at(-1);
  if (!instance) throw new Error('Expected recorder adapter');
  return instance;
}
function suggestion(
  text = 'audit',
  source = 'typed',
  locale = 'en-IN',
): object {
  return {
    text,
    source,
    locale,
    intent: 'UNKNOWN',
    confirmation_required: true,
    guidance: 'Review manually.',
  };
}

describe('unit browser voice adapters — no real microphone or cloud ASR', (): void => {
  it('supports typed fallback when capture APIs are unavailable and cannot approve or reject', async (): Promise<void> => {
    vi.stubGlobal('SpeechRecognition', undefined);
    vi.stubGlobal('webkitSpeechRecognition', undefined);
    vi.stubGlobal('MediaRecorder', undefined);
    const backend = transport(
      (): Promise<Response> =>
        Promise.resolve(json(suggestion('approve invoice'))),
    );
    const api = await apiFor(backend);
    render(<VoiceControls api={api} locale="en-IN" />);
    expect(
      screen.getByRole('button', { name: 'Start browser speech' }),
    ).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Transcript or typed command'), {
      target: { value: 'approve invoice' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Review command' }));
    await screen.findByText('Suggested intent: UNKNOWN');
    expect(
      backend.calls
        .filter((call) => !call.path.endsWith('/operator/login'))
        .map((call) => call.path),
    ).toEqual(['/api/v1/voice/transcripts']);
    expect(
      screen.queryByRole('button', { name: 'Approve invoice' }),
    ).not.toBeInTheDocument();
  });
  it('requests microphone permission on a gesture, displays interim/final review and uses the selected locale', async (): Promise<void> => {
    const mic = microphone();
    vi.stubGlobal('SpeechRecognition', FakeSpeech);
    const backend = transport(
      (): Promise<Response> =>
        Promise.resolve(json(suggestion('जाँच', 'browser', 'hi-IN'))),
    );
    const api = await apiFor(backend);
    const { result } = renderHook(() => useVoice('hi-IN', api));
    expect(mic.getUserMedia).not.toHaveBeenCalled();
    await act(async (): Promise<void> => {
      await result.current.startSpeech();
    });
    expect(speech().lang).toBe('hi-IN');
    act((): void => {
      speech().emit('जाँ', false);
    });
    expect(result.current.state).toMatchObject({
      kind: 'listening',
      interim: 'जाँ',
    });
    act((): void => {
      speech().emit('जाँच');
      result.current.stop();
    });
    expect(result.current.state).toMatchObject({
      kind: 'review',
      text: 'जाँच',
      suggestion: null,
    });
    expect(mic.stop).toHaveBeenCalled();
    expect(backend.calls).toHaveLength(1);
    await act(async (): Promise<void> => {
      await result.current.normalize();
    });
    expect(backend.calls[1]?.init?.body).toBe(
      JSON.stringify({ text: 'जाँच', locale: 'hi-IN', source: 'browser' }),
    );
  });
  it('handles denied permission and Web Speech errors with typed fallback', async (): Promise<void> => {
    const mic = microphone();
    vi.stubGlobal('webkitSpeechRecognition', FakeSpeech);
    mic.getUserMedia.mockRejectedValueOnce(
      new DOMException('denied', 'NotAllowedError'),
    );
    const api = await apiFor(transport());
    const { result } = renderHook(() => useVoice('en-IN', api));
    await act(async (): Promise<void> => {
      await result.current.startSpeech();
    });
    expect(result.current.state).toMatchObject({
      kind: 'error',
      code: 'MICROPHONE_DENIED',
    });
    await act(async (): Promise<void> => {
      await result.current.startSpeech();
    });
    act((): void => {
      speech().onerror?.({ error: 'network' });
    });
    expect(result.current.state).toMatchObject({
      kind: 'error',
      code: 'SPEECH_FAILED',
    });
    expect(mic.stop).toHaveBeenCalled();
    act((): void => {
      result.current.setText('audit');
    });
    expect(result.current.state).toMatchObject({ kind: 'idle', text: 'audit' });
  });
  it('requires cloud consent and a supported MIME before acquiring a recording stream', async (): Promise<void> => {
    const mic = microphone();
    vi.stubGlobal('MediaRecorder', FakeRecorder);
    const api = await apiFor(transport());
    const { result } = renderHook(() => useVoice('en-IN', api));
    await act(async (): Promise<void> => {
      await result.current.startRecording(false);
    });
    expect(result.current.state).toMatchObject({ code: 'CONSENT_REQUIRED' });
    FakeRecorder.isTypeSupported.mockReturnValue(false);
    await act(async (): Promise<void> => {
      await result.current.startRecording(true);
    });
    expect(result.current.state).toMatchObject({ code: 'UNSUPPORTED_AUDIO' });
    expect(mic.getUserMedia).not.toHaveBeenCalled();
  });
  it('negotiates Ogg/Opus and uses a consented provider response only for review', async (): Promise<void> => {
    const mic = microphone();
    vi.stubGlobal('MediaRecorder', FakeRecorder);
    FakeRecorder.isTypeSupported.mockImplementation((mime) =>
      mime.startsWith('audio/ogg'),
    );
    const backend = transport(
      (): Promise<Response> =>
        Promise.resolve(
          json({
            status: 'transcribed',
            text: 'audit',
            suggestion: suggestion('audit', 'groq'),
          }),
        ),
    );
    const api = await apiFor(backend);
    const { result } = renderHook(() => useVoice('en-IN', api));
    await act(async (): Promise<void> => {
      await result.current.startRecording(true);
    });
    expect(recorder().options.mimeType).toBe('audio/ogg;codecs=opus');
    await act(async (): Promise<void> => {
      result.current.stop();
      await Promise.resolve();
    });
    await waitFor((): void => {
      expect(result.current.state).toMatchObject({
        kind: 'review',
        text: 'audit',
      });
    });
    expect(mic.stop).toHaveBeenCalled();
    const body = backend.calls[1]?.init?.body;
    if (!(body instanceof FormData)) throw new Error('Expected multipart');
    expect(body.get('consent')).toBe('true');
    expect(backend.calls[1]?.path).toBe('/api/v1/voice/audio');
  });
  it.each(['offline', 'provider_unavailable', 'missing_ffprobe'] as const)(
    'preserves typed text on provider %s',
    async (reason): Promise<void> => {
      microphone();
      vi.stubGlobal('MediaRecorder', FakeRecorder);
      const api = await apiFor(
        transport(
          (): Promise<Response> =>
            Promise.resolve(
              json({
                status: 'transcript_needed',
                reason,
                guidance: 'Type a command.',
              }),
            ),
        ),
      );
      const { result } = renderHook(() => useVoice('en-IN', api));
      act((): void => {
        result.current.setText('keep this command');
      });
      await act(async (): Promise<void> => {
        await result.current.startRecording(true);
      });
      await act(async (): Promise<void> => {
        result.current.stop();
        await Promise.resolve();
      });
      await waitFor((): void => {
        expect(result.current.state).toMatchObject({
          kind: 'error',
          text: 'keep this command',
          code: reason,
        });
      });
    },
  );
  it('enforces recorder size and 60-second bounds without sending oversized/late audio', async (): Promise<void> => {
    vi.useFakeTimers();
    const mic = microphone();
    vi.stubGlobal('MediaRecorder', FakeRecorder);
    const backend = transport();
    const api = await apiFor(backend);
    const { result } = renderHook(() => useVoice('en-IN', api));
    await act(async (): Promise<void> => {
      await result.current.startRecording(true);
    });
    const oversized = new Blob(['unit']);
    Object.defineProperty(oversized, 'size', { value: 10_000_001 });
    act((): void => {
      recorder().ondataavailable?.({ data: oversized });
    });
    expect(result.current.state).toMatchObject({ code: 'AUDIO_TOO_LARGE' });
    await act(async (): Promise<void> => {
      await result.current.startRecording(true);
    });
    await tick(60_000);
    expect(result.current.state).toMatchObject({ code: 'AUDIO_TIME_LIMIT' });
    expect(mic.stop).toHaveBeenCalled();
    expect(backend.calls).toHaveLength(1);
  });
  it('stops capture on locale switch, visibility loss and unmount', async (): Promise<void> => {
    const mic = microphone();
    vi.stubGlobal('SpeechRecognition', FakeSpeech);
    const api = await apiFor(transport());
    const { result, rerender, unmount } = renderHook(
      ({ locale }: { locale: Locale }) => useVoice(locale, api),
      { initialProps: { locale: 'en-IN' as Locale } },
    );
    await act(async (): Promise<void> => {
      await result.current.startSpeech();
    });
    const first = speech();
    rerender({ locale: 'hi-IN' });
    expect(first.abort).toHaveBeenCalled();
    expect(first.onresult).toBeNull();
    expect(result.current.state.kind).toBe('idle');
    await act(async (): Promise<void> => {
      await result.current.startSpeech();
    });
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    fireEvent(document, new Event('visibilitychange'));
    expect(speech().abort).toHaveBeenCalled();
    expect(result.current.state.kind).toBe('idle');
    unmount();
    expect(mic.stop).toHaveBeenCalled();
  });
  it('disposes late microphone grants and aborted transcript requests', async (): Promise<void> => {
    const mic = microphone();
    let grant: (value: TestStream) => void = (): void => {
      throw new Error('not started');
    };
    mic.getUserMedia.mockReturnValueOnce(
      new Promise((resolve) => {
        grant = resolve;
      }),
    );
    vi.stubGlobal('SpeechRecognition', FakeSpeech);
    const api = await apiFor(transport());
    const { result, unmount } = renderHook(() => useVoice('en-IN', api));
    let pending: Promise<void> | null = null;
    act((): void => {
      pending = result.current.startSpeech();
    });
    unmount();
    await act(async (): Promise<void> => {
      grant(mic.stream);
      await pending;
    });
    expect(mic.stop).toHaveBeenCalled();
    expect(FakeSpeech.instances).toHaveLength(0);
  });
  it('normalizes local bridge transcripts through the same suggestion-only endpoint and preserves text on error', async (): Promise<void> => {
    const backend = transport(
      (): Promise<Response> =>
        Promise.resolve(error(503, 'DEPENDENCY_UNAVAILABLE')),
    );
    const api = await apiFor(backend);
    const { result } = renderHook(() => useVoice('en-IN', api));
    act((): void => {
      result.current.setText('approve this invoice');
    });
    await act(async (): Promise<void> => {
      await result.current.normalize('whisperkit');
    });
    expect(result.current.state).toMatchObject({
      kind: 'error',
      text: 'approve this invoice',
    });
    expect(backend.calls[1]?.init?.body).toContain('"source":"whisperkit"');
    expect(
      backend.calls.some((call) => /\/approve$|\/reject$/.test(call.path)),
    ).toBe(false);
  });
  it('aborts an in-flight normalized transcript and ignores late results', async (): Promise<void> => {
    let finish: (response: Response) => void = (): void => {
      throw new Error('not started');
    };
    const backend = transport(
      (): Promise<Response> =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    const api = await apiFor(backend);
    const { result } = renderHook(() => useVoice('en-IN', api));
    act((): void => {
      result.current.setText('audit');
    });
    let pending: Promise<void> | null = null;
    act((): void => {
      pending = result.current.normalize();
    });
    expect(result.current.state.kind).toBe('transcribing');
    act((): void => {
      result.current.abort();
    });
    expect(backend.calls[1]?.init?.signal?.aborted).toBe(true);
    await act(async (): Promise<void> => {
      finish(json(suggestion()));
      await pending;
    });
    expect(result.current.state).toMatchObject({ kind: 'idle', text: 'audit' });
  });
  it('stops a recorder on unmount without uploading its buffered audio', async (): Promise<void> => {
    const mic = microphone();
    vi.stubGlobal('MediaRecorder', FakeRecorder);
    const backend = transport();
    const api = await apiFor(backend);
    const { result, unmount } = renderHook(() => useVoice('en-IN', api));
    await act(async (): Promise<void> => {
      await result.current.startRecording(true);
    });
    const capture = recorder();
    unmount();
    expect(capture.stop).toHaveBeenCalled();
    expect(capture.onstop).toBeNull();
    expect(mic.stop).toHaveBeenCalled();
    expect(backend.calls).toHaveLength(1);
  });
});

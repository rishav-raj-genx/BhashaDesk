import { z } from 'zod';
import type { components } from './schema';

type Wire = components['schemas'];
const uuid = z.uuid();
const timestamp = z.iso.datetime({ offset: true });
const text = z.string().min(1).max(256);
const money = z.string().regex(/^(0|[1-9]\d*)\.\d{2}$/);
const field = z.enum([
  'vendor_name',
  'vendor_gstin',
  'invoice_number',
  'invoice_date',
  'subtotal',
  'gst',
  'total',
  'currency',
]);
const evidenceSchema = z.strictObject({
  field,
  source_page: z.number().int().min(1).max(20),
  source_line: z.number().int().positive(),
  text_span: z.string().min(1).max(4096),
  extraction_method: z.enum([
    'pdf_text',
    'ocr',
    'regex',
    'gemini',
    'groq',
    'human',
    'mixed',
  ]),
}) satisfies z.ZodType<Wire['FieldEvidence']>;
const candidateSchema = z.strictObject({
  document_id: uuid,
  file_hash: z.string().regex(/^[0-9a-f]{64}$/),
  vendor_name: text.nullable().default(null),
  vendor_gstin: z.string().min(1).max(64).nullable().default(null),
  invoice_number: text.nullable().default(null),
  invoice_date: z.iso.date().nullable().default(null),
  subtotal: money.nullable().default(null),
  gst: money.nullable().default(null),
  total: money.nullable().default(null),
  currency: z.literal('INR').default('INR'),
  evidence: z.array(evidenceSchema).default([]),
}) satisfies z.ZodType<Wire['InvoiceCandidate']>;
const invoiceSchema = candidateSchema.extend({
  vendor_name: text,
  invoice_number: text,
  invoice_date: z.iso.date(),
  subtotal: money,
  gst: money,
  total: money,
}) satisfies z.ZodType<Wire['Invoice']>;
export const issueCodes = [
  'GSTIN_REQUIRED',
  'GSTIN_INVALID',
  'ARITHMETIC_MISMATCH',
  'BILL_CAP_EXCEEDED',
  'DUPLICATE_FILE',
  'DUPLICATE_INVOICE',
  'MISSING_EVIDENCE',
  'CONFLICTING_EVIDENCE',
  'UNSUPPORTED_GSTIN_FORMAT',
] as const;
const issueSchema = z.strictObject({
  code: z.enum(issueCodes),
  message: text,
  field: field.nullable().default(null),
  evidence: z.array(evidenceSchema).default([]),
});
export const auditSchema = z
  .strictObject({
    audit_id: uuid,
    document_id: uuid,
    revision: z.number().int().positive(),
    policy_version: z.literal('sop-v1').default('sop-v1'),
    status: z.enum(['PASS', 'BLOCKED', 'NEEDS_REVIEW']),
    invoice: invoiceSchema.nullable(),
    candidate: candidateSchema.nullable().default(null),
    issues: z.array(issueSchema),
    created_at: timestamp,
    provider_attempts: z
      .array(
        z.strictObject({
          provider: z.enum(['gemini', 'groq', 'regex']),
          outcome: z.enum([
            'success',
            'missing_key',
            'timeout',
            'rate_limit',
            'auth_failure',
            'unavailable',
            'invalid_output',
            'invalid_evidence',
            'busy',
            'circuit_open',
          ]),
        }),
      )
      .default([]),
  })
  .refine(
    (audit) =>
      (audit.invoice === null ||
        audit.invoice.document_id === audit.document_id) &&
      (audit.candidate === null ||
        audit.candidate.document_id === audit.document_id) &&
      (audit.status === 'PASS'
        ? audit.invoice !== null && audit.issues.length === 0
        : audit.issues.length > 0),
  ) satisfies z.ZodType<Wire['AuditResult']>;
const operatorSchema = z.strictObject({
  operator_id: uuid,
  workspace_id: uuid,
  subject: text,
  session_id: uuid,
}) satisfies z.ZodType<Wire['OperatorPrincipal']>;
const loginSchema = z.strictObject({
  token: z.string().regex(/^[0-9a-f]{64}$/),
  token_type: z.literal('Bearer'),
  expires_at: timestamp,
  operator: operatorSchema,
}) satisfies z.ZodType<Wire['LoginResponse']>;
export const documentSchema = z.strictObject({
  document_id: uuid,
  file_hash: z.string().regex(/^[0-9a-f]{64}$/),
  filename: text,
  media_type: z.enum([
    'application/pdf',
    'image/png',
    'image/jpeg',
    'image/webp',
  ]),
  size_bytes: z.number().int().min(1).max(10_000_000),
  created_at: timestamp,
}) satisfies z.ZodType<Wire['DocumentResponse']>;
const ticketShape = {
  ticket_id: uuid,
  document_id: uuid,
  audit_id: uuid,
  status: z.enum([
    'PENDING',
    'APPROVED',
    'LOCKED',
    'EXPIRED',
    'REJECTED',
    'INVALIDATED',
  ]),
  created_at: timestamp,
  expires_at: timestamp,
  attempts: z.number().int().min(0).max(3).default(0),
  max_attempts: z.literal(3).default(3),
};
const ticketSchema = z.strictObject(ticketShape) satisfies z.ZodType<
  Wire['TicketPublic']
>;
const pendingSchema = z.strictObject({
  tickets: z.array(
    z.strictObject({
      ...ticketShape,
      code: z.string().regex(/^\d{4}$/),
      idempotency_key: text,
    }),
  ),
}) satisfies z.ZodType<Wire['PendingResponse']>;
const ledgerEntrySchema = z.strictObject({
  ledger_id: uuid,
  workspace_id: uuid,
  ticket_id: uuid,
  audit_id: uuid,
  subject: text,
  client_id: z.string().min(1).max(2048),
  idempotency_key: text,
  invoice: invoiceSchema,
  created_at: timestamp,
});
const ledgerSchema = z.strictObject({
  entries: z.array(ledgerEntrySchema),
  next_cursor: uuid.nullable(),
}) satisfies z.ZodType<Wire['LedgerPage']>;
const approvalSchema = z
  .strictObject({
    ticket_id: uuid,
    status: ticketShape.status,
    ledger_entry: ledgerEntrySchema.nullable().default(null),
    remaining_attempts: z.number().int().min(0).max(3),
  })
  .refine((result) =>
    result.status === 'APPROVED'
      ? result.ledger_entry !== null &&
        result.ledger_entry.ticket_id === result.ticket_id
      : result.ledger_entry === null,
  ) satisfies z.ZodType<Wire['ApprovalResult']>;
const demoSchema = z.strictObject({
  run_id: uuid,
  cards: z.array(auditSchema).length(4),
  ticket: ticketSchema,
  elapsed_seconds: z.number().nonnegative(),
}) satisfies z.ZodType<Wire['DemoRun']>;
const suggestionSchema = z.strictObject({
  text: z.string().min(1).max(4000),
  locale: z.enum(['hi-IN', 'en-IN']),
  source: z.enum(['browser', 'whisperkit', 'vaani', 'typed', 'groq']),
  document_id: uuid.nullable().default(null),
  intent: z.enum(['UPLOAD', 'AUDIT', 'SUBMIT', 'SHOW_PENDING', 'UNKNOWN']),
  confirmation_required: z.literal(true).default(true),
  guidance: z.string(),
}) satisfies z.ZodType<Wire['VoiceSuggestion']>;
const audioSchema = z.discriminatedUnion('status', [
  z.strictObject({
    status: z.literal('transcribed'),
    text: z.string().min(1).max(4000),
    suggestion: suggestionSchema.nullable().default(null),
  }),
  z.strictObject({
    status: z.literal('transcript_needed'),
    reason: z.enum([
      'consent_required',
      'offline',
      'missing_key',
      'missing_ffprobe',
      'rate_limited',
      'timeout',
      'provider_unavailable',
      'busy',
      'invalid_provider_output',
    ]),
    guidance: z.string(),
  }),
]);
const errorSchema = z.strictObject({
  error: z.strictObject({
    code: z.string().regex(/^[A-Z][A-Z0-9_]{0,63}$/),
    message: text,
    trace_id: z.string().regex(/^[0-9a-f]{32}$/),
    retryable: z.boolean(),
    remaining_attempts: z.number().int().min(0).max(3).nullable().optional(),
  }),
});
export const correctionSchema = z
  .strictObject({
    vendor_name: text.optional(),
    vendor_gstin: z.string().trim().min(1).max(64).nullable().optional(),
    invoice_number: text.optional(),
    invoice_date: z.iso.date().optional(),
    subtotal: money.optional(),
    gst: money.optional(),
    total: money.optional(),
    currency: z.literal('INR').optional(),
  })
  .refine((value) => Object.keys(value).length > 0);

export type Audit = z.infer<typeof auditSchema>;
export type DocumentInfo = z.infer<typeof documentSchema>;
export type Ticket = z.infer<typeof ticketSchema>;
export type Pending = z.infer<typeof pendingSchema>;
export type PendingTicket = Pending['tickets'][number];
export type Approval = z.infer<typeof approvalSchema>;
export type LedgerPage = z.infer<typeof ledgerSchema>;
export type VoiceSuggestion = z.infer<typeof suggestionSchema>;
export type VoiceSource = Wire['TranscriptInput']['source'];
export type DemoRun = z.infer<typeof demoSchema>;
export type Correction = Wire['InvoiceCorrection'];
export type Locale = 'en-IN' | 'hi-IN';
export interface PublicSession {
  operator: z.infer<typeof operatorSchema>;
  expiresAt: string;
}
export interface ApiFailure {
  kind: 'http' | 'schema' | 'network' | 'timeout' | 'aborted' | 'configuration';
  code: string;
  message: string;
  status: number | null;
  retryable: boolean;
  traceId: string | null;
  remainingAttempts: number | null;
}
export type ApiResult<T> =
  | { ok: true; value: T }
  | { ok: false; error: ApiFailure };
export function failure(
  kind: ApiFailure['kind'],
  code: string,
  retryable = false,
): ApiFailure {
  return {
    kind,
    code,
    message: code,
    status: null,
    retryable,
    traceId: null,
    remainingAttempts: null,
  };
}
interface ClientOptions {
  baseUrl: string;
  fetcher?: typeof fetch;
  onUnauthorized: () => void;
  timeoutMs?: number;
}
interface RequestOptions {
  method?: string;
  body?: BodyInit;
  json?: unknown;
  key?: string;
  signal?: AbortSignal;
  anonymous?: boolean;
  token?: string;
  binary?: boolean;
}

export class ApiClient {
  readonly #baseUrl: string | null;
  readonly #fetcher: typeof fetch;
  readonly #unauthorized: () => void;
  readonly #timeout: number;
  readonly #requests = new Set<AbortController>();
  #token: string | null = null;
  #run: string | null = null;
  #generation = 0;
  #expiry: ReturnType<typeof setTimeout> | null = null;

  constructor(options: ClientOptions) {
    this.#fetcher = options.fetcher ?? globalThis.fetch.bind(globalThis);
    this.#unauthorized = options.onUnauthorized;
    this.#timeout = options.timeoutMs ?? 30_000;
    try {
      const url = new URL(options.baseUrl);
      const local = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname);
      this.#baseUrl =
        (url.protocol === 'https:' || (local && url.protocol === 'http:')) &&
        !url.username &&
        !url.password &&
        !url.search &&
        !url.hash &&
        url.pathname === '/'
          ? url.origin
          : null;
    } catch {
      this.#baseUrl = null;
    }
  }
  get configured(): boolean {
    return this.#baseUrl !== null;
  }
  get authenticated(): boolean {
    return this.#token !== null;
  }
  cancelRequests(): void {
    this.#generation += 1;
    for (const controller of this.#requests) controller.abort();
    this.#requests.clear();
  }
  clearSession(): void {
    this.cancelRequests();
    this.#token = null;
    this.#run = null;
    if (this.#expiry !== null) clearTimeout(this.#expiry);
    this.#expiry = null;
  }
  selectRun(runId: string | null): void {
    if (runId !== null && !uuid.safeParse(runId).success)
      throw new Error('Invalid demo run identifier.');
    if (this.#run === runId) return;
    this.cancelRequests();
    this.#run = runId;
  }
  #stale(generation: number, signal: AbortSignal): boolean {
    return generation !== this.#generation || signal.aborted;
  }
  async #request<T>(
    path: string,
    schema: z.ZodType<T>,
    options: RequestOptions = {},
  ): Promise<ApiResult<T>> {
    if (!this.#baseUrl)
      return {
        ok: false,
        error: failure('configuration', 'API_ORIGIN_REQUIRED'),
      };
    const token = options.token ?? this.#token;
    if (!options.anonymous && !token)
      return { ok: false, error: failure('http', 'SESSION_REQUIRED') };
    const generation = this.#generation;
    const controller = new AbortController();
    const timeout = AbortSignal.timeout(this.#timeout);
    const signal = AbortSignal.any([
      controller.signal,
      timeout,
      ...(options.signal ? [options.signal] : []),
    ]);
    this.#requests.add(controller);
    const cancelled = (): ApiResult<never> => ({
      ok: false,
      error: timeout.aborted
        ? failure('timeout', 'REQUEST_TIMEOUT', true)
        : failure('aborted', 'REQUEST_CANCELLED'),
    });
    try {
      const headers = new Headers({
        Accept: options.binary
          ? 'application/octet-stream'
          : 'application/json',
      });
      if (token && (!options.anonymous || options.token))
        headers.set('Authorization', `Bearer ${token}`);
      if (this.#run && !options.anonymous) headers.set('X-Demo-Run', this.#run);
      if (options.key) headers.set('Idempotency-Key', options.key);
      if (options.json !== undefined)
        headers.set('Content-Type', 'application/json');
      const response = await this.#fetcher(`${this.#baseUrl}/api/v1${path}`, {
        method: options.method ?? 'GET',
        headers,
        signal,
        credentials: 'omit',
        mode: 'cors',
        cache: 'no-store',
        redirect: 'error',
        referrerPolicy: 'no-referrer',
        ...(options.json !== undefined
          ? { body: JSON.stringify(options.json) }
          : options.body
            ? { body: options.body }
            : {}),
      });
      if (this.#stale(generation, signal)) return cancelled();
      if (response.status === 401) {
        this.clearSession();
        this.#unauthorized();
      }
      if (!response.ok) {
        const raw: unknown = await response.json().catch((): null => null);
        if (response.status !== 401 && this.#stale(generation, signal))
          return cancelled();
        const parsed = errorSchema.safeParse(raw);
        if (!parsed.success)
          return {
            ok: false,
            error: {
              ...failure('schema', 'INVALID_ERROR_RESPONSE'),
              status: response.status,
            },
          };
        const error = parsed.data.error;
        return {
          ok: false,
          error: {
            kind: 'http',
            code: error.code,
            message: error.message,
            status: response.status,
            retryable: error.retryable,
            traceId: error.trace_id,
            remainingAttempts: error.remaining_attempts ?? null,
          },
        };
      }
      const raw: unknown = options.binary
        ? await response.blob()
        : await response.json().catch((): null => null);
      if (this.#stale(generation, signal)) return cancelled();
      const parsed = schema.safeParse(raw);
      return parsed.success
        ? { ok: true, value: parsed.data }
        : { ok: false, error: failure('schema', 'INVALID_RESPONSE') };
    } catch {
      return {
        ok: false,
        error: timeout.aborted
          ? failure('timeout', 'REQUEST_TIMEOUT', true)
          : signal.aborted
            ? failure('aborted', 'REQUEST_CANCELLED')
            : failure('network', 'NETWORK_UNAVAILABLE', true),
      };
    } finally {
      this.#requests.delete(controller);
    }
  }
  async login(
    username: string,
    password: string,
    signal?: AbortSignal,
  ): Promise<ApiResult<PublicSession>> {
    this.clearSession();
    const result = await this.#request('/operator/login', loginSchema, {
      method: 'POST',
      json: { username, password },
      anonymous: true,
      ...(signal ? { signal } : {}),
    });
    if (!result.ok) return result;
    const duration = Date.parse(result.value.expires_at) - Date.now();
    if (duration <= 0 || duration > 1_830_000)
      return { ok: false, error: failure('schema', 'INVALID_SESSION_EXPIRY') };
    this.#token = result.value.token;
    this.#expiry = setTimeout((): void => {
      this.clearSession();
      this.#unauthorized();
    }, duration);
    return {
      ok: true,
      value: {
        operator: result.value.operator,
        expiresAt: result.value.expires_at,
      },
    };
  }
  async logout(): Promise<ApiResult<Wire['OperationResponse']>> {
    const token = this.#token;
    this.clearSession();
    return this.#request(
      '/operator/logout',
      z.strictObject({ status: z.literal('ok') }),
      { method: 'POST', anonymous: true, ...(token ? { token } : {}) },
    );
  }
  me(signal?: AbortSignal): Promise<ApiResult<z.infer<typeof operatorSchema>>> {
    return this.#request(
      '/operator/me',
      operatorSchema,
      signal ? { signal } : {},
    );
  }
  upload(file: File, signal?: AbortSignal): Promise<ApiResult<DocumentInfo>> {
    const body = new FormData();
    body.set('file', file);
    return this.#request('/documents', documentSchema, {
      method: 'POST',
      body,
      ...(signal ? { signal } : {}),
    });
  }
  getDocument(
    id: string,
    signal?: AbortSignal,
  ): Promise<ApiResult<DocumentInfo>> {
    return this.#request(
      `/documents/${encodeURIComponent(id)}`,
      documentSchema,
      signal ? { signal } : {},
    );
  }
  async content(id: string, signal?: AbortSignal): Promise<ApiResult<Blob>> {
    return this.#request(
      `/documents/${encodeURIComponent(id)}/content`,
      z
        .instanceof(Blob)
        .refine(
          (blob) =>
            blob.size <= 10_000_000 &&
            [
              'application/pdf',
              'image/png',
              'image/jpeg',
              'image/webp',
            ].includes(blob.type),
        ),
      { binary: true, ...(signal ? { signal } : {}) },
    );
  }
  async audit(id: string, signal?: AbortSignal): Promise<ApiResult<Audit>> {
    const result = await this.#request(
      `/documents/${encodeURIComponent(id)}/audit`,
      auditSchema,
      { method: 'POST', ...(signal ? { signal } : {}) },
    );
    return result.ok && result.value.document_id !== id
      ? { ok: false, error: failure('schema', 'DOCUMENT_MISMATCH') }
      : result;
  }
  async correct(
    id: string,
    revision: number,
    fields: Correction,
    signal?: AbortSignal,
  ): Promise<ApiResult<Audit>> {
    const parsed = correctionSchema.safeParse(fields);
    if (!parsed.success)
      return { ok: false, error: failure('schema', 'INVALID_CORRECTION') };
    const result = await this.#request(
      `/documents/${encodeURIComponent(id)}/fields`,
      auditSchema,
      {
        method: 'PATCH',
        json: { expected_revision: revision, fields: parsed.data },
        ...(signal ? { signal } : {}),
      },
    );
    return result.ok &&
      (result.value.document_id !== id || result.value.revision <= revision)
      ? { ok: false, error: failure('schema', 'REVISION_MISMATCH') }
      : result;
  }
  submit(
    id: string,
    key: string,
    signal?: AbortSignal,
  ): Promise<ApiResult<Ticket>> {
    return this.#request(
      `/documents/${encodeURIComponent(id)}/submit`,
      ticketSchema,
      { method: 'POST', key, ...(signal ? { signal } : {}) },
    );
  }
  pending(signal?: AbortSignal): Promise<ApiResult<Pending>> {
    return this.#request(
      '/elicitations/pending',
      pendingSchema,
      signal ? { signal } : {},
    );
  }
  approve(
    id: string,
    code: string,
    confirmed: true,
    key: string,
    signal?: AbortSignal,
  ): Promise<ApiResult<z.infer<typeof approvalSchema>>> {
    return this.#request(
      `/elicitations/${encodeURIComponent(id)}/approve`,
      approvalSchema,
      {
        method: 'POST',
        json: { code, confirmed },
        key,
        ...(signal ? { signal } : {}),
      },
    );
  }
  reject(
    id: string,
    signal?: AbortSignal,
    key?: string,
  ): Promise<ApiResult<Ticket>> {
    return this.#request(
      `/elicitations/${encodeURIComponent(id)}/reject`,
      ticketSchema,
      {
        method: 'POST',
        ...(signal ? { signal } : {}),
        ...(key ? { key } : {}),
      },
    );
  }
  ledger(
    cursor: string | null = null,
    signal?: AbortSignal,
  ): Promise<ApiResult<z.infer<typeof ledgerSchema>>> {
    return this.#request(
      `/ledger${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ''}`,
      ledgerSchema,
      signal ? { signal } : {},
    );
  }
  demo(
    runId: string | null = null,
    signal?: AbortSignal,
  ): Promise<ApiResult<DemoRun>> {
    return this.#request(
      runId ? `/demo/runs/${encodeURIComponent(runId)}` : '/demo/runs',
      demoSchema,
      { method: runId ? 'GET' : 'POST', ...(signal ? { signal } : {}) },
    );
  }
  transcript(
    input: Wire['TranscriptInput'],
    signal?: AbortSignal,
  ): Promise<ApiResult<z.infer<typeof suggestionSchema>>> {
    return this.#request('/voice/transcripts', suggestionSchema, {
      method: 'POST',
      json: input,
      ...(signal ? { signal } : {}),
    });
  }
  audio(
    file: File,
    locale: Locale,
    consent: boolean,
    signal?: AbortSignal,
  ): Promise<ApiResult<z.infer<typeof audioSchema>>> {
    const body = new FormData();
    body.set('file', file);
    body.set('locale', locale);
    body.set('consent', String(consent));
    return this.#request('/voice/audio', audioSchema, {
      method: 'POST',
      body,
      ...(signal ? { signal } : {}),
    });
  }
}

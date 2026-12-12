import { useEffect, useEffectEvent, useRef, useState } from 'react';
import type { ReactElement, SyntheticEvent } from 'react';
import type {
  ApiClient,
  ApiFailure,
  Approval,
  Locale,
  PendingTicket,
  Ticket,
} from '../api/client';
import { failure } from '../api/client';
import { formatMoney, translations } from '../i18n';

export interface InvoiceSummary {
  auditId: string;
  invoiceNumber: string;
  vendor: string;
  total: string;
}
export interface ApprovalQueueProps {
  api: ApiClient;
  tickets: readonly Ticket[];
  invoices: readonly InvoiceSummary[];
  selectedRunId: string | null;
  workspaceId: string;
  sessionId: string;
  locale: Locale;
  clockEstimate: { offsetMs: number };
  disabled: boolean;
  onBusyChange: (busy: boolean) => void;
  onApproved: (result: Approval, signal: AbortSignal) => Promise<void>;
  onRejected: (ticket: Ticket, signal: AbortSignal) => Promise<void>;
  onTerminal: (ticket: Ticket, signal: AbortSignal) => Promise<void>;
}
type QueueState =
  | { kind: 'loading' }
  | { kind: 'hidden' }
  | { kind: 'ready'; tickets: PendingTicket[] }
  | { kind: 'error'; error: ApiFailure };
type Action = 'approve' | 'reject';
function publicTicket(ticket: PendingTicket): Ticket {
  return {
    ticket_id: ticket.ticket_id,
    audit_id: ticket.audit_id,
    document_id: ticket.document_id,
    status: ticket.status,
    created_at: ticket.created_at,
    expires_at: ticket.expires_at,
    attempts: ticket.attempts,
    max_attempts: ticket.max_attempts,
  };
}
interface TicketCardProps {
  ticket: PendingTicket;
  invoice: InvoiceSummary | undefined;
  now: number;
  locale: Locale;
  disabled: boolean;
  onAction: (
    ticket: PendingTicket,
    action: Action,
    code: string,
    actionId: string,
  ) => Promise<ApiFailure | null>;
}
function TicketCard({
  ticket,
  invoice,
  now,
  locale,
  disabled,
  onAction,
}: TicketCardProps): ReactElement {
  const copy = translations[locale];
  const [code, setCode] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  const [error, setError] = useState<ApiFailure | null>(null);
  const keys = useRef<{ approve: string | null; reject: string | null }>({
    approve: null,
    reject: null,
  });
  const lock = useRef(false);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return (): void => {
      alive.current = false;
    };
  }, []);
  async function action(kind: Action): Promise<void> {
    if (
      disabled ||
      lock.current ||
      (kind === 'approve' && (!confirmed || !/^\d{4}$/.test(code)))
    )
      return;
    lock.current = true;
    keys.current[kind] ??= crypto.randomUUID();
    const submitted = code;
    setCode('');
    setConfirmed(false);
    setError(null);
    try {
      const result = await onAction(
        ticket,
        kind,
        submitted,
        keys.current[kind],
      );
      if (alive.current) setError(result);
    } finally {
      lock.current = false;
    }
  }
  function submit(event: SyntheticEvent<HTMLFormElement>): void {
    event.preventDefault();
    void action('approve');
  }
  return (
    <article
      className="mt-4 border-t border-[#d1d9d0] pt-4"
      aria-label={`${copy.pending} ${ticket.ticket_id}`}
    >
      <h3>{invoice?.invoiceNumber ?? ticket.document_id}</h3>
      {invoice ? (
        <p>
          {invoice.vendor} · {formatMoney(invoice.total)}
        </p>
      ) : (
        <p>{copy.invoiceUnavailable}</p>
      )}
      <p>{ticket.ticket_id}</p>
      <p>
        {copy.attempts}: {ticket.attempts} / {ticket.max_attempts}
      </p>
      <p>
        {copy.expiresAt}:{' '}
        <time dateTime={ticket.expires_at}>{ticket.expires_at}</time> ·{' '}
        {Math.max(0, Math.ceil((Date.parse(ticket.expires_at) - now) / 1000))}s
      </p>
      <p>
        {copy.displayedCode}:{' '}
        <output
          className="font-mono font-bold tracking-widest"
          aria-label={copy.displayedCode}
        >
          {ticket.code}
        </output>
      </p>
      <form onSubmit={submit} autoComplete="off">
        <label htmlFor={`approval-code-${ticket.ticket_id}`}>
          {copy.manualCode}
        </label>
        <input
          id={`approval-code-${ticket.ticket_id}`}
          type="text"
          inputMode="numeric"
          autoComplete="off"
          maxLength={4}
          pattern="[0-9]{4}"
          value={code}
          disabled={disabled}
          onChange={(event): void => {
            setCode(event.target.value.replace(/[^0-9]/g, ''));
          }}
        />
        <label>
          <input
            className="mr-2 h-4 w-4 p-0"
            type="checkbox"
            checked={confirmed}
            disabled={disabled}
            onChange={(event): void => {
              setConfirmed(event.target.checked);
            }}
          />
          {copy.confirmApproval}
        </label>
        <button
          type="submit"
          disabled={disabled || !confirmed || !/^\d{4}$/.test(code)}
        >
          {copy.approve}
        </button>
        <button
          type="button"
          disabled={disabled}
          onClick={(): void => {
            void action('reject');
          }}
        >
          {copy.reject}
        </button>
        {error && (
          <div role="alert">
            <p>
              {error.code === 'WRONG_CODE' ? copy.wrongCode : copy.error} ·{' '}
              {error.code}
            </p>
            {error.remainingAttempts !== null && (
              <p>
                {copy.remainingAttempts}: {error.remainingAttempts}
              </p>
            )}
            {error.retryable && <p>{copy.retryable}</p>}
          </div>
        )}
      </form>
    </article>
  );
}
export default function ApprovalQueue({
  api,
  tickets,
  invoices,
  selectedRunId,
  workspaceId,
  sessionId,
  locale,
  clockEstimate,
  disabled,
  onBusyChange,
  onApproved,
  onRejected,
  onTerminal,
}: ApprovalQueueProps): ReactElement {
  const copy = translations[locale];
  const [state, setState] = useState<QueueState>({ kind: 'loading' });
  const [now, setNow] = useState(() => Date.now());
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const scopeKey = `${workspaceId}:${sessionId}:${selectedRunId ?? 'live'}`;
  const [scope, setScope] = useState(scopeKey);
  if (scope !== scopeKey) {
    setScope(scopeKey);
    setState({ kind: 'loading' });
    setBusy(false);
    setNotice(null);
  }
  const [refreshVersion, setRefreshVersion] = useState(0);
  const active = useRef(true);
  const locked = useRef(false);
  const poll = useRef<AbortController | null>(null);
  const actionRequest = useRef<AbortController | null>(null);
  const refreshRequests = useRef(new Set<AbortController>());
  const lastPoll = useRef(-Infinity);
  const knownTickets = useRef(new Map<string, Ticket>());
  const knownScope = useRef(scopeKey);
  const observedTerminal = useEffectEvent((ticket: Ticket): void => {
    const controller = new AbortController();
    refreshRequests.current.add(controller);
    void onTerminal(ticket, controller.signal)
      .catch((): void => {
        if (active.current) setNotice('REFRESH_FAILED');
      })
      .finally((): void => {
        refreshRequests.current.delete(controller);
      });
  });
  const announced = tickets.map((ticket) => ticket.ticket_id).join(',');
  useEffect(() => {
    if (knownScope.current !== scopeKey) {
      knownTickets.current.clear();
      knownScope.current = scopeKey;
    }
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const schedule = (): void => {
      if (!alive || document.visibilityState === 'hidden' || !api.authenticated)
        return;
      timer = setTimeout(
        (): void => {
          void load();
        },
        Math.max(5_000 - (Date.now() - lastPoll.current), 0),
      );
    };
    const load = async (): Promise<void> => {
      if (!alive || document.visibilityState === 'hidden' || !api.authenticated)
        return;
      if (locked.current) {
        timer = setTimeout((): void => {
          void load();
        }, 5_000);
        return;
      }
      lastPoll.current = Date.now();
      const controller = new AbortController();
      poll.current = controller;
      const result = await api.pending(controller.signal);
      if (controller.signal.aborted) return;
      if (result.ok) {
        const next = new Map(
          result.value.tickets.map((ticket) => [
            ticket.ticket_id,
            publicTicket(ticket),
          ]),
        );
        for (const previous of knownTickets.current.values())
          if (!next.has(previous.ticket_id)) observedTerminal(previous);
        knownTickets.current = next;
        setState({
          kind: 'ready',
          tickets: result.value.tickets.filter(
            (ticket) =>
              ticket.status === 'PENDING' &&
              ticket.attempts < ticket.max_attempts &&
              Date.parse(ticket.expires_at) >
                Date.now() + clockEstimate.offsetMs,
          ),
        });
      } else if (result.error.kind !== 'aborted')
        setState({ kind: 'error', error: result.error });
      schedule();
    };
    const visibility = (): void => {
      if (timer !== null) clearTimeout(timer);
      timer = null;
      if (document.visibilityState === 'hidden') {
        poll.current?.abort();
        actionRequest.current?.abort();
        for (const controller of refreshRequests.current) controller.abort();
        setState({ kind: 'hidden' });
      } else schedule();
    };
    schedule();
    const clock = setInterval((): void => {
      if (document.visibilityState !== 'hidden') {
        setNow(Date.now());
        setState((previous) =>
          previous.kind === 'ready'
            ? {
                kind: 'ready',
                tickets: previous.tickets.filter(
                  (ticket) =>
                    Date.parse(ticket.expires_at) >
                    Date.now() + clockEstimate.offsetMs,
                ),
              }
            : previous,
        );
      }
    }, 1000);
    document.addEventListener('visibilitychange', visibility);
    return (): void => {
      alive = false;
      poll.current?.abort();
      if (timer !== null) clearTimeout(timer);
      clearInterval(clock);
      document.removeEventListener('visibilitychange', visibility);
    };
  }, [api, scopeKey, announced, clockEstimate.offsetMs, refreshVersion]);
  useEffect(() => {
    active.current = true;
    const refreshControllers = refreshRequests.current;
    return (): void => {
      active.current = false;
      actionRequest.current?.abort();
      for (const controller of refreshControllers) controller.abort();
      refreshControllers.clear();
      onBusyChange(false);
    };
  }, [api, scopeKey, onBusyChange]);
  async function refresh(
    ticket: Ticket,
    result: Approval | null,
    signal: AbortSignal,
  ): Promise<void> {
    try {
      if (result) await onApproved(result, signal);
      else if (ticket.status === 'REJECTED') await onRejected(ticket, signal);
      else await onTerminal(ticket, signal);
    } catch {
      if (active.current) setNotice('REFRESH_FAILED');
    }
  }
  async function onAction(
    ticket: PendingTicket,
    kind: Action,
    code: string,
    actionId: string,
  ): Promise<ApiFailure | null> {
    if (
      locked.current ||
      disabled ||
      !api.authenticated ||
      document.visibilityState === 'hidden'
    )
      return null;
    locked.current = true;
    poll.current?.abort();
    setBusy(true);
    onBusyChange(true);
    const controller = new AbortController();
    actionRequest.current = controller;
    try {
      // Approval keys are bound by the server; a fresh UUID cannot replace that binding.
      const result =
        kind === 'approve'
          ? await api.approve(
              ticket.ticket_id,
              code,
              true,
              ticket.idempotency_key,
              controller.signal,
            )
          : await api.reject(ticket.ticket_id, controller.signal, actionId);
      if (!active.current || controller.signal.aborted) return null;
      if (result.ok) {
        if (
          result.value.ticket_id !== ticket.ticket_id ||
          ('ledger_entry' in result.value &&
            result.value.ledger_entry &&
            (result.value.ledger_entry.workspace_id !== workspaceId ||
              result.value.ledger_entry.audit_id !== ticket.audit_id ||
              result.value.ledger_entry.invoice.document_id !==
                ticket.document_id))
        )
          return failure('schema', 'APPROVAL_BINDING_MISMATCH');
        const terminal = {
          ...publicTicket(ticket),
          status: result.value.status,
        };
        if (terminal.status === 'PENDING')
          return failure('schema', 'UNEXPECTED_TICKET_STATE');
        knownTickets.current.delete(ticket.ticket_id);
        setState((previous) =>
          previous.kind === 'ready'
            ? {
                kind: 'ready',
                tickets: previous.tickets.filter(
                  (value) => value.ticket_id !== ticket.ticket_id,
                ),
              }
            : previous,
        );
        setNotice(terminal.status);
        await refresh(
          terminal,
          result.value.status === 'APPROVED' && 'ledger_entry' in result.value
            ? result.value
            : null,
          controller.signal,
        );
        return null;
      }
      const error = result.error;
      if (
        [404, 409, 410, 423].includes(error.status ?? 0) ||
        error.remainingAttempts === 0
      ) {
        knownTickets.current.delete(ticket.ticket_id);
        const status =
          error.status === 410
            ? 'EXPIRED'
            : error.status === 423 || error.remainingAttempts === 0
              ? 'LOCKED'
              : 'INVALIDATED';
        setState((previous) =>
          previous.kind === 'ready'
            ? {
                kind: 'ready',
                tickets: previous.tickets.filter(
                  (value) => value.ticket_id !== ticket.ticket_id,
                ),
              }
            : previous,
        );
        setNotice(status);
        await refresh(
          { ...publicTicket(ticket), status },
          null,
          controller.signal,
        );
      } else if (
        error.code === 'WRONG_CODE' &&
        error.remainingAttempts !== null
      ) {
        const attempts = ticket.max_attempts - error.remainingAttempts;
        setState((previous) =>
          previous.kind === 'ready'
            ? {
                kind: 'ready',
                tickets: previous.tickets.map((value) =>
                  value.ticket_id === ticket.ticket_id
                    ? { ...value, attempts }
                    : value,
                ),
              }
            : previous,
        );
      }
      return error;
    } finally {
      locked.current = false;
      if (active.current) {
        setBusy(false);
        onBusyChange(false);
        setRefreshVersion((value) => value + 1);
      }
    }
  }
  const visible =
    state.kind === 'ready'
      ? state.tickets.filter(
          (ticket) =>
            Date.parse(ticket.expires_at) > now + clockEstimate.offsetMs,
        )
      : [];
  return (
    <div aria-busy={busy || state.kind === 'loading'}>
      <p>{copy.clockAdvisory}</p>
      {notice && (
        <p role="status">
          {copy.queueOutcome}: {notice}
        </p>
      )}
      {state.kind === 'loading' && <p role="status">{copy.busy}</p>}
      {state.kind === 'hidden' || document.visibilityState === 'hidden' ? (
        <p>{copy.queuePaused}</p>
      ) : (
        <>
          {state.kind === 'error' && (
            <p role="alert">
              {copy.error} · {state.error.code}
            </p>
          )}
          {state.kind === 'ready' && visible.length === 0 && (
            <p>{copy.queueEmpty}</p>
          )}
          {visible.map((ticket) => (
            <TicketCard
              key={ticket.ticket_id}
              ticket={ticket}
              invoice={invoices.find(
                (invoice) => invoice.auditId === ticket.audit_id,
              )}
              now={now + clockEstimate.offsetMs}
              locale={locale}
              disabled={disabled || busy}
              onAction={onAction}
            />
          ))}
        </>
      )}
    </div>
  );
}

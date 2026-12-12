import { useCallback, useEffect, useMemo, useReducer, useRef } from 'react';
import type { ReactElement } from 'react';
import { Languages, ShieldCheck } from 'lucide-react';
import { ApiClient, failure } from './api/client';
import type {
  ApiFailure,
  ApiResult,
  Correction,
  Ticket,
  Approval,
  DemoRun,
  Audit,
} from './api/client';
import ApprovalQueue from './components/ApprovalQueue';
import DemoButton from './components/DemoButton';
import VoiceControls from './components/VoiceControls';
import OperatorLogin from './components/OperatorLogin';
import UploadPane from './components/UploadPane';
import AuditCard from './components/AuditCard';
import { translations, formatMoney, issueLabels } from './i18n';
import { consoleReducer, initialState } from './state';

interface AppProps {
  apiBaseUrl?: string;
  fetcher?: typeof fetch;
}
export default function App({
  apiBaseUrl = import.meta.env.VITE_API_BASE_URL ?? '',
  fetcher,
}: AppProps): ReactElement {
  const [state, dispatch] = useReducer(consoleReducer, initialState);
  const lock = useRef(false);
  const submitKey = useRef<{ auditId: string; key: string } | null>(null);
  const unauthorized = useCallback((): void => {
    dispatch({ type: 'signed-out', error: failure('http', 'SESSION_ENDED') });
  }, []);
  const api = useMemo(
    () =>
      new ApiClient({
        baseUrl: apiBaseUrl,
        onUnauthorized: unauthorized,
        ...(fetcher ? { fetcher } : {}),
      }),
    [apiBaseUrl, fetcher, unauthorized],
  );
  const copy = translations[state.language];
  useEffect((): void => {
    document.documentElement.lang = state.language;
    document.title = `BhashaDesk · ${copy.console}`;
  }, [state.language, copy.console]);
  useEffect(
    () => (): void => {
      api.clearSession();
    },
    [api],
  );
  const runId =
    state.status === 'signedIn' && state.context.kind === 'demo'
      ? state.context.runId
      : null;
  useEffect((): void => {
    api.selectRun(runId);
  }, [api, runId]);
  const selection =
    state.status === 'signedIn'
      ? state.selection
      : ({ kind: 'empty' } as const);
  const documentInfo =
    selection.kind === 'document' ? selection.document : null;
  const review =
    selection.kind === 'document' && selection.review.kind === 'audited'
      ? selection.review
      : null;
  const busy = state.status === 'signedIn' && state.operation !== 'idle';
  const demo = state.status === 'signedIn' ? state.demo : null;
  const demoBusy = useCallback((value: boolean): void => { lock.current = value; dispatch({ type: 'demo-busy', busy: value }); }, []);
  function startDemo(run: DemoRun): void { api.selectRun(run.run_id); submitKey.current = null; dispatch({ type: 'demo', run }); }
  function exitDemo(): void { api.selectRun(null); submitKey.current = null; lock.current = false; dispatch({ type: 'context', context: { kind: 'live' } }); }
  async function selectDemoAudit(card: Audit): Promise<void> {
    if (!demo || busy) return;
    await guarded(async (): Promise<void> => {
      api.cancelRequests(); dispatch({ type: 'begin', operation: 'audit' });
      const document = await api.getDocument(card.document_id);
      if (document.ok) dispatch({ type: 'demo-selected', document: document.value, audit: card }); else report(document.error);
    });
  }
  function report(error: ApiFailure): void {
    if (error.kind !== 'aborted' && error.status !== 401)
      dispatch({ type: 'failure', error });
  }
  async function guarded(action: () => Promise<void>): Promise<void> {
    if (lock.current) return;
    lock.current = true;
    try {
      await action();
    } catch {
      dispatch({
        type: 'failure',
        error: failure('network', 'UNEXPECTED_CLIENT_FAILURE', true),
      });
    } finally {
      lock.current = false;
    }
  }
  async function login(username: string, password: string): Promise<void> {
    await guarded(async (): Promise<void> => {
      submitKey.current = null;
      dispatch({ type: 'login-start' });
      const result = await api.login(username, password);
      if (result.ok) dispatch({ type: 'login', session: result.value });
      else if (result.error.status === 401)
        dispatch({ type: 'signed-out', error: result.error });
      else report(result.error);
    });
  }
  async function logout(): Promise<void> {
    submitKey.current = null;
    const request = api.logout();
    dispatch({ type: 'signed-out', error: null });
    const result = await request;
    if (!result.ok && result.error.kind !== 'aborted')
      dispatch({
        type: 'signed-out',
        error: failure('network', 'LOGOUT_UNCONFIRMED'),
      });
  }
  async function upload(file: File): Promise<void> {
    if (state.status !== 'signedIn') return;
    await guarded(async (): Promise<void> => {
      api.cancelRequests();
      submitKey.current = null;
      dispatch({ type: 'begin', operation: 'upload' });
      const result = await api.upload(file);
      if (result.ok) dispatch({ type: 'uploaded', document: result.value });
      else report(result.error);
    });
  }
  async function audit(): Promise<void> {
    if (!documentInfo || state.status !== 'signedIn') return;
    await guarded(async (): Promise<void> => {
      api.cancelRequests();
      submitKey.current = null;
      dispatch({ type: 'begin', operation: 'audit' });
      const result = await api.audit(documentInfo.document_id);
      if (result.ok) dispatch({ type: 'audited', audit: result.value });
      else report(result.error);
    });
  }
  async function correct(fields: Correction): Promise<void> {
    if (
      !review ||
      !documentInfo ||
      review.freshness !== 'current' ||
      state.status !== 'signedIn'
    )
      return;
    await guarded(async (): Promise<void> => {
      api.cancelRequests();
      submitKey.current = null;
      dispatch({ type: 'begin', operation: 'correct' });
      const result = await api.correct(
        documentInfo.document_id,
        review.audit.revision,
        fields,
      );
      if (result.ok) dispatch({ type: 'audited', audit: result.value });
      else report(result.error);
    });
  }
  async function submit(): Promise<void> {
    if (
      !review ||
      !documentInfo ||
      review.audit.status !== 'PASS' ||
      review.freshness !== 'current' ||
      review.ticket ||
      state.status !== 'signedIn'
    )
      return;
    await guarded(async (): Promise<void> => {
      dispatch({ type: 'begin', operation: 'submit' });
      if (submitKey.current?.auditId !== review.audit.audit_id)
        submitKey.current = {
          auditId: review.audit.audit_id,
          key: crypto.randomUUID(),
        };
      const result = await api.submit(
        documentInfo.document_id,
        submitKey.current.key,
      );
      if (result.ok) {
        if (
          result.value.audit_id !== review.audit.audit_id ||
          result.value.document_id !== documentInfo.document_id
        ) {
          report(failure('schema', 'INVALID_RESPONSE'));
          return;
        }
        dispatch({ type: 'submitted', ticket: result.value });
      } else report(result.error);
    });
  }
  async function download(id: string): Promise<ApiResult<Blob>> {
    const result = await api.content(id);
    if (!result.ok) report(result.error);
    return result;
  }
  const queueBusy = useCallback((value: boolean): void => {
    lock.current = value;
    dispatch({ type: 'queue-busy', busy: value });
  }, []);
  async function refreshAfterTicket(
    ticket: Pick<Ticket, 'document_id'> & { ticket_id?: string; status?: Ticket['status']; audit_id?: string },
    signal: AbortSignal,
  ): Promise<void> {
    const current = (): boolean => !signal.aborted;
    if (!current()) return;
    if (ticket.ticket_id)
      dispatch({ type: 'ticket-finished', ticketId: ticket.ticket_id });
    if (ticket.ticket_id && ticket.status && ticket.status !== 'PENDING') dispatch({ type: 'demo-ticket', ticketId: ticket.ticket_id, status: ticket.status });
    const ledger = await api.ledger(null, signal);
    if (!current()) return;
    if (ledger.ok) dispatch({ type: 'ledger', ledger: ledger.value });
    else report(ledger.error);
    if (documentInfo?.document_id === ticket.document_id && (!ticket.audit_id || review?.audit.audit_id === ticket.audit_id)) {
      const result = await api.audit(ticket.document_id, signal);
      if (result.ok) dispatch({ type: 'audited', audit: result.value });
      else report(result.error);
    }
  }
  async function approved(
    result: Approval,
    signal: AbortSignal,
  ): Promise<void> {
    if (result.ledger_entry)
      await refreshAfterTicket(
        {
          document_id: result.ledger_entry.invoice.document_id,
          ticket_id: result.ticket_id,
          status: result.status,
          audit_id: result.ledger_entry.audit_id,
        },
        signal,
      );
  }
  function errorText(error: ApiFailure): string {
    if (error.status === 409) return copy.conflict;
    if (error.code === 'SESSION_ENDED') return copy.expired;
    if (error.code === 'LOGOUT_UNCONFIRMED') return copy.logoutFailed;
    if (error.kind === 'configuration') return copy.configuration;
    if (error.kind === 'schema') return copy.invalidResponse;
    if (error.kind === 'timeout') return copy.timeout;
    if (error.kind === 'network') return copy.network;
    return error.message;
  }
  return (
    <>
      <a className="skip-link" href="#workspace">
        {copy.skip}
      </a>
      <header className="site-header">
        <div className="brand">
          <ShieldCheck aria-hidden="true" size={30} />
          <div>
            <span className="brand-name">BhashaDesk</span>
            <span className="brand-caption">{copy.console}</span>
          </div>
        </div>
        <fieldset className="language-control">
          <legend>
            <Languages aria-hidden="true" size={16} />
            {copy.language}
          </legend>
          <button
            type="button"
            lang="en-IN"
            aria-pressed={state.language === 'en-IN'}
            onClick={(): void => {
              dispatch({ type: 'language', language: 'en-IN' });
            }}
          >
            English
          </button>
          <button
            type="button"
            lang="hi-IN"
            aria-pressed={state.language === 'hi-IN'}
            onClick={(): void => {
              dispatch({ type: 'language', language: 'hi-IN' });
            }}
          >
            हिन्दी
          </button>
        </fieldset>
      </header>
      <main id="workspace" tabIndex={-1} data-demo={runId !== null}>
        {demo && <div className="session-notice"><p role="status">{copy.syntheticDemo}</p><p data-testid="demo-run">{demo.run_id}</p><button type="button" onClick={exitDemo}>{copy.exitDemo}</button></div>}
        <div className="workspace-heading">
          <h1>{copy.title}</h1>
          <p className="intro">{copy.intro}</p>
        </div>
        <p className="session-status" role="status">
          {state.status === 'signedIn'
            ? `${copy.signedIn}: ${state.session.operator.subject}`
            : copy.signedOut}
        </p>
        {state.error && (
          <div className="error-notice" role="alert">
            <p>{errorText(state.error)}</p>
            <p>{state.error.code}</p>
            {state.error.retryable && <p>{copy.retryable}</p>}
            {state.error.traceId && <p>Trace: {state.error.traceId}</p>}
          </div>
        )}
        {state.status === 'signedOut' ? (
          <OperatorLogin
            copy={copy}
            configured={api.configured}
            busy={state.login === 'pending'}
            onLogin={login}
          />
        ) : (
          <div className="session-actions">
            <p>{state.session.operator.workspace_id}</p>
            <button
              type="button"
              onClick={(): void => {
                void logout();
              }}
            >
              {copy.logout}
            </button>
            {!demo && <DemoButton api={api} onDemoStarted={startDemo} locale={state.language} disabled={busy} onBusyChange={demoBusy} />}
          </div>
        )}
        {demo && <section aria-label={copy.demoResults} className="my-5 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          {demo.cards.map(card => <article key={card.audit_id} data-testid="demo-card" data-status={card.status} className="pane">
            <h2>{card.invoice?.invoice_number ?? card.candidate?.invoice_number ?? card.document_id}</h2>
            <p>{card.invoice?.vendor_name ?? card.candidate?.vendor_name}</p>
            <p>{card.invoice?.total ? formatMoney(card.invoice.total) : '—'}</p><p>{card.status} · {copy[card.status]}</p>
            <ul>{card.issues.map(issue => <li key={issue.code}>{issue.code} · {issueLabels[state.language][issue.code]}</li>)}</ul>
            <button type="button" disabled={busy} onClick={(): void => { void selectDemoAudit(card); }}>{copy.reviewInvoice} {card.invoice?.invoice_number ?? card.document_id}</button>
          </article>)}
        </section>}
        <div className="panes">
          <UploadPane
            key={`${state.status}-${documentInfo?.document_id ?? 'empty'}`}
            copy={copy}
            authenticated={state.status === 'signedIn'}
            busy={busy}
            document={documentInfo}
            onUpload={upload}
            onDownload={download}
          />
          <AuditCard
            language={state.language}
            audit={review?.audit ?? null}
            hasDocument={documentInfo !== null}
            conflict={review?.freshness === 'conflict'}
            needsRefresh={review !== null && review.freshness !== 'current'}
            busy={busy}
            onAudit={audit}
            onCorrect={correct}
          />
          <section
            className="pane"
            aria-labelledby="approval-heading"
            aria-busy={
              state.status === 'signedIn' && state.operation === 'submit'
            }
          >
            <h2 id="approval-heading">{copy.approval}</h2>
            <p>{copy.approvalHelp}</p>
            {review && (
              <button
                type="button"
                disabled={
                  busy ||
                  review.audit.status !== 'PASS' ||
                  review.freshness !== 'current' ||
                  review.ticket !== null
                }
                onClick={(): void => {
                  void submit();
                }}
              >
                {copy.submit}
              </button>
            )}
            {review?.ticket && (
              <p role="status">
                {copy.submitted} · {review.ticket.status} ·{' '}
                {review.ticket.ticket_id}
              </p>
            )}
            {state.status === 'signedIn' && (
              <ApprovalQueue
                key={`${state.session.operator.session_id}-${runId ?? 'live'}`}
                api={api}
                tickets={demo ? [demo.ticket] : review?.ticket ? [review.ticket] : []}
                invoices={
                  demo ? demo.cards.flatMap(card => card.invoice ? [{ auditId: card.audit_id, invoiceNumber: card.invoice.invoice_number, vendor: card.invoice.vendor_name, total: card.invoice.total }] : []) : review?.audit.invoice
                    ? [
                        {
                          auditId: review.audit.audit_id,
                          invoiceNumber: review.audit.invoice.invoice_number,
                          vendor: review.audit.invoice.vendor_name,
                          total: review.audit.invoice.total,
                        },
                      ]
                    : []
                }
                selectedRunId={runId}
                workspaceId={state.session.operator.workspace_id}
                sessionId={state.session.operator.session_id}
                locale={state.language}
                clockEstimate={{ offsetMs: 0 }}
                disabled={busy && state.operation !== 'approval'}
                onBusyChange={queueBusy}
                onApproved={approved}
                onRejected={refreshAfterTicket}
                onTerminal={refreshAfterTicket}
              />
            )}
            {state.status === 'signedIn' && state.ledger && (
              <p role="status">
                {copy.ledgerEntries}: {state.ledger.entries.length}
              </p>
            )}
          </section>
        </div>
        {state.status === 'signedIn' && (
          <VoiceControls
            key={`${state.session.operator.session_id}-${runId ?? 'live'}-${state.language}`}
            api={api}
            locale={state.language}
          />
        )}
      </main>
    </>
  );
}

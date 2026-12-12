import type {
  ApiFailure,
  Audit,
  DocumentInfo,
  Locale,
  PublicSession,
  Ticket,
  LedgerPage,
  DemoRun,
} from './api/client';

export type Selection =
  | { kind: 'empty' }
  | {
      kind: 'document';
      document: DocumentInfo;
      review:
        | { kind: 'unaudited' }
        | {
            kind: 'audited';
            audit: Audit;
            ticket: Ticket | null;
            freshness: 'current' | 'conflict' | 'unknown';
          };
    };
export type RunContext = { kind: 'live' } | { kind: 'demo'; runId: string };
export type Operation =
  | 'idle'
  | 'upload'
  | 'audit'
  | 'correct'
  | 'submit'
  | 'approval'
  | 'demo';
export type ConsoleState =
  | {
      status: 'signedOut';
      language: Locale;
      login: 'idle' | 'pending';
      error: ApiFailure | null;
    }
  | {
      status: 'signedIn';
      language: Locale;
      session: PublicSession;
      context: RunContext;
      selection: Selection;
      operation: Operation;
      error: ApiFailure | null;
      ledger: LedgerPage | null;
      demo: DemoRun | null;
    };
export type ConsoleAction =
  | { type: 'language'; language: Locale }
  | { type: 'login-start' }
  | { type: 'login'; session: PublicSession }
  | { type: 'signed-out'; error: ApiFailure | null }
  | { type: 'failure'; error: ApiFailure }
  | { type: 'begin'; operation: Exclude<Operation, 'idle'> }
  | { type: 'uploaded'; document: DocumentInfo }
  | { type: 'audited'; audit: Audit }
  | { type: 'submitted'; ticket: Ticket }
  | { type: 'context'; context: RunContext }
  | { type: 'queue-busy'; busy: boolean }
  | { type: 'ledger'; ledger: LedgerPage }
  | { type: 'ticket-finished'; ticketId: string }
  | { type: 'demo'; run: DemoRun }
  | { type: 'demo-busy'; busy: boolean }
  | { type: 'demo-selected'; document: DocumentInfo; audit: Audit }
  | { type: 'demo-ticket'; ticketId: string; status: Ticket['status'] };
export const initialState: ConsoleState = {
  status: 'signedOut',
  language: 'en-IN',
  login: 'idle',
  error: null,
};
export function consoleReducer(
  state: ConsoleState,
  action: ConsoleAction,
): ConsoleState {
  if (action.type === 'language')
    return { ...state, language: action.language };
  if (action.type === 'signed-out')
    return {
      status: 'signedOut',
      language: state.language,
      login: 'idle',
      error: action.error,
    };
  if (action.type === 'login-start')
    return state.status === 'signedOut'
      ? { ...state, login: 'pending', error: null }
      : state;
  if (action.type === 'login')
    return {
      status: 'signedIn',
      language: state.language,
      session: action.session,
      context: { kind: 'live' },
      selection: { kind: 'empty' },
      operation: 'idle',
      error: null,
      ledger: null,
      demo: null,
    };
  if (action.type === 'failure') {
    if (state.status === 'signedOut')
      return { ...state, login: 'idle', error: action.error };
    const selection =
      state.selection.kind === 'document' &&
      state.selection.review.kind === 'audited' &&
      action.error.status === 409
        ? {
            ...state.selection,
            review: {
              ...state.selection.review,
              ticket: null,
              freshness: 'conflict' as const,
            },
          }
        : state.selection;
    return { ...state, selection, operation: 'idle', error: action.error };
  }
  if (state.status !== 'signedIn') return state;
  switch (action.type) {
    case 'demo-busy': return { ...state, operation: action.busy ? 'demo' : state.operation === 'demo' ? 'idle' : state.operation };
    case 'demo': return { ...state, context: { kind: 'demo', runId: action.run.run_id }, demo: action.run, selection: { kind: 'empty' }, operation: 'idle', error: null, ledger: null };
    case 'demo-selected': return state.demo && state.demo.cards.some(card => card.audit_id === action.audit.audit_id && card.document_id === action.document.document_id)
      ? { ...state, operation: 'idle', selection: { kind: 'document', document: action.document, review: { kind: 'audited', audit: action.audit, ticket: state.demo.ticket.audit_id === action.audit.audit_id ? state.demo.ticket : null, freshness: 'current' } } } : state;
    case 'demo-ticket': return state.demo?.ticket.ticket_id === action.ticketId ? { ...state, demo: { ...state.demo, ticket: { ...state.demo.ticket, status: action.status } } } : state;
    case 'ticket-finished':
      return state.selection.kind === 'document' &&
        state.selection.review.kind === 'audited' &&
        state.selection.review.ticket?.ticket_id === action.ticketId
        ? {
            ...state,
            selection: {
              ...state.selection,
              review: {
                ...state.selection.review,
                ticket: null,
                freshness: 'unknown',
              },
            },
          }
        : state;
    case 'queue-busy':
      return {
        ...state,
        operation: action.busy
          ? 'approval'
          : state.operation === 'approval'
            ? 'idle'
            : state.operation,
      };
    case 'ledger':
      return { ...state, ledger: action.ledger };
    case 'begin': {
      const selection: Selection =
        action.operation === 'upload'
          ? { kind: 'empty' }
          : (action.operation === 'audit' || action.operation === 'correct') &&
              state.selection.kind === 'document' &&
              state.selection.review.kind === 'audited'
            ? {
                ...state.selection,
                review: {
                  ...state.selection.review,
                  ticket: null,
                  freshness: 'unknown',
                },
              }
            : state.selection;
      return { ...state, operation: action.operation, error: null, selection };
    }
    case 'uploaded':
      return {
        ...state,
        operation: 'idle',
        error: null,
        selection: {
          kind: 'document',
          document: action.document,
          review: { kind: 'unaudited' },
        },
      };
    case 'audited':
      if (
        state.selection.kind !== 'document' ||
        state.selection.document.document_id !== action.audit.document_id
      )
        return state;
      return {
        ...state,
        operation: 'idle',
        error: null,
        selection: {
          ...state.selection,
          review: {
            kind: 'audited',
            audit: action.audit,
            ticket: null,
            freshness: 'current',
          },
        },
      };
    case 'submitted':
      if (
        state.selection.kind !== 'document' ||
        state.selection.review.kind !== 'audited' ||
        state.selection.review.audit.audit_id !== action.ticket.audit_id ||
        state.selection.document.document_id !== action.ticket.document_id
      )
        return state;
      return {
        ...state,
        operation: 'idle',
        selection: {
          ...state.selection,
          review: { ...state.selection.review, ticket: action.ticket },
        },
      };
    case 'context':
      return {
        ...state,
        context: action.context,
        selection: { kind: 'empty' },
        operation: 'idle',
        error: null,
        ledger: null,
        demo: null,
      };
  }
}

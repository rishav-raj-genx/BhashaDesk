import { useEffect, useRef, useState } from 'react';
import type { ReactElement } from 'react';
import type { ApiClient, ApiFailure, DemoRun, Locale } from '../api/client';
import { translations } from '../i18n';

export interface DemoButtonProps {
  api: ApiClient; onDemoStarted: (run: DemoRun) => void; locale: Locale;
  disabled: boolean; onBusyChange: (busy: boolean) => void;
}
export default function DemoButton({ api, onDemoStarted, locale, disabled, onBusyChange }: DemoButtonProps): ReactElement {
  const copy = translations[locale];
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiFailure | null>(null);
  const lock = useRef(false); const controller = useRef<AbortController | null>(null);
  useEffect(() => (): void => { controller.current?.abort(); }, []);
  async function start(): Promise<void> {
    if (lock.current || disabled || !api.authenticated) return;
    lock.current = true; setBusy(true); setError(null); onBusyChange(true);
    const request = new AbortController(); controller.current = request;
    try {
      const result = await api.demo(null, request.signal);
      if (request.signal.aborted) return;
      if (result.ok) onDemoStarted(result.value); else if (result.error.kind !== 'aborted') setError(result.error);
    } finally { lock.current = false; if (!request.signal.aborted) { setBusy(false); onBusyChange(false); } }
  }
  return <div aria-busy={busy}>
    <button type="button" disabled={disabled || busy || !api.authenticated} onClick={(): void => { void start(); }}>{busy ? copy.demoProgress : copy.startDemo}</button>
    {busy && <p role="status">{copy.demoProgress}</p>}
    {error && <p role="alert">{copy.error} · {error.code} {error.retryable ? copy.retryable : ''}</p>}
  </div>;
}

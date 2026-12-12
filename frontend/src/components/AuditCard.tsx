import { useState } from 'react';
import type { SyntheticEvent, ReactElement } from 'react';
import type { Audit, Correction, Locale } from '../api/client';
import { correctionSchema } from '../api/client';
import { formatMoney, issueLabels, translations } from '../i18n';

interface AuditCardProps {
  language: Locale;
  audit: Audit | null;
  hasDocument: boolean;
  busy: boolean;
  conflict: boolean;
  needsRefresh: boolean;
  onAudit: () => Promise<void>;
  onCorrect: (fields: Correction) => Promise<void>;
}
const editable = [
  'vendor_name',
  'vendor_gstin',
  'invoice_number',
  'invoice_date',
  'subtotal',
  'gst',
  'total',
] as const;
type Editable = (typeof editable)[number];
type Draft = Record<Editable, string>;
interface CorrectionFormProps {
  audit: Audit;
  language: Locale;
  disabled: boolean;
  onCorrect: (fields: Correction) => Promise<void>;
}
function CorrectionForm({
  audit,
  language,
  disabled,
  onCorrect,
}: CorrectionFormProps): ReactElement {
  const copy = translations[language];
  const source = audit.invoice ?? audit.candidate;
  const original: Draft = {
    vendor_name: source?.vendor_name ?? '',
    vendor_gstin: source?.vendor_gstin ?? '',
    invoice_number: source?.invoice_number ?? '',
    invoice_date: source?.invoice_date ?? '',
    subtotal: source?.subtotal ?? '',
    gst: source?.gst ?? '',
    total: source?.total ?? '',
  };
  const [draft, setDraft] = useState<Draft>(original);
  const [invalid, setInvalid] = useState(false);
  async function submit(event: SyntheticEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    if (disabled) return;
    const fields: Correction = {};
    for (const key of editable)
      if (draft[key] !== original[key])
        fields[key] =
          key === 'vendor_gstin' && draft[key] === '' ? null : draft[key];
    if (!correctionSchema.safeParse(fields).success) {
      setInvalid(true);
      return;
    }
    setInvalid(false);
    await onCorrect(fields);
  }
  return (
    <form
      onSubmit={(event): void => {
        void submit(event);
      }}
    >
      <fieldset disabled={disabled}>
        <legend>{copy.correct}</legend>
        <p>{copy.correctionHelp}</p>
        {editable.map((key) => (
          <div key={key}>
            <label htmlFor={`correct-${key}`}>{copy[key]}</label>
            <input
              id={`correct-${key}`}
              type={key === 'invoice_date' ? 'date' : 'text'}
              inputMode={
                key === 'subtotal' || key === 'gst' || key === 'total'
                  ? 'decimal'
                  : 'text'
              }
              maxLength={key === 'vendor_gstin' ? 64 : 256}
              value={draft[key]}
              onChange={(event): void => {
                setDraft({ ...draft, [key]: event.target.value });
                setInvalid(false);
              }}
            />
          </div>
        ))}
        {invalid && <p role="alert">{copy.noChanges}</p>}
        <button type="submit">{copy.save}</button>
      </fieldset>
    </form>
  );
}
export default function AuditCard({
  language,
  audit,
  hasDocument,
  busy,
  conflict,
  needsRefresh,
  onAudit,
  onCorrect,
}: AuditCardProps): ReactElement {
  const copy = translations[language];
  const source = audit?.invoice ?? audit?.candidate;
  const evidence = [
    ...(source?.evidence ?? []),
    ...(audit?.issues.flatMap((issue) => issue.evidence) ?? []),
  ];
  return (
    <section className="pane" aria-labelledby="audit-heading" aria-busy={busy}>
      <h2 id="audit-heading">{copy.audit}</h2>
      {hasDocument && (
        <button
          type="button"
          disabled={busy}
          onClick={(): void => {
            void onAudit();
          }}
        >
          {busy ? copy.busy : copy.auditAction}
        </button>
      )}
      {!audit ? (
        <p className="empty-state">{copy.noAudit}</p>
      ) : (
        <>
          <p className={`audit-status status-${audit.status}`} role="status">
            {audit.status} · {copy[audit.status]}
          </p>
          <p>
            {copy.policy}: {audit.policy_version} · {copy.revision}:{' '}
            {audit.revision}
          </p>
          {conflict && <p role="alert">{copy.conflict}</p>}
          {needsRefresh && !conflict && !busy && (
            <p role="alert">{copy.refresh}</p>
          )}
          <h3>{audit.invoice ? copy.verified : copy.candidate}</h3>
          <dl>
            {editable.map((key) => (
              <div key={key}>
                <dt>{copy[key]}</dt>
                <dd>
                  {source?.[key] == null
                    ? '—'
                    : key === 'subtotal' || key === 'gst' || key === 'total'
                      ? formatMoney(source[key])
                      : source[key]}
                </dd>
              </div>
            ))}
            <div>
              <dt>{copy.currency}</dt>
              <dd>INR</dd>
            </div>
          </dl>
          {!source?.vendor_gstin && <p>{copy.missingGstin}</p>}
          {audit.issues.length === 0 ? (
            <p>{copy.noIssues}</p>
          ) : (
            <ul className="issues">
              {audit.issues.map((issue, index) => (
                <li key={`${issue.code}-${String(index)}`}>
                  <strong>{issue.code}</strong>
                  <p>{issueLabels[language][issue.code]}</p>
                  <p>{issue.message}</p>
                  {issue.field && <p>{copy[issue.field]}</p>}
                </li>
              ))}
            </ul>
          )}
          <details>
            <summary>{copy.evidence}</summary>
            {evidence.length === 0 ? (
              <p>{copy.noEvidence}</p>
            ) : (
              <ul>
                {evidence.map((item, index) => (
                  <li key={index}>
                    {copy[item.field]} · {copy.page} {item.source_page},{' '}
                    {copy.line} {item.source_line} · {item.extraction_method}
                    <blockquote>{item.text_span}</blockquote>
                  </li>
                ))}
              </ul>
            )}
          </details>
          <CorrectionForm
            key={audit.audit_id}
            audit={audit}
            language={language}
            disabled={busy || needsRefresh}
            onCorrect={onCorrect}
          />
        </>
      )}
    </section>
  );
}

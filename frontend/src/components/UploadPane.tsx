import { useEffect, useRef, useState } from 'react';
import type { SyntheticEvent, ReactElement } from 'react';
import type { ApiResult, DocumentInfo } from '../api/client';
import type { Copy } from '../i18n';

interface UploadPaneProps {
  copy: Copy;
  busy: boolean;
  authenticated: boolean;
  document: DocumentInfo | null;
  onUpload: (file: File) => Promise<void>;
  onDownload: (id: string) => Promise<ApiResult<Blob>>;
}
export default function UploadPane({
  copy,
  busy,
  authenticated,
  document,
  onUpload,
  onDownload,
}: UploadPaneProps): ReactElement {
  const [file, setFile] = useState<File | null>(null);
  const [invalid, setInvalid] = useState(false);
  const [downloadBusy, setDownloadBusy] = useState(false);
  const [downloadUrl, setDownloadUrl] = useState<string | null>(null);
  const urlRef = useRef<string | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return (): void => {
      alive.current = false;
      if (urlRef.current) URL.revokeObjectURL(urlRef.current);
    };
  }, []);
  async function upload(event: SyntheticEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    if (busy || !authenticated) return;
    if (
      !file ||
      file.size === 0 ||
      file.size > 10_000_000 ||
      !['application/pdf', 'image/png', 'image/jpeg', 'image/webp'].includes(
        file.type,
      )
    ) {
      setInvalid(true);
      return;
    }
    setInvalid(false);
    await onUpload(file);
  }
  async function download(): Promise<void> {
    if (!document || busy || downloadBusy) return;
    setDownloadBusy(true);
    const result = await onDownload(document.document_id);
    if (!alive.current) return;
    setDownloadBusy(false);
    if (result.ok) {
      if (urlRef.current) URL.revokeObjectURL(urlRef.current);
      const url = URL.createObjectURL(result.value);
      urlRef.current = url;
      setDownloadUrl(url);
    }
  }
  return (
    <section
      className="pane"
      aria-labelledby="upload-heading"
      aria-busy={busy || downloadBusy}
    >
      <h2 id="upload-heading">{copy.upload}</h2>
      <p id="upload-help">{copy.uploadHelp}</p>
      {authenticated && (
        <form
          onSubmit={(event): void => {
            void upload(event);
          }}
        >
          <label htmlFor="receipt-file">{copy.chooseFile}</label>
          <input
            id="receipt-file"
            type="file"
            accept="application/pdf,image/png,image/jpeg,image/webp"
            aria-describedby="upload-help"
            disabled={busy}
            onChange={(event): void => {
              setFile(event.target.files?.[0] ?? null);
              setInvalid(false);
            }}
          />
          {invalid && <p role="alert">{copy.fileInvalid}</p>}
          <button type="submit" disabled={busy || !file}>
            {busy ? copy.busy : copy.uploadAction}
          </button>
        </form>
      )}
      {document ? (
        <div className="document-details">
          <p>{document.filename}</p>
          <p>
            {document.media_type} · {document.size_bytes} bytes
          </p>
          <button
            type="button"
            disabled={busy || downloadBusy}
            onClick={(): void => {
              void download();
            }}
          >
            {downloadBusy ? copy.busy : copy.download}
          </button>
          {downloadUrl && (
            <a
              className="download-link"
              href={downloadUrl}
              download={document.filename}
            >
              {copy.downloadReady}
            </a>
          )}
        </div>
      ) : (
        <p className="empty-state">{copy.noDocument}</p>
      )}
    </section>
  );
}

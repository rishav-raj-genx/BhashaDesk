import { useState } from 'react';
import type { ReactElement, SyntheticEvent } from 'react';
import type { ApiClient, Locale, VoiceSource } from '../api/client';
import { translations } from '../i18n';
import { useVoice } from '../hooks/useVoice';

interface VoiceControlsProps {
  api: ApiClient;
  locale: Locale;
}
export default function VoiceControls({
  api,
  locale,
}: VoiceControlsProps): ReactElement {
  const voice = useVoice(locale, api);
  const copy = translations[locale];
  const [consent, setConsent] = useState(false);
  const [source, setSource] = useState<VoiceSource | null>(null);
  const active =
    voice.state.kind === 'listening' || voice.state.kind === 'recording';
  const busy = active || voice.state.kind === 'transcribing';
  function normalize(event: SyntheticEvent<HTMLFormElement>): void {
    event.preventDefault();
    void voice.normalize(source ?? undefined);
  }
  return (
    <section
      className="pane mt-5"
      aria-labelledby="voice-heading"
      aria-busy={busy}
    >
      <h2 id="voice-heading">{copy.voice}</h2>
      <p>{copy.speechPrivacy}</p>
      <p>{copy.voiceSafety}</p>
      <button
        type="button"
        disabled={busy || !voice.speechAvailable}
        onClick={(): void => {
          setSource(null);
          void voice.startSpeech();
        }}
      >
        {copy.startSpeech}
      </button>
      {!voice.speechAvailable && <p>{copy.speechUnavailable}</p>}
      <label>
        <input
          className="mr-2 h-4 w-4 p-0"
          type="checkbox"
          checked={consent}
          onChange={(event): void => {
            setConsent(event.target.checked);
            if (!event.target.checked) voice.abort();
          }}
        />
        {copy.audioConsent}
      </label>
      <button
        type="button"
        disabled={busy || !consent || !voice.recordingAvailable}
        onClick={(): void => {
          setSource(null);
          void voice.startRecording(consent);
        }}
      >
        {copy.startRecording}
      </button>
      <p>{copy.audioBounds}</p>
      {active && (
        <button type="button" onClick={voice.stop}>
          {copy.stopVoice}
        </button>
      )}
      {busy && (
        <button type="button" onClick={voice.abort}>
          {copy.abortVoice}
        </button>
      )}
      <form onSubmit={normalize}>
        <label htmlFor="voice-transcript">{copy.transcript}</label>
        <textarea
          className="block w-full min-w-0 resize-y rounded border border-[#83978b] bg-white p-2"
          id="voice-transcript"
          maxLength={4000}
          rows={4}
          style={{ width: '100%', maxWidth: '100%' }}
          value={voice.state.text}
          disabled={busy}
          onChange={(event): void => {
            voice.setText(event.target.value);
            setSource(null);
          }}
        />
        <label htmlFor="voice-source">{copy.transcriptSource}</label>
        <select
          className="block w-full min-w-0 rounded border border-[#83978b] bg-white p-2"
          id="voice-source"
          value={source ?? 'automatic'}
          disabled={busy}
          style={{ maxWidth: '100%' }}
          onChange={(event): void => {
            const value = event.target.value;
            setSource(
              value === 'typed' || value === 'whisperkit' || value === 'vaani'
                ? value
                : null,
            );
          }}
        >
          <option value="automatic">{copy.sourceAutomatic}</option>
          <option value="typed">{copy.sourceTyped}</option>
          <option value="whisperkit">WhisperKit</option>
          <option value="vaani">Vaani</option>
        </select>
        <button type="submit" disabled={busy || !voice.state.text.trim()}>
          {copy.reviewTranscript}
        </button>
      </form>
      <p role="status">{busy ? copy.busy : copy.voiceReview}</p>
      {voice.state.kind === 'listening' && (
        <p aria-live="polite">{voice.state.interim}</p>
      )}
      {voice.state.kind === 'error' && (
        <div role="alert">
          <p>{copy.voiceError}</p>
          <p>{voice.state.code}</p>
          {voice.state.guidance && <p>{voice.state.guidance}</p>}
          <p>{copy.typedFallback}</p>
        </div>
      )}
      {voice.state.kind === 'review' && voice.state.suggestion && (
        <div role="status">
          <p>
            {copy.intent}: {voice.state.suggestion.intent}
          </p>
          <p>{voice.state.suggestion.guidance}</p>
          <p>{copy.voiceSafety}</p>
        </div>
      )}
    </section>
  );
}

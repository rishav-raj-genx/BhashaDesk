import { useEffect, useRef, useState } from 'react';
import type {
  ApiClient,
  Locale,
  VoiceSource,
  VoiceSuggestion,
} from '../api/client';

interface SpeechAlternative {
  transcript: string;
}
interface SpeechResult {
  isFinal: boolean;
  length: number;
  [index: number]: SpeechAlternative | undefined;
}
interface SpeechEvent {
  results: ArrayLike<SpeechResult>;
  resultIndex: number;
}
interface SpeechRecognizer {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  onresult: ((event: SpeechEvent) => void) | null;
  onerror: ((event: { error: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
}
interface SpeechConstructor {
  new (): SpeechRecognizer;
}
interface MicrophoneNavigator {
  readonly mediaDevices?: Pick<MediaDevices, 'getUserMedia'>;
}
function isSpeechConstructor(value: unknown): value is SpeechConstructor {
  return typeof value === 'function';
}
function speechConstructor(): SpeechConstructor | null {
  if (
    'SpeechRecognition' in window &&
    isSpeechConstructor(window.SpeechRecognition)
  )
    return window.SpeechRecognition;
  if (
    'webkitSpeechRecognition' in window &&
    isSpeechConstructor(window.webkitSpeechRecognition)
  )
    return window.webkitSpeechRecognition;
  return null;
}
interface VoiceText {
  text: string;
  source: VoiceSource;
}
export type VoiceState =
  | ({ kind: 'idle' } & VoiceText)
  | ({ kind: 'listening'; interim: string } & VoiceText)
  | ({ kind: 'recording'; startedAt: number } & VoiceText)
  | ({ kind: 'transcribing' } & VoiceText)
  | ({ kind: 'review'; suggestion: VoiceSuggestion | null } & VoiceText)
  | ({ kind: 'error'; code: string; guidance: string | null } & VoiceText);
export interface VoiceController {
  state: VoiceState;
  speechAvailable: boolean;
  recordingAvailable: boolean;
  setText: (text: string) => void;
  startSpeech: () => Promise<void>;
  startRecording: (consent: boolean) => Promise<void>;
  stop: () => void;
  abort: () => void;
  normalize: (source?: VoiceSource) => Promise<void>;
}
interface Runtime {
  generation: number;
  alive: boolean;
  stream: MediaStream | null;
  speech: SpeechRecognizer | null;
  recorder: MediaRecorder | null;
  timer: ReturnType<typeof setTimeout> | null;
  request: AbortController | null;
  chunks: Blob[];
  bytes: number;
  text: string;
  source: VoiceSource;
  busy: boolean;
}
function release(runtime: Runtime): void {
  runtime.generation += 1;
  runtime.request?.abort();
  runtime.request = null;
  if (runtime.timer !== null) clearTimeout(runtime.timer);
  runtime.timer = null;
  if (runtime.speech) {
    runtime.speech.onresult = null;
    runtime.speech.onerror = null;
    runtime.speech.onend = null;
    runtime.speech.abort();
    runtime.speech = null;
  }
  if (runtime.recorder) {
    runtime.recorder.ondataavailable = null;
    runtime.recorder.onerror = null;
    runtime.recorder.onstop = null;
    if (runtime.recorder.state !== 'inactive') runtime.recorder.stop();
    runtime.recorder = null;
  }
  runtime.stream?.getTracks().forEach((track) => {
    track.stop();
  });
  runtime.stream = null;
  runtime.chunks = [];
  runtime.bytes = 0;
  runtime.busy = false;
}
const MAX_BYTES = 10_000_000;
const MAX_MS = 60_000;
const idle: VoiceState = { kind: 'idle', text: '', source: 'typed' };

export function useVoice(locale: Locale, api: ApiClient): VoiceController {
  const [stored, setStored] = useState<{ locale: Locale; value: VoiceState }>({
    locale,
    value: idle,
  });
  if (stored.locale !== locale) setStored({ locale, value: idle });
  const runtime = useRef<Runtime>({
    generation: 0,
    alive: true,
    stream: null,
    speech: null,
    recorder: null,
    timer: null,
    request: null,
    chunks: [],
    bytes: 0,
    text: '',
    source: 'typed',
    busy: false,
  });
  const state = stored.locale === locale ? stored.value : idle;
  function publish(value: VoiceState): void {
    if (runtime.current.alive) setStored({ locale, value });
  }
  function fail(code: string, guidance: string | null = null): void {
    const current = runtime.current;
    release(current);
    publish({
      kind: 'error',
      text: current.text,
      source: current.source,
      code,
      guidance,
    });
  }
  useEffect(() => {
    const current = runtime.current;
    current.alive = true;
    current.text = '';
    current.source = 'typed';
    const visibility = (): void => {
      if (document.visibilityState === 'hidden') {
        release(current);
        if (current.alive)
          setStored({
            locale,
            value: { kind: 'idle', text: current.text, source: current.source },
          });
      }
    };
    document.addEventListener('visibilitychange', visibility);
    return (): void => {
      current.alive = false;
      release(current);
      document.removeEventListener('visibilitychange', visibility);
    };
  }, [api, locale]);
  async function permission(): Promise<{
    stream: MediaStream;
    generation: number;
  } | null> {
    const current = runtime.current;
    if (current.busy || document.visibilityState === 'hidden') return null;
    release(current);
    current.busy = true;
    const generation = current.generation;
    publish({
      kind: 'transcribing',
      text: current.text,
      source: current.source,
    });
    try {
      const browser: MicrophoneNavigator = navigator;
      if (
        !browser.mediaDevices ||
        typeof browser.mediaDevices.getUserMedia !== 'function'
      ) {
        fail('MICROPHONE_UNAVAILABLE');
        return null;
      }
      const stream = await browser.mediaDevices.getUserMedia({ audio: true });
      if (!current.alive || current.generation !== generation) {
        stream.getTracks().forEach((track) => {
          track.stop();
        });
        return null;
      }
      current.stream = stream;
      return { stream, generation };
    } catch {
      if (current.alive && current.generation === generation)
        fail('MICROPHONE_DENIED');
      return null;
    }
  }
  async function startSpeech(): Promise<void> {
    const Constructor = speechConstructor();
    if (!Constructor) {
      fail('SPEECH_UNAVAILABLE');
      return;
    }
    const grant = await permission();
    if (!grant) return;
    const current = runtime.current;
    try {
      const speech = new Constructor();
      current.speech = speech;
      current.source = 'browser';
      speech.lang = locale;
      speech.continuous = false;
      speech.interimResults = true;
      const previousText = current.text;
      speech.onresult = (event): void => {
        if (!current.alive || current.generation !== grant.generation) return;
        const final: string[] = [];
        const interim: string[] = [];
        for (let index = 0; index < event.results.length; index += 1) {
          const result = event.results[index];
          const alternative = result?.[0];
          if (alternative)
            (result.isFinal ? final : interim).push(alternative.transcript);
        }
        const text = [previousText, ...final].filter(Boolean).join(' ');
        if (text.length + interim.join(' ').length > 4000) {
          fail('TRANSCRIPT_TOO_LONG');
          return;
        }
        current.text = text;
        publish({
          kind: 'listening',
          text,
          source: 'browser',
          interim: interim.join(' '),
        });
      };
      speech.onerror = (event): void => {
        if (current.alive && current.generation === grant.generation)
          fail(
            event.error === 'not-allowed'
              ? 'MICROPHONE_DENIED'
              : 'SPEECH_FAILED',
          );
      };
      speech.onend = (): void => {
        if (!current.alive || current.generation !== grant.generation) return;
        release(current);
        publish({
          kind: 'review',
          text: current.text,
          source: 'browser',
          suggestion: null,
        });
      };
      speech.start();
      publish({
        kind: 'listening',
        text: current.text,
        source: 'browser',
        interim: '',
      });
    } catch {
      fail('SPEECH_FAILED');
    }
  }
  async function startRecording(consent: boolean): Promise<void> {
    if (!consent) {
      fail('CONSENT_REQUIRED');
      return;
    }
    if (typeof MediaRecorder === 'undefined') {
      fail('RECORDER_UNAVAILABLE');
      return;
    }
    const mime = [
      'audio/webm;codecs=opus',
      'audio/ogg;codecs=opus',
      'audio/wav',
    ].find((value) => MediaRecorder.isTypeSupported(value));
    if (!mime) {
      fail('UNSUPPORTED_AUDIO');
      return;
    }
    const grant = await permission();
    if (!grant) return;
    const current = runtime.current;
    try {
      const recorder = new MediaRecorder(grant.stream, { mimeType: mime });
      current.recorder = recorder;
      current.source = 'groq';
      recorder.ondataavailable = (event): void => {
        if (current.generation !== grant.generation || !current.alive) return;
        current.bytes += event.data.size;
        if (current.bytes > MAX_BYTES) {
          fail('AUDIO_TOO_LARGE');
          return;
        }
        current.chunks.push(event.data);
      };
      recorder.onerror = (): void => {
        if (current.generation === grant.generation) fail('RECORDER_FAILED');
      };
      recorder.onstop = (): void => {
        if (current.generation !== grant.generation || !current.alive) return;
        const blob = new Blob(current.chunks, {
          type: mime.split(';')[0] ?? mime,
        });
        release(current);
        if (blob.size === 0) {
          fail('EMPTY_AUDIO');
          return;
        }
        const controller = new AbortController();
        current.request = controller;
        current.busy = true;
        const generation = current.generation;
        publish({ kind: 'transcribing', text: current.text, source: 'groq' });
        void api
          .audio(
            new File(
              [blob],
              `recording.${mime.startsWith('audio/ogg') ? 'ogg' : mime.startsWith('audio/wav') ? 'wav' : 'webm'}`,
              { type: blob.type },
            ),
            locale,
            true,
            controller.signal,
          )
          .then((result) => {
            if (!current.alive || current.generation !== generation) return;
            current.busy = false;
            current.request = null;
            if (!result.ok) {
              fail(result.error.code);
              return;
            }
            if (result.value.status === 'transcript_needed') {
              fail(result.value.reason, result.value.guidance);
              return;
            }
            current.text = result.value.text;
            publish({
              kind: 'review',
              text: current.text,
              source: 'groq',
              suggestion: result.value.suggestion,
            });
          })
          .catch((): void => {
            if (current.alive && current.generation === generation)
              fail('VOICE_REQUEST_FAILED');
          });
      };
      recorder.start(250);
      current.timer = setTimeout((): void => {
        if (current.generation === grant.generation) fail('AUDIO_TIME_LIMIT');
      }, MAX_MS);
      publish({
        kind: 'recording',
        text: current.text,
        source: 'groq',
        startedAt: Date.now(),
      });
    } catch {
      fail('RECORDER_FAILED');
    }
  }
  function stop(): void {
    const current = runtime.current;
    if (current.recorder?.state === 'recording') {
      if (current.timer !== null) clearTimeout(current.timer);
      current.timer = null;
      current.recorder.stop();
      current.stream?.getTracks().forEach((track) => {
        track.stop();
      });
      current.stream = null;
    } else current.speech?.stop();
  }
  function abort(): void {
    const current = runtime.current;
    release(current);
    publish({ kind: 'idle', text: current.text, source: current.source });
  }
  function setText(text: string): void {
    if (text.length > 4000) return;
    const current = runtime.current;
    release(current);
    current.text = text;
    current.source = 'typed';
    publish({ kind: 'idle', text, source: 'typed' });
  }
  async function normalize(source?: VoiceSource): Promise<void> {
    const current = runtime.current;
    if (current.busy) return;
    if (!current.text.trim() || current.text.length > 4000) {
      fail('TRANSCRIPT_REQUIRED');
      return;
    }
    release(current);
    current.busy = true;
    current.source = source ?? current.source;
    const generation = current.generation;
    const controller = new AbortController();
    current.request = controller;
    publish({
      kind: 'transcribing',
      text: current.text,
      source: current.source,
    });
    try {
      const result = await api.transcript(
        { text: current.text, locale, source: current.source },
        controller.signal,
      );
      if (!current.alive || current.generation !== generation) return;
      current.busy = false;
      current.request = null;
      if (!result.ok) {
        fail(result.error.code);
        return;
      }
      publish({
        kind: 'review',
        text: current.text,
        source: current.source,
        suggestion: result.value,
      });
    } catch {
      if (current.alive && current.generation === generation)
        fail('VOICE_REQUEST_FAILED');
    }
  }
  return {
    state,
    speechAvailable: speechConstructor() !== null,
    recordingAvailable: typeof MediaRecorder !== 'undefined',
    setText,
    startSpeech,
    startRecording,
    stop,
    abort,
    normalize,
  };
}

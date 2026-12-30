import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api/client";

interface SpeechRecognitionResultAlternativeLike {
  transcript: string;
}

interface SpeechRecognitionResultLike {
  isFinal: boolean;
  length: number;
  [index: number]: SpeechRecognitionResultAlternativeLike;
}

interface SpeechRecognitionEventLike extends Event {
  resultIndex: number;
  results: {
    length: number;
    [index: number]: SpeechRecognitionResultLike;
  };
}

interface SpeechRecognitionErrorEventLike extends Event {
  error: string;
}

interface SpeechRecognitionLike extends EventTarget {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  onresult: ((ev: SpeechRecognitionEventLike) => void) | null;
  onerror: ((ev: SpeechRecognitionErrorEventLike) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
}

type SpeechRecognitionCtor = new () => SpeechRecognitionLike;

interface WindowWithSpeech extends Window {
  SpeechRecognition?: SpeechRecognitionCtor;
  webkitSpeechRecognition?: SpeechRecognitionCtor;
}

function getSpeechRecognitionCtor(): SpeechRecognitionCtor | null {
  if (typeof window === "undefined") return null;
  const win = window as WindowWithSpeech;
  return win.SpeechRecognition ?? win.webkitSpeechRecognition ?? null;
}

export interface UseVoiceInputOptions {
  lang: string;
  sttAvailable: boolean;
  onTranscript: (text: string) => void;
  onError: (message: string) => void;
}

export function useVoiceInput({
  lang,
  sttAvailable,
  onTranscript,
  onError,
}: UseVoiceInputOptions) {
  const [listening, setListening] = useState(false);
  const [interimText, setInterimText] = useState("");
  const recognitionRef = useRef<SpeechRecognitionLike | null>(null);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);

  const speechCtor = getSpeechRecognitionCtor();
  const mediaFallbackSupported =
    typeof navigator !== "undefined" &&
    Boolean(navigator.mediaDevices?.getUserMedia) &&
    typeof MediaRecorder !== "undefined" &&
    sttAvailable;

  const isSupported = speechCtor !== null || mediaFallbackSupported;

  const stop = useCallback(() => {
    if (recognitionRef.current) {
      try {
        recognitionRef.current.stop();
      } catch {
        // ignore stop errors
      }
      recognitionRef.current = null;
    }
    if (recorderRef.current && recorderRef.current.state !== "inactive") {
      try {
        recorderRef.current.stop();
      } catch {
        // ignore stop errors
      }
    }
    setListening(false);
    setInterimText("");
  }, []);

  useEffect(() => {
    return () => {
      recognitionRef.current?.abort();
      if (recorderRef.current && recorderRef.current.state !== "inactive") {
        recorderRef.current.stop();
      }
    };
  }, []);

  const start = useCallback(async () => {
    if (listening) {
      stop();
      return;
    }

    const ctor = getSpeechRecognitionCtor();
    if (ctor) {
      const rec = new ctor();
      rec.lang = lang;
      rec.continuous = false;
      rec.interimResults = true;
      recognitionRef.current = rec;
      setListening(true);
      setInterimText("");

      rec.onresult = (ev) => {
        let interim = "";
        let finalText = "";
        for (let i = ev.resultIndex; i < ev.results.length; i++) {
          const result = ev.results[i];
          const text = result[0]?.transcript ?? "";
          if (result.isFinal) {
            finalText += text;
          } else {
            interim += text;
          }
        }
        setInterimText(interim);
        if (finalText.trim()) {
          onTranscript(finalText.trim());
        }
      };

      rec.onerror = (ev) => {
        if (ev.error !== "aborted" && ev.error !== "no-speech") {
          onError(`音声入力エラー: ${ev.error}`);
        }
        setListening(false);
        setInterimText("");
      };

      rec.onend = () => {
        recognitionRef.current = null;
        setListening(false);
        setInterimText("");
      };

      try {
        rec.start();
      } catch (err) {
        onError(`音声入力を開始できませんでした: ${(err as Error).message}`);
        recognitionRef.current = null;
        setListening(false);
      }
      return;
    }

    if (mediaFallbackSupported) {
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        chunksRef.current = [];
        const recorder = new MediaRecorder(stream);
        recorderRef.current = recorder;
        setListening(true);
        setInterimText("録音中... タップで終了");

        recorder.ondataavailable = (ev) => {
          if (ev.data.size > 0) chunksRef.current.push(ev.data);
        };
        recorder.onstop = async () => {
          stream.getTracks().forEach((t) => t.stop());
          recorderRef.current = null;
          setListening(false);
          setInterimText("");
          const blob = new Blob(chunksRef.current, { type: "audio/webm" });
          if (blob.size === 0) return;
          try {
            const res = await api.transcribeAudio(blob, lang);
            if (res.text.trim()) {
              onTranscript(res.text.trim());
            }
          } catch (err) {
            onError(`音声認識エラー: ${(err as Error).message}`);
          }
        };
        recorder.start();
      } catch (err) {
        onError(`マイクにアクセスできません: ${(err as Error).message}`);
        setListening(false);
      }
      return;
    }

    onError("このブラウザ環境では音声入力を利用できません。");
  }, [lang, listening, mediaFallbackSupported, onError, onTranscript, stop]);

  return { isSupported, listening, interimText, toggle: start, stop };
}

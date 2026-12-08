/**
 * sessionStore.js
 * Zustand store — single source of truth for tutoring session state.
 * All state mutations go through defined actions only.
 *
 * Stage 2 additions:
 *  - studentId: anonymous UUID persisted in localStorage
 *  - sessionId: DB session ID returned by backend via X-Session-Id header
 *  - vizTriggers: list of visualization types suggested by Gemini tags
 *
 * The active session is persisted to localStorage, so a refresh doesn't lose
 * the conversation or the student's code. Transient flags are not persisted.
 */

import { create } from 'zustand';
import { persist } from 'zustand/middleware';
import useAuthStore from './authStore';

/** @typedef {'idle' | 'solving' | 'stuck' | 'solved' | 'reflecting' | 'complete'} SessionPhase */
/** @typedef {'conceptual' | 'directional' | 'structural' | 'code'} HintLevel */

const HINT_LEVELS = ['conceptual', 'directional', 'structural', 'code'];
const HINT_LABELS = {
  conceptual:  'Conceptual',
  directional: 'Directional',
  structural:  'Structural',
  code:        'Code-Level',
};

/* ── Student identity — always use real Supabase user ID ──────── */
// Read from authStore (JWT-verified UUID). Falls back to localStorage
// anonymous UUID only for unauthenticated dev sessions.
function getStudentId() {
  const authId = useAuthStore.getState().userId();
  if (authId) return authId;
  // Fallback for dev/unauthenticated use
  const key = 'socratic_student_id';
  let id = localStorage.getItem(key);
  if (!id) { id = crypto.randomUUID(); localStorage.setItem(key, id); }
  return id;
}

/* ── Initial state ────────────────────────────────────────────── */

const initialState = {
  /* ── Identity ─────────────────────────────────────────────── */
  studentId: getStudentId(),  // Real Supabase UUID (or anon fallback)
  sessionId: null,            // DB session ID returned by backend (X-Session-Id header)

  /* ── Problem ─────────────────────────────────────────────── */
  problem: null,
  isLoadingProblem: false,

  /* ── Editor ──────────────────────────────────────────────── */
  code: '',
  language: 'python',
  codeBuffers: {},        // { language: code } — each language keeps its own draft
  lastRun: null,          // latest run / test outcome, shared with the tutor

  /* ── AI tags ──────────────────────────────────────────────── */
  vizTriggers:       [],    // [{type, timestamp}]
  masteryEvents:     [],    // [{pattern, level, timestamp}]
  misconceptions:    [],    // [string]
  problemSolved:     false, // true when AI emits [PROBLEM_SOLVED]
  grounding:         null,  // structured problem knowledge from grounding engine

  /* ── Chat ────────────────────────────────────────────────── */
  messages: [],           // { id, role: 'tutor'|'student', content, timestamp }
  isStreaming: false,
  streamingContent: '',
  streamController: null,   // AbortController of the in-flight reply
  chatError: null,

  /* ── Hints ───────────────────────────────────────────────── */
  hintLevelIndex: -1,
  hintsUsed: [],

  /* ── Session ─────────────────────────────────────────────── */
  phase: 'idle',
  sessionStartTime: null,
  elapsedSeconds: 0,

  /* ── Reflection ──────────────────────────────────────────── */
  isReflectionOpen: false,
  previousPhase: null,      // restored if the reflection is dismissed

  /* ── Inferred signals (probabilistic, not authoritative) ─── */
  signals: {
    struggleIntensity: 0,
    hintsRequested: 0,
    codeEdits: 0,
    voiceReasoningGiven: false,
    messageCount: 0,           // total student messages this session
    avgMessageLength: 0,       // running average of student message length
    shortRepliesStreak: 0,     // consecutive short replies (< 15 chars) → frustration
  },
};

/* ── Store ───────────────────────────────────────────────────── */

const useSessionStore = create(persist((set, get) => ({
  ...initialState,
  ownerId: null,            // user the persisted session belongs to

  /* ── Problem actions ──────────────────────────────────────── */

  setProblem: (problem) => {
    get().streamController?.abort();
    const { language } = get();
    const starter = problem.starterCode?.[language] ?? '';
    set({
      ...initialState,
      studentId: getStudentId(),
      language,
      problem,
      code: starter,
      codeBuffers: { [language]: starter },
      phase: 'solving',
      sessionStartTime: Date.now(),
      messages: [
        {
          id: crypto.randomUUID(),
          role: 'tutor',
          content: `Let's work through **${problem.title}** together.\n\nBefore writing any code — what do you notice about the input and output? What's the problem really asking you to do?`,
          timestamp: new Date().toISOString(),
        },
      ],
    });
  },

  setLoadingProblem: (isLoading) => set({ isLoadingProblem: isLoading }),

  clearProblem: () => {
    get().streamController?.abort();
    set({ ...initialState, studentId: getStudentId() });
  },

  /* ── Session ID (returned by backend) ────────────────────── */

  setSessionId:  (sessionId)  => set({ sessionId }),

  /* ── Editor actions ───────────────────────────────────────── */

  setCode: (code) => {
    const { signals, language, codeBuffers } = get();
    set({
      code,
      codeBuffers: { ...codeBuffers, [language]: code },
      signals: { ...signals, codeEdits: signals.codeEdits + 1 },
    });
  },

  setLanguage: (language) => {
    const { codeBuffers, problem } = get();
    const code = codeBuffers[language] ?? problem?.starterCode?.[language] ?? '';
    set({ language, code, codeBuffers: { ...codeBuffers, [language]: code }, lastRun: null });
  },

  setLastRun: (lastRun) => set({ lastRun }),

  /* ── Chat actions ─────────────────────────────────────────── */

  addMessage: (role, content) =>
    set((s) => {
      const newSignals = { ...s.signals };
      if (role === 'student') {
        newSignals.messageCount = (newSignals.messageCount || 0) + 1;
        // Running average message length
        const prevTotal = (newSignals.avgMessageLength || 0) * ((newSignals.messageCount || 1) - 1);
        newSignals.avgMessageLength = Math.round((prevTotal + content.length) / newSignals.messageCount);
        // Short reply streak (< 15 chars → possible frustration)
        if (content.trim().length < 15) {
          newSignals.shortRepliesStreak = (newSignals.shortRepliesStreak || 0) + 1;
        } else {
          newSignals.shortRepliesStreak = 0;
        }
      }
      return {
        messages: [
          ...s.messages,
          { id: crypto.randomUUID(), role, content, timestamp: new Date().toISOString() },
        ],
        signals: newSignals,
      };
    }),

  startStreaming: () => set({ isStreaming: true, streamingContent: '', chatError: null }),

  setStreamController: (streamController) => set({ streamController }),

  /** Replace the in-flight text (retry, correction, or the authoritative reply). */
  replaceStream: (content) => set({ streamingContent: content }),

  setChatError: (chatError) => set({ chatError }),

  appendStreamChunk: (chunk) =>
    set((s) => ({ streamingContent: s.streamingContent + chunk })),

  finalizeStream: () =>
    set((s) => {
      const base = { isStreaming: false, streamingContent: '' };
      // Only add a message if there's actual content (prevents empty bubbles on error)
      if (!s.streamingContent.trim()) return base;
      return {
        ...base,
        messages: [
          ...s.messages,
          {
            id: crypto.randomUUID(),
            role: 'tutor',
            content: s.streamingContent,
            timestamp: new Date().toISOString(),
          },
        ],
      };
    }),

  /* ── Tag event handler ────────────────────────────────────── */

  handleTagEvent: ({ misconceptions = [], mastery = [], vizTriggers = [], problemSolved = false }) => {
    set((s) => {
      const updates = {};

      if (vizTriggers.length > 0) {
        updates.vizTriggers = [
          ...s.vizTriggers,
          ...vizTriggers.map((type) => ({ type, timestamp: new Date().toISOString() })),
        ];
      }

      if (mastery.length > 0) {
        updates.masteryEvents = [
          ...s.masteryEvents,
          ...mastery.map((e) => ({ ...e, timestamp: new Date().toISOString() })),
        ];
      }

      if (misconceptions.length > 0) {
        updates.misconceptions = [...s.misconceptions, ...misconceptions];
      }

      if (problemSolved && !s.problemSolved) {
        updates.problemSolved = true;
        // Move to 'solved' phase — Header will show "End Session" + solved banner
        updates.phase = 'solved';
      }

      return updates;
    });
  },

  clearVizTriggers: () => set({ vizTriggers: [] }),

  /* ── Grounding actions ───────────────────────────────────── */

  setGrounding: (grounding) => set({ grounding }),

  /* ── Hint actions ─────────────────────────────────────────── */

  escalateHint: (hintContent) =>
    set((s) => {
      const nextIndex = Math.min(s.hintLevelIndex + 1, HINT_LEVELS.length - 1);
      const level = HINT_LEVELS[nextIndex];
      const signals = { ...s.signals, hintsRequested: s.signals.hintsRequested + 1 };
      const struggleIntensity = Math.min(10, signals.hintsRequested * 2);
      return {
        hintLevelIndex: nextIndex,
        hintsUsed: [
          ...s.hintsUsed,
          { level, label: HINT_LABELS[level], content: hintContent, timestamp: new Date().toISOString() },
        ],
        signals: { ...signals, struggleIntensity },
        phase: nextIndex >= 2 ? 'stuck' : s.phase,
      };
    }),

  /* ── Session phase actions ────────────────────────────────── */

  tickTimer: () => set((s) => ({ elapsedSeconds: s.elapsedSeconds + 1 })),

  /* ── Voice signal ─────────────────────────────────────────── */

  markVoiceReasoningGiven: () =>
    set((s) => ({ signals: { ...s.signals, voiceReasoningGiven: true } })),

  /* ── Reflection actions ───────────────────────────────────── */

  openReflection: () =>
    set((s) => ({
      isReflectionOpen: true,
      phase: 'reflecting',
      previousPhase: s.phase === 'reflecting' ? s.previousPhase : s.phase,
    })),

  closeReflection: () =>
    set((s) => ({
      isReflectionOpen: false,
      // Dismissed without saving → carry on where the student left off
      phase: s.phase === 'reflecting' ? s.previousPhase ?? 'solving' : s.phase,
    })),

  completeSession: () => set({ phase: 'complete' }),
}), {
  name: 'socratic_session',
  partialize: (s) => ({
    ownerId: s.ownerId,
    sessionId: s.sessionId,
    problem: s.problem,
    code: s.code,
    language: s.language,
    codeBuffers: s.codeBuffers,
    lastRun: s.lastRun,
    messages: s.messages,
    hintLevelIndex: s.hintLevelIndex,
    hintsUsed: s.hintsUsed,
    grounding: s.grounding,
    problemSolved: s.problemSolved,
    masteryEvents: s.masteryEvents,
    misconceptions: s.misconceptions,
    phase: s.phase,
    previousPhase: s.previousPhase,
    sessionStartTime: s.sessionStartTime,
    elapsedSeconds: s.elapsedSeconds,
    signals: s.signals,
  }),
  merge: (saved, current) => {
    const merged = { ...current, ...saved };
    // The reflection modal isn't persisted, so never reload into its phase
    if (merged.phase === 'reflecting') merged.phase = merged.previousPhase ?? 'solving';
    return merged;
  },
}));

// ── Keep identity in sync with auth state ─────────────────────────
// A persisted session must never be shown to a different (or signed-out) user.
useAuthStore.subscribe((authState, previous) => {
  const userId = authState.user?.id ?? null;
  const { ownerId, clearProblem } = useSessionStore.getState();

  if (userId) {
    if (ownerId && ownerId !== userId) clearProblem();
    if (ownerId !== userId) useSessionStore.setState({ ownerId: userId, studentId: userId });
  } else if (previous.user) {
    clearProblem();
    useSessionStore.setState({ ownerId: null });
  }
});


export default useSessionStore;

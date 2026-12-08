/**
 * EditorPanel.jsx
 * Monaco code editor with language selector, code execution, example tests,
 * stdin input and output console. Drafts live in the session store.
 */

import { useState, useCallback } from 'react';
import Editor from '@monaco-editor/react';
import useSessionStore from '../store/sessionStore';
import { runCode, runExampleTests } from '../api/tutor';
import styles from './EditorPanel.module.css';

/* ── Constants ────────────────────────────────────────────────── */

const LANGUAGES = [
  { value: 'python',     label: 'Python' },
  { value: 'javascript', label: 'JavaScript' },
  { value: 'java',       label: 'Java' },
  { value: 'cpp',        label: 'C++' },
];

const TESTABLE = ['python', 'javascript'];
const STATUS_ICON = { passed: '✓', failed: '✗', error: '✗', timeout: '⏱', skipped: '–' };

const MONACO_OPTIONS = {
  fontSize: 14,
  fontFamily: "'JetBrains Mono', 'Fira Code', monospace",
  fontLigatures: true,
  lineHeight: 22,
  minimap: { enabled: false },
  scrollBeyondLastLine: false,
  renderLineHighlight: 'line',
  cursorBlinking: 'smooth',
  cursorSmoothCaretAnimation: 'on',
  smoothScrolling: true,
  padding: { top: 16, bottom: 16 },
  tabSize: 4,
  wordWrap: 'on',
  overviewRulerLanes: 0,
  hideCursorInOverviewRuler: true,
  scrollbar: {
    verticalScrollbarSize: 5,
    horizontalScrollbarSize: 5,
  },
};

/** Custom dark theme definition — applied after Monaco mounts */
const SOCRATIC_THEME = {
  base: 'vs-dark',
  inherit: true,
  rules: [
    { token: 'comment',  foreground: '55596b', fontStyle: 'italic' },
    { token: 'keyword',  foreground: '8b7ff7' },
    { token: 'string',   foreground: '34d399' },
    { token: 'number',   foreground: 'fbbf24' },
    { token: 'type',     foreground: '60a5fa' },
  ],
  colors: {
    'editor.background':                  '#0d0f14',
    'editor.foreground':                  '#e8eaf0',
    'editor.lineHighlightBackground':     '#1a1e2a',
    'editor.selectionBackground':         '#6c63ff33',
    'editorLineNumber.foreground':        '#3a3f52',
    'editorLineNumber.activeForeground':  '#8b91a8',
    'editorCursor.foreground':            '#6c63ff',
    'editorIndentGuide.background1':      '#1e2333',
    'editorIndentGuide.activeBackground1':'#2a2f42',
    'editor.findMatchBackground':         '#6c63ff44',
    'editor.findMatchHighlightBackground':'#6c63ff22',
    'editorWidget.background':            '#13161e',
    'editorSuggestWidget.background':     '#13161e',
    'editorSuggestWidget.border':         '#2a2f42',
    'editorSuggestWidget.selectedBackground': '#1a1e2a',
  },
};


/* ── Sub-component: example test results ─────────────────────── */

function TestResults({ results }) {
  const { passed, total, cases, error } = results;
  return (
    <div className={styles.outputSection} aria-live="polite" aria-label="Example test results">
      <div className={styles.sectionHeader}>
        <span className={styles.sectionTitle}>Example tests</span>
        {total > 0 && (
          <span className={`${styles.exitBadge} ${passed === total ? styles.exitSuccess : styles.exitError}`}>
            {passed}/{total} passed
          </span>
        )}
      </div>
      <div className={styles.outputContent}>
        {error && <pre className={styles.stderrText}>{error}</pre>}
        {cases.map((c) => (
          <div key={c.index} className={styles.testCase}>
            <div className={c.status === 'passed' ? styles.testPassed : c.status === 'skipped' ? '' : styles.testFailed}>
              {STATUS_ICON[c.status]} Case {c.index + 1}: {c.status}
            </div>
            {c.status !== 'passed' && (
              <>
                <div>Input: {c.input}</div>
                <div>Expected: {c.expected}</div>
                {c.actual !== undefined && <div>Got: {c.actual}</div>}
                {c.error && <pre className={styles.stderrText}>{c.error}</pre>}
              </>
            )}
            {c.stdout && <pre className={styles.emptyOutput}>{c.stdout}</pre>}
          </div>
        ))}
      </div>
    </div>
  );
}

/* ── Sub-component: Input/Output console ──────────────────────── */

function IOConsole({ output, isRunning, stdin, onStdinChange }) {
  return (
    <div className={styles.ioPanel}>
      {/* Stdin input — not used by example tests */}
      {!output?.tests && (
      <div className={styles.stdinSection}>
        <div className={styles.sectionHeader}>
          <span className={styles.sectionTitle}>Input (stdin)</span>
        </div>
        <textarea
          id="input-stdin"
          className={styles.stdinTextarea}
          placeholder="Enter input here (one value per line)…"
          value={stdin}
          onChange={(e) => onStdinChange(e.target.value)}
          rows={3}
          spellCheck={false}
          aria-label="Standard input for code execution"
        />
      </div>
      )}

      {isRunning && (
        <div className={styles.outputSection}>
          <div className={styles.sectionHeader}>
            <span className={styles.sectionTitle}>Output</span>
            <span className={styles.runDot} aria-hidden="true" />
          </div>
          <pre className={styles.outputContent}>Running…</pre>
        </div>
      )}

      {!isRunning && output?.tests && <TestResults results={output.tests} />}

      {!isRunning && output && !output.tests && (
        <div className={styles.outputSection} aria-live="polite" aria-label="Code output">
          <div className={styles.sectionHeader}>
            <span className={styles.sectionTitle}>Output</span>
            <span className={`${styles.exitBadge} ${output.exit_code === 0 ? styles.exitSuccess : styles.exitError}`}>
              {output.exit_code === 0 ? '✓ exit 0' : `✗ exit ${output.exit_code}`}
            </span>
            {output.timed_out && (
              <span className={`${styles.exitBadge} ${styles.exitError}`}>⏱ timed out</span>
            )}
          </div>
          <pre className={styles.outputContent}>
            {output.stdout && <span>{output.stdout}</span>}
            {output.stderr && <span className={styles.stderrText}>{output.stdout ? '\n' : ''}{output.stderr}</span>}
            {!output.stdout && !output.stderr && <span className={styles.emptyOutput}>No output</span>}
          </pre>
        </div>
      )}
    </div>
  );
}


/** What the tutor is told about a run. Sizes match the backend's limits. */
function summariseTests(data, code) {
  const failing = data.cases.filter((c) => !['passed', 'skipped'].includes(c.status));
  return {
    passed: data.passed,
    total: data.total,
    failures: failing.slice(0, 5).map((c) => ({
      input: c.input.slice(0, 2000),
      expected: c.expected.slice(0, 2000),
      actual: (c.actual ?? c.status).slice(0, 2000),
    })),
    error: (data.error || failing.find((c) => c.error)?.error || '').slice(-4000),
    code,
  };
}


/* ── Main component ───────────────────────────────────────────── */

export default function EditorPanel() {
  const problem      = useSessionStore((s) => s.problem);
  const code         = useSessionStore((s) => s.code);
  const language     = useSessionStore((s) => s.language);
  const phase        = useSessionStore((s) => s.phase);
  const setCode      = useSessionStore((s) => s.setCode);
  const setLanguage  = useSessionStore((s) => s.setLanguage);
  const setLastRun   = useSessionStore((s) => s.setLastRun);

  const [output, setOutput]       = useState(null);   // run result, or { tests }
  const [isRunning, setIsRunning] = useState(false);
  const [stdin, setStdin]         = useState('');
  const [showIO, setShowIO]       = useState(false);

  /* Register custom theme once Monaco is ready */
  const handleEditorMount = useCallback((_editor, monaco) => {
    monaco.editor.defineTheme('socratic-dark', SOCRATIC_THEME);
    monaco.editor.setTheme('socratic-dark');
  }, []);

  const handleCodeChange = useCallback((value = '') => setCode(value), [setCode]);

  const handleLanguageChange = useCallback((e) => {
    setLanguage(e.target.value);
    setOutput(null);
  }, [setLanguage]);

  /** Shared run wrapper: progress, errors, and ignoring results for a stale problem. */
  const execute = useCallback(async (request) => {
    setShowIO(true);
    if (!code.trim()) {
      setOutput({ stdout: '', stderr: 'Write some code first.', exit_code: 1 });
      return;
    }
    setIsRunning(true);
    try {
      const { view, summary } = await request();
      if (useSessionStore.getState().problem !== problem) return;
      setOutput(view);
      setLastRun(summary);
    } catch (err) {
      setOutput({ stdout: '', stderr: err.message, exit_code: 1 });
    } finally {
      setIsRunning(false);
    }
  }, [code, problem, setLastRun]);

  const handleRun = useCallback(() => execute(async () => {
    const data = await runCode({ code, language, stdin });
    const error = data.exit_code === 0 ? '' : (data.stderr || `Exit code ${data.exit_code}`);
    return {
      view: data,
      summary: { passed: 0, total: 0, failures: [], error: error.slice(-4000), code },
    };
  }), [execute, code, language, stdin]);

  const handleTest = useCallback(() => execute(async () => {
    const data = await runExampleTests({ code, language, problem });
    return {
      view: { tests: data },
      // Nothing ran (unsupported problem) → don't tell the tutor anything
      summary: data.total ? summariseTests(data, code) : null,
    };
  }), [execute, code, language, problem]);

  /* Ctrl+Enter shortcut to run */
  const handleEditorKeyDown = useCallback((e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
      e.preventDefault();
      handleRun();
    }
  }, [handleRun]);

  const isDisabled = phase === 'idle' || phase === 'complete';

  return (
    <div className={styles.panel} onKeyDown={handleEditorKeyDown}>
      {/* Toolbar */}
      <div className={styles.toolbar}>
        <span className={styles.toolbarTitle}>Solution</span>
        <div className={styles.toolbarRight}>
          <select
            id="select-language"
            className={styles.langSelect}
            value={language}
            onChange={handleLanguageChange}
            aria-label="Programming language"
          >
            {LANGUAGES.map(({ value, label }) => (
              <option key={value} value={value}>{label}</option>
            ))}
          </select>

          <button
            id="btn-toggle-io"
            className={`${styles.ioToggle} ${showIO ? styles.ioToggleActive : ''}`}
            onClick={() => setShowIO(!showIO)}
            aria-label={showIO ? 'Hide I/O panel' : 'Show I/O panel'}
            title="Toggle Input/Output"
          >
            ⌨
          </button>

          {TESTABLE.includes(language) && problem?.examples?.length > 0 && (
            <button
              id="btn-run-tests"
              className={styles.testButton}
              onClick={handleTest}
              disabled={isRunning || isDisabled}
              title="Run your solution against the problem's examples"
            >
              ✓&nbsp; Test
            </button>
          )}

          <button
            id="btn-run-code"
            className={styles.runButton}
            onClick={handleRun}
            disabled={isRunning || isDisabled}
            aria-label="Run code (Ctrl+Enter)"
            title="Run code (Ctrl+Enter)"
          >
            {isRunning ? (
              <>
                <span className={`${styles.btnSpinner} animate-spin`} aria-hidden="true" />
                Running…
              </>
            ) : (
              <>▶&nbsp; Run</>
            )}
          </button>
        </div>
      </div>

      {/* Monaco editor */}
      <div className={styles.editorWrap}>
        {isDisabled && (
          <div className={styles.overlay}>
            <p className={styles.overlayText}>
              {phase === 'idle'
                ? 'Load a problem to start coding'
                : 'Session complete'}
            </p>
          </div>
        )}

        <Editor
          height="100%"
          language={language}
          value={code}
          onChange={handleCodeChange}
          onMount={handleEditorMount}
          options={{ ...MONACO_OPTIONS, readOnly: isDisabled }}
          loading={<EditorSkeleton />}
        />
      </div>

      {/* I/O Console */}
      {showIO && (
        <IOConsole
          output={output}
          isRunning={isRunning}
          stdin={stdin}
          onStdinChange={setStdin}
        />
      )}
    </div>
  );
}

function EditorSkeleton() {
  return (
    <div style={{ padding: '16px', display: 'flex', flexDirection: 'column', gap: '10px' }}>
      {[60, 40, 75, 35, 55].map((w, i) => (
        <div
          key={i}
          className="skeleton"
          style={{ height: 14, width: `${w}%` }}
        />
      ))}
    </div>
  );
}

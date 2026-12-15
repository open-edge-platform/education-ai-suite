// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { afterEach, describe, expect, it, vi } from 'vitest';
import reducer, {
  clearCorrectionStartRequest,
  correctionDone,
  resetFlow,
  startProcessing,
  transcriptionComplete,
  type UIState,
} from '../../src/redux/slices/uiSlice';
import { correctTranscript } from '../../src/services/api';
import { FeatureGuard } from '../../src/utils/featureGuards';
import { declaredStages } from '../../src/utils/sessionStages';
import { STAGE_RUN_AFTER } from '../../src/generated/pipeline';
import { markAppliedEdit, parseCorrectionRecord } from '../../src/utils/correctionRecord';
import en from '../../src/i18n/en.json';
import zh from '../../src/i18n/zh.json';

const processing = (): UIState => reducer(undefined, startProcessing());

describe('transcript correction in the audio pipeline', () => {
  it('holds the summary back while the transcript is corrected', () => {
    const state = reducer(processing(), transcriptionComplete({ enableSummary: true, enableCorrection: true }));
    expect(state.audioStatus).toBe('correcting');
    expect(state.shouldStartCorrection).toBe(true);
    expect(state.transcriptionDone).toBe(true);
    expect(state.shouldStartSummary).toBe(false);
    expect(state.summaryEnabled).toBe(false);
  });

  it('starts the summary once the correction settles', () => {
    let state = reducer(processing(), transcriptionComplete({ enableSummary: true, enableCorrection: true }));
    state = reducer(state, clearCorrectionStartRequest());
    state = reducer(state, correctionDone());
    expect(state.audioStatus).toBe('summarizing');
    expect(state.shouldStartSummary).toBe(true);
    expect(state.summaryEnabled).toBe(true);
    expect(state.shouldStartCorrection).toBe(false);
    expect(state.summaryAfterCorrection).toBe(false);
  });

  it('completes after the correction when the summary is off', () => {
    let state = reducer(processing(), transcriptionComplete({ enableSummary: false, enableCorrection: true }));
    state = reducer(state, correctionDone());
    expect(state.audioStatus).toBe('complete');
    expect(state.shouldStartSummary).toBe(false);
  });

  it('goes straight to the summary when correction is off', () => {
    const state = reducer(processing(), transcriptionComplete({ enableSummary: true }));
    expect(state.audioStatus).toBe('summarizing');
    expect(state.shouldStartSummary).toBe(true);
    expect(state.shouldStartCorrection).toBe(false);
  });

  it('forgets a pending correction on reset and on a new run', () => {
    const correcting = reducer(processing(), transcriptionComplete({ enableSummary: true, enableCorrection: true }));
    for (const state of [reducer(correcting, resetFlow()), reducer(correcting, startProcessing())]) {
      expect(state.shouldStartCorrection).toBe(false);
      expect(state.summaryAfterCorrection).toBe(false);
    }
  });
});

describe('declared stages', () => {
  const guard = (...ids: string[]) =>
    new FeatureGuard(ids.map((id) => ({ id, endpoints: {} }) as never));

  it('declares the correction only when the feature is enabled', () => {
    const inputs = { hasAudio: true, hasVideo: false };
    expect(declaredStages(guard('asr', 'asr_correction', 'summary'), inputs)).toEqual(['transcribe', 'correct', 'summarize']);
    expect(declaredStages(guard('asr', 'summary'), inputs)).toEqual(['transcribe', 'summarize']);
  });

  it('runs the summary after the correction', () => {
    expect(STAGE_RUN_AFTER.summarize).toContain('correct');
    expect(STAGE_RUN_AFTER.correct).toEqual(['transcribe']);
  });
});

describe('correctTranscript', () => {
  afterEach(() => vi.unstubAllGlobals());

  const respond = (status: number, body: unknown) =>
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(body), { status })));

  it('posts the session id', async () => {
    respond(200, { status: 'done' });
    expect(await correctTranscript('20261214-101500-1a2b')).toBe(true);
    const [url, init] = (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls[0];
    expect(String(url)).toMatch(/\/correct-transcript$/);
    expect(JSON.parse(init.body)).toEqual({ session_id: '20261214-101500-1a2b' });
  });

  it('reports a partial correction as usable', async () => {
    respond(200, { status: 'partial' });
    expect(await correctTranscript('s')).toBe(true);
  });

  it('never throws, whatever goes wrong', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    respond(200, { status: 'failed' });
    expect(await correctTranscript('s')).toBe(false);
    respond(500, { detail: 'Transcript correction failed' });
    expect(await correctTranscript('s')).toBe(false);
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch'); }));
    expect(await correctTranscript('s')).toBe(false);
  });
});

describe('the correction record in the history', () => {
  const record = {
    batches: 4,
    failed_batches: 1,
    elapsed_sec: 36.392,
    segments: 137,
    applied: [
      { id: 33, start: 84, wrong: '慧倾听', right: '会倾听', before: '慧倾听会合作呢。', after: '会倾听会合作呢。' },
      { id: 101, start: 219, wrong: '七同学们好师', right: '同学们好老师', before: '七同学们好师，', after: '同学们好老师，' },
    ],
    rejected: [
      { id: 9, start: 29, wrong: '你觉', right: '你觉得', reason: 'insertion' },
      { edit: { wrong: 1 }, reason: 'malformed' },
    ],
  };

  it('reads the counts and both lists', () => {
    const parsed = parseCorrectionRecord(JSON.stringify(record));
    expect(parsed.batches).toBe(4);
    expect(parsed.failedBatches).toBe(1);
    expect(parsed.segments).toBe(137);
    expect(parsed.elapsedSec).toBeCloseTo(36.392);
    expect(parsed.applied).toHaveLength(2);
    expect(parsed.rejected.map((e) => e.reason)).toEqual(['insertion', 'malformed']);
    expect(parsed.rejected[1].wrong).toBeUndefined();
  });

  it('tolerates missing lists and refuses a file that is not a record', () => {
    expect(parseCorrectionRecord('{}')).toMatchObject({ applied: [], rejected: [] });
    expect(() => parseCorrectionRecord('[]')).toThrow();
    expect(() => parseCorrectionRecord('{"applied": [')).toThrow();
  });

  it('marks the changed span at the same place in both sentences', () => {
    const [first, second] = parseCorrectionRecord(JSON.stringify(record)).applied;
    expect(markAppliedEdit(first)).toEqual({
      before: ['', '慧倾听', '会合作呢。'],
      after: ['', '会倾听', '会合作呢。'],
    });
    expect(markAppliedEdit(second)?.after).toEqual(['', '同学们好老师', '，']);
    expect(markAppliedEdit({ ...first, before: '别的句子' })).toBeNull();
    expect(markAppliedEdit({ wrong: 'a', right: 'b' })).toBeNull();
  });

  it('has a label for every reason the corrector gives', () => {
    const reasons = ['no-op', 'not-in-text', 'punctuation-only', 'too-large', 'deletion', 'insertion', 'malformed', 'out-of-batch'];
    for (const locale of [en, zh]) {
      const labels = (locale as { history: { corrections: { reasons: Record<string, string> } } }).history.corrections.reasons;
      expect(Object.keys(labels).sort()).toEqual([...reasons].sort());
    }
  });
});

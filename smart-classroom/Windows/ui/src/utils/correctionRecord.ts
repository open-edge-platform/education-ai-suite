// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/** One edit the model proposed, as raw/asr_corrections.json records it. */
export interface CorrectionEdit {
  id?: number;
  start?: number | null;
  wrong?: string;
  right?: string;
  before?: string;
  after?: string;
  reason?: string;
}

export interface CorrectionRecord {
  batches?: number;
  failedBatches?: number;
  segments?: number;
  elapsedSec?: number;
  applied: CorrectionEdit[];
  rejected: CorrectionEdit[];
}

/** The text around one changed span: `[head, changed, tail]`. */
export type MarkedText = [string, string, string];

const num = (value: unknown): number | undefined =>
  typeof value === 'number' && Number.isFinite(value) ? value : undefined;

const str = (value: unknown): string | undefined => (typeof value === 'string' ? value : undefined);

function edit(entry: unknown): CorrectionEdit | null {
  if (!entry || typeof entry !== 'object' || Array.isArray(entry)) return null;
  const e = entry as Record<string, unknown>;
  return {
    id: num(e.id),
    start: num(e.start),
    wrong: str(e.wrong),
    right: str(e.right),
    before: str(e.before),
    after: str(e.after),
    reason: str(e.reason),
  };
}

function edits(value: unknown): CorrectionEdit[] {
  if (!Array.isArray(value)) return [];
  return value.map(edit).filter((e): e is CorrectionEdit => e !== null);
}

/** raw/asr_corrections.json; throws when the file is not a correction record at all. */
export function parseCorrectionRecord(raw: string): CorrectionRecord {
  const parsed: unknown = JSON.parse(raw);
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new Error('asr_corrections.json is not an object');
  }
  const d = parsed as Record<string, unknown>;
  return {
    batches: num(d.batches),
    failedBatches: num(d.failed_batches),
    segments: num(d.segments),
    elapsedSec: num(d.elapsed_sec),
    applied: edits(d.applied),
    rejected: edits(d.rejected),
  };
}

/**
 * The applied edit's sentence before and after, each split around the span
 * that changed. The corrector replaces the first occurrence of `wrong`, so the
 * replacement sits at the same offset in `after`. Null when the record does not
 * carry enough to place it.
 */
export function markAppliedEdit(e: CorrectionEdit): { before: MarkedText; after: MarkedText } | null {
  const { before, after, wrong, right } = e;
  if (before == null || after == null || !wrong || right == null) return null;
  const at = before.indexOf(wrong);
  if (at < 0 || after.slice(at, at + right.length) !== right) return null;
  return {
    before: [before.slice(0, at), wrong, before.slice(at + wrong.length)],
    after: [after.slice(0, at), right, after.slice(at + right.length)],
  };
}

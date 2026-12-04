import { execFileSync } from 'node:child_process';
import { closeSync, fstatSync, fsyncSync, lstatSync, openSync, readSync, writeFileSync } from 'node:fs';
import { constants } from 'node:fs';
import { basename, dirname, isAbsolute, normalize } from 'node:path';

export const DISPATCH_CLOCK_ID = 'devtools.macos.dispatch-time.uptime-ns/v1';
export const DEFAULT_CALLER_CLOCK_ID = 'studio-control.cua-performance-ms/dispatch-bridge-v1';
const MAX_ACTIVE_CHECKPOINT_AGE_MS = 500;
const MIN_CLICK_SAFETY_MARGIN_MS = 10;
const PENDING_ACK_FORMAT = 'codex-devtools-live-transport-pending-ack-v1';
const MAX_WAIT_MS = 240_000;
const MAX_CHECKPOINT_BYTES = 65_536;

function checkedReceiptPath(path) {
  if (typeof path !== 'string' || !isAbsolute(path) || normalize(path) !== path ||
      basename(path) === '.' || dirname(path) === path) {
    throw new TypeError('active checkpoint path must be absolute and normalized');
  }
}

export function readCheckpointDescriptorBounded(descriptor) {
  const bytes = Buffer.allocUnsafe(MAX_CHECKPOINT_BYTES + 1);
  let length = 0;
  while (length < bytes.length) {
    const count = readSync(descriptor, bytes, length, bytes.length - length, null);
    if (count === 0) break;
    length += count;
  }
  if (length > MAX_CHECKPOINT_BYTES) {
    throw new Error('checkpoint exceeds maximum size while it was read');
  }
  return bytes.subarray(0, length);
}

function stableOwnedJson(path) {
  let descriptor;
  let before;
  let after;
  let raw;
  try {
    descriptor = openSync(path, constants.O_RDONLY | constants.O_NOFOLLOW);
    before = fstatSync(descriptor);
    if (!before.isFile() || before.nlink !== 1 ||
        typeof process.getuid !== 'function' || before.uid !== process.getuid() ||
        (before.mode & 0o077) !== 0 || before.size > MAX_CHECKPOINT_BYTES) {
      throw new Error('checkpoint file ownership, identity or mode is unsafe');
    }
    const bytes = readCheckpointDescriptorBounded(descriptor);
    raw = bytes.toString('utf8');
    after = fstatSync(descriptor);
    const pathAfter = lstatSync(path);
    if (pathAfter.isSymbolicLink() || !pathAfter.isFile() || pathAfter.nlink !== 1 ||
        before.dev !== after.dev || before.ino !== after.ino ||
        before.dev !== pathAfter.dev || before.ino !== pathAfter.ino ||
        before.size !== after.size || before.size !== bytes.length ||
        after.size !== pathAfter.size || before.mtimeMs !== after.mtimeMs ||
        after.mtimeMs !== pathAfter.mtimeMs || bytes.length > MAX_CHECKPOINT_BYTES) {
      throw new Error('checkpoint changed while it was read');
    }
  } finally {
    if (descriptor !== undefined) closeSync(descriptor);
  }
  let checkpoint;
  try { checkpoint = JSON.parse(raw); }
  catch { throw new Error('checkpoint JSON is malformed'); }
  return { checkpoint, identity: { dev: before.dev, ino: before.ino } };
}

export function capturePendingCheckpointIdentity(path, expectedAttemptId) {
  checkedReceiptPath(path);
  const { checkpoint, identity } = stableOwnedJson(path);
  if (checkpoint?.format !== 'codex-devtools-live-transport-receipt-v1' ||
      checkpoint?.receipt_state !== 'pending' ||
      checkpoint?.launch_ready !== true ||
      checkpoint?.clock_id !== DISPATCH_CLOCK_ID ||
      checkpoint?.attempt_id !== expectedAttemptId) {
    throw new Error('checkpoint is not the expected pending attempt');
  }
  return Object.freeze({ ...identity, attemptId: expectedAttemptId });
}

function boundedWait(timeoutMs, pollIntervalMs) {
  if (!Number.isFinite(timeoutMs) || timeoutMs < 1 || timeoutMs > MAX_WAIT_MS ||
      !Number.isFinite(pollIntervalMs) || pollIntervalMs < 1 || pollIntervalMs > 1000) {
    throw new RangeError('checkpoint waiter bounds are invalid');
  }
  return { timeoutMs, pollIntervalMs };
}

function pause(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export async function waitForPendingAndAcknowledge(path, ackPath, expectedAttemptId, {
  timeoutMs = 30_000,
  pollIntervalMs = 10,
} = {}) {
  checkedReceiptPath(path);
  checkedReceiptPath(ackPath);
  if (dirname(path) !== dirname(ackPath)) {
    throw new Error('pending receipt and acknowledgment must share one directory');
  }
  const bounds = boundedWait(timeoutMs, pollIntervalMs);
  const started = globalThis.performance?.now?.();
  if (!Number.isFinite(started)) { throw new Error('monotonic waiter clock is unavailable'); }
  while (globalThis.performance.now() - started <= bounds.timeoutMs) {
    let record;
    try { record = stableOwnedJson(path); }
    catch (error) {
      if (error?.code !== 'ENOENT' &&
          !String(error?.message ?? error).includes('changed while it was read')) throw error;
    }
    if (record) {
      const checkpoint = record.checkpoint;
      if (checkpoint?.attempt_id !== expectedAttemptId) {
        throw new Error('pending checkpoint belongs to a different attempt');
      }
      if (checkpoint?.receipt_state !== 'pending') {
        throw new Error('pending checkpoint was replaced before caller acknowledgment');
      }
      if (checkpoint?.launch_ready === true) {
        const identity = capturePendingCheckpointIdentity(path, expectedAttemptId);
        const current = stableOwnedJson(path);
        if (current.identity.dev !== identity.dev || current.identity.ino !== identity.ino) {
          throw new Error('launch-ready pending checkpoint changed before acknowledgment');
        }
        const payload = JSON.stringify({
          format: PENDING_ACK_FORMAT,
          attempt_id: identity.attemptId,
          pending_device: identity.dev,
          pending_inode: identity.ino,
        }) + '\n';
        const fd = openSync(ackPath, 'wx', 0o600);
        try {
          writeFileSync(fd, payload, 'utf8');
          fsyncSync(fd);
        } finally {
          closeSync(fd);
        }
        return identity;
      }
    }
    await pause(Math.min(bounds.pollIntervalMs, bounds.timeoutMs));
  }
  throw new Error('timed out waiting for launch-ready pending checkpoint');
}

export function readActiveCheckpoint(path, expectedPendingIdentity) {
  checkedReceiptPath(path);
  if (!expectedPendingIdentity || !Number.isSafeInteger(expectedPendingIdentity.dev) ||
      !Number.isSafeInteger(expectedPendingIdentity.ino) ||
      typeof expectedPendingIdentity.attemptId !== 'string') {
    throw new TypeError('the observed pending checkpoint identity is required');
  }
  const { checkpoint, identity } = stableOwnedJson(path);
  if (identity.dev !== expectedPendingIdentity.dev ||
      identity.ino === expectedPendingIdentity.ino ||
      checkpoint?.attempt_id !== expectedPendingIdentity.attemptId ||
      checkpoint?.clock_id !== DISPATCH_CLOCK_ID ||
      checkpoint?.format !== 'codex-devtools-live-transport-active-v1' ||
      checkpoint?.receipt_state !== 'active') {
    throw new Error('active checkpoint does not follow the observed pending attempt');
  }
  return checkpoint;
}

export async function waitForActiveCheckpoint(path, expectedPendingIdentity, {
  timeoutMs = 30_000,
  pollIntervalMs = 10,
} = {}) {
  const bounds = boundedWait(timeoutMs, pollIntervalMs);
  const started = globalThis.performance?.now?.();
  if (!Number.isFinite(started)) { throw new Error('monotonic waiter clock is unavailable'); }
  let lastError;
  while (globalThis.performance.now() - started <= bounds.timeoutMs) {
    try { return readActiveCheckpoint(path, expectedPendingIdentity); }
    catch (error) { lastError = error; }
    await pause(Math.min(bounds.pollIntervalMs, bounds.timeoutMs));
  }
  throw new Error(`timed out waiting for matching active checkpoint: ${String(lastError?.message ?? lastError)}`);
}

export async function waitForTerminalReceipt(path, expectedAttemptId, {
  timeoutMs = 240_000,
  pollIntervalMs = 20,
} = {}) {
  checkedReceiptPath(path);
  const bounds = boundedWait(timeoutMs, pollIntervalMs);
  const started = globalThis.performance?.now?.();
  if (!Number.isFinite(started)) { throw new Error('monotonic waiter clock is unavailable'); }
  let lastError;
  while (globalThis.performance.now() - started <= bounds.timeoutMs) {
    try {
      const { checkpoint } = stableOwnedJson(path);
      if (checkpoint?.attempt_id !== expectedAttemptId ||
          checkpoint?.clock_id !== DISPATCH_CLOCK_ID) {
        throw new Error('terminal receipt identity or clock is mismatched');
      }
      if (checkpoint?.format === 'codex-devtools-live-transport-active-v1' &&
          checkpoint?.receipt_state === 'active') {
        await pause(Math.min(bounds.pollIntervalMs, bounds.timeoutMs));
        continue;
      }
      if (checkpoint?.format !== 'codex-devtools-live-transport-receipt-v1') {
        throw new Error('terminal receipt format is mismatched');
      }
      if (['terminal_success', 'terminal_refusal', 'terminal_unknown'].includes(checkpoint.receipt_state)) {
        return checkpoint;
      }
    } catch (error) {
      lastError = error;
      if (error?.code !== 'ENOENT' && !String(error?.message ?? error).includes('changed while it was read')) {
        throw error;
      }
    }
    await pause(Math.min(bounds.pollIntervalMs, bounds.timeoutMs));
  }
  throw new Error(`timed out waiting for terminal receipt; independent Stop remains owned by E4: ${String(lastError?.message ?? 'receipt is still pending')}`);
}

function validSample(sample) {
  const uptime = typeof sample?.uptime_ns === 'string' && /^\d+$/.test(sample.uptime_ns)
    ? BigInt(sample.uptime_ns) : null;
  return sample && sample.clock_id === DISPATCH_CLOCK_ID &&
    uptime !== null && uptime > 0n &&
    Number.isFinite(sample.performance_before_ms) &&
    Number.isFinite(sample.performance_after_ms) &&
    sample.performance_after_ms >= sample.performance_before_ms;
}

export function sampleDispatchClock(probePath, {
  performance = globalThis.performance,
  runProbe = (path) => execFileSync(path, [], { encoding: 'utf8', timeout: 2000 }),
  maxProbeBracketMs = 250,
} = {}) {
  if (typeof probePath !== 'string' || !probePath.startsWith('/') ||
      typeof performance?.now !== 'function') {
    throw new TypeError('absolute clock probe path and performance.now are required');
  }
  const before = performance.now();
  const output = runProbe(probePath);
  const after = performance.now();
  let native;
  try { native = JSON.parse(String(output)); }
  catch { throw new Error('clock probe returned malformed JSON'); }
  const sample = {
    ...native,
    performance_before_ms: before,
    performance_after_ms: after,
  };
  if (!validSample(sample)) { throw new Error('clock probe identity or timestamp is invalid'); }
  if (!Number.isFinite(maxProbeBracketMs) || maxProbeBracketMs <= 0 ||
      after - before > maxProbeBracketMs) {
    throw new Error('cross-process clock probe bracket exceeds the bound');
  }
  return sample;
}

function offsetEstimate(samples) {
  if (!Array.isArray(samples) || samples.length < 3 || !samples.every(validSample)) {
    throw new Error('at least three valid clock samples are required');
  }
  const estimates = samples.map((sample) => {
    const before = sample.performance_before_ms;
    const after = sample.performance_after_ms;
    const sourceMs = Number(BigInt(sample.uptime_ns)) / 1e6;
    return {
      lower_offset_ms: sourceMs - after,
      upper_offset_ms: sourceMs - before,
      span_ms: after - before,
    };
  });
  const lower = Math.max(...estimates.map((row) => row.lower_offset_ms));
  const upper = Math.min(...estimates.map((row) => row.upper_offset_ms));
  if (upper < lower) {
    throw new Error('cross-process clock sample intervals do not overlap');
  }
  return {
    offset_ms: (lower + upper) / 2,
    uncertainty_ms: (upper - lower) / 2 + 0.001 +
      Number.EPSILON * Number(BigInt(samples[0].uptime_ns)) / 2e6,
    sample_count: samples.length,
    offset_interval_ms: [lower, upper],
    widest_bracket_ms: Math.max(...estimates.map((row) => row.span_ms)),
  };
}

export function buildProvisionalDispatchClockMap(beforeSamples, {
  clockId = DEFAULT_CALLER_CLOCK_ID,
  maxSampleUncertaintyMs = 5,
} = {}) {
  if (typeof clockId !== 'string' || !clockId ||
      !Number.isFinite(maxSampleUncertaintyMs) || maxSampleUncertaintyMs <= 0) {
    throw new TypeError('clock identity and positive uncertainty bound are required');
  }
  const before = offsetEstimate(beforeSamples);
  if (before.uncertainty_ms > maxSampleUncertaintyMs) {
    throw new Error('provisional clock map uncertainty exceeds the bound');
  }
  return {
    source_clock_id: DISPATCH_CLOCK_ID,
    clock_id: clockId,
    offset_ms: before.offset_ms,
    uncertainty_ms: before.uncertainty_ms,
    measured_before: before,
    measured_after: null,
    provisional: true,
    max_sample_uncertainty_ms: maxSampleUncertaintyMs,
  };
}

export function buildDispatchClockMap(beforeSamples, afterSamples, {
  clockId = DEFAULT_CALLER_CLOCK_ID,
  maxSampleUncertaintyMs = 5,
  maxOffsetDriftMs = 2,
} = {}) {
  if (typeof clockId !== 'string' || !clockId ||
      !Number.isFinite(maxSampleUncertaintyMs) || maxSampleUncertaintyMs <= 0 ||
      !Number.isFinite(maxOffsetDriftMs) || maxOffsetDriftMs < 0) {
    throw new TypeError('clock identity and positive uncertainty bounds are required');
  }
  const provisional = buildProvisionalDispatchClockMap(beforeSamples, {
    clockId,
    maxSampleUncertaintyMs,
  });
  const before = provisional.measured_before;
  const after = offsetEstimate(afterSamples);
  if (after.uncertainty_ms > maxSampleUncertaintyMs) {
    throw new Error('cross-process clock sample uncertainty exceeds the bound');
  }
  const drift = Math.abs(after.offset_ms - before.offset_ms);
  if (drift > maxOffsetDriftMs ||
      Math.max(before.offset_interval_ms[0], after.offset_interval_ms[0]) >
      Math.min(before.offset_interval_ms[1], after.offset_interval_ms[1])) {
    throw new Error('cross-process clock offset drift exceeds the bound');
  }
  return {
    source_clock_id: DISPATCH_CLOCK_ID,
    clock_id: clockId,
    offset_ms: (before.offset_ms + after.offset_ms) / 2,
    uncertainty_ms: Math.max(before.uncertainty_ms, after.uncertainty_ms) + drift / 2,
    measured_before: before,
    measured_after: after,
    max_sample_uncertainty_ms: maxSampleUncertaintyMs,
    max_offset_drift_ms: maxOffsetDriftMs,
    provisional: false,
  };
}

export function adaptE4ActiveCheckpoint(checkpoint, clockMap, {
  expectedAttemptId,
  expectedPid,
  expectedBundleId,
  expectedSetUrl,
  expectedSetSha256,
  expectedProcessGeneration,
  expectedLaunchDateEpochMs,
  nowMs = globalThis.performance?.now?.(),
  maxCheckpointAgeMs = MAX_ACTIVE_CHECKPOINT_AGE_MS,
  clickSafetyMarginMs = MIN_CLICK_SAFETY_MARGIN_MS,
} = {}) {
  const timestamp = (key) => typeof checkpoint?.[key] === 'string' &&
    /^\d+$/.test(checkpoint[key]) ? BigInt(checkpoint[key]) : null;
  const pressed = timestamp('play_started_at_monotonic_ns_decimal');
  const playObserved = timestamp('play_on_observed_monotonic_ns_decimal');
  const published = timestamp('published_at_monotonic_ns_decimal');
  const stopDeadline = timestamp('stop_deadline_monotonic_ns_decimal');
  const expires = timestamp('expires_at_monotonic_ns_decimal');
  const map = (ns) => Number(ns) / 1e6 - clockMap.offset_ms;
  const mappedPublished = published === null ? NaN : map(published);
  const mappedDeadline = stopDeadline === null ? NaN : map(stopDeadline);
  const mappedExpires = expires === null ? NaN : map(expires);
  const target = checkpoint?.target;
  const maxPlaySeconds = checkpoint?.maximum_play_seconds;
  const ackSeconds = checkpoint?.stop_ack_allowance_seconds;
  if (checkpoint?.format !== 'codex-devtools-live-transport-active-v1' ||
      checkpoint?.receipt_state !== 'active' || checkpoint?.status !== 'playing' ||
      checkpoint?.clock_id !== DISPATCH_CLOCK_ID ||
      clockMap?.source_clock_id !== DISPATCH_CLOCK_ID ||
      clockMap?.provisional !== true ||
      typeof clockMap.clock_id !== 'string' || !clockMap.clock_id ||
      !Number.isFinite(clockMap.offset_ms) || !Number.isFinite(clockMap.uncertainty_ms) ||
      clockMap.uncertainty_ms < 0 || checkpoint.attempt_id !== expectedAttemptId ||
      !/^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(expectedAttemptId ?? '') ||
      !target || target.pid !== expectedPid || target.bundle_identifier !== expectedBundleId ||
      !Number.isSafeInteger(expectedProcessGeneration) || expectedProcessGeneration <= 0 ||
      target.process_generation !== expectedProcessGeneration ||
      !Number.isSafeInteger(expectedLaunchDateEpochMs) || expectedLaunchDateEpochMs <= 0 ||
      target.launch_date_epoch_ms !== expectedLaunchDateEpochMs ||
      checkpoint.set_url !== expectedSetUrl || checkpoint.set_sha256 !== expectedSetSha256 ||
      !/^[0-9a-f]{64}$/.test(expectedSetSha256 ?? '') ||
      checkpoint.play_readback !== 'verified' ||
      pressed === null || playObserved === null || published === null ||
      stopDeadline === null || expires === null ||
      pressed > playObserved || playObserved > published || published >= stopDeadline ||
      !Number.isInteger(maxPlaySeconds) || maxPlaySeconds < 1 || maxPlaySeconds > 16 ||
      !Number.isInteger(ackSeconds) || ackSeconds !== 2 ||
      stopDeadline - pressed !== BigInt(maxPlaySeconds) * 1_000_000_000n ||
      expires - stopDeadline !== BigInt(ackSeconds) * 1_000_000_000n ||
      !Number.isFinite(nowMs) || !Number.isFinite(maxCheckpointAgeMs) ||
      maxCheckpointAgeMs <= 0 || maxCheckpointAgeMs > MAX_ACTIVE_CHECKPOINT_AGE_MS ||
      !Number.isFinite(clickSafetyMarginMs) ||
      clickSafetyMarginMs < MIN_CLICK_SAFETY_MARGIN_MS) {
    throw new Error('active E4 Play checkpoint is invalid or mismatched');
  }
  const age = nowMs - mappedPublished;
  const deadlineAt = mappedDeadline - clockMap.uncertainty_ms - clickSafetyMarginMs;
  if (age < -clockMap.uncertainty_ms || age > maxCheckpointAgeMs ||
      nowMs + clockMap.uncertainty_ms >= deadlineAt ||
      nowMs + clockMap.uncertainty_ms >= mappedExpires) {
    throw new Error('active E4 Play checkpoint is stale or too close to Stop');
  }
  return {
    state: 'active',
    clockId: clockMap.clock_id,
    deadlineAt,
    stopDeadlineAt: mappedDeadline,
    expiresAt: mappedExpires,
    playPressedAt: map(pressed),
    playObservedAt: map(playObserved),
    attemptId: checkpoint.attempt_id,
    setUrl: checkpoint.set_url,
    setSha256: checkpoint.set_sha256,
    processGeneration: target.process_generation,
    clockMapping: {
      offset_ms: clockMap.offset_ms,
      uncertainty_ms: clockMap.uncertainty_ms,
      provisional: true,
    },
  };
}

export function adaptE4StopReceipt(receipt, clockMap) {
  const stopDeadlineNs = receipt?.stop_deadline_monotonic_ns_decimal;
  const stopAttemptNs = receipt?.stop_attempt_at_monotonic_ns_decimal;
  const stopReadbackNs = receipt?.stop_play_readback_at_monotonic_ns_decimal;
  const decimalTimestamp = (value) => typeof value === 'string' && /^\d+$/.test(value)
    ? BigInt(value) : null;
  const deadline = decimalTimestamp(stopDeadlineNs);
  const attempt = decimalTimestamp(stopAttemptNs);
  const readback = decimalTimestamp(stopReadbackNs);
  if (receipt?.clock_id !== DISPATCH_CLOCK_ID ||
      clockMap?.source_clock_id !== DISPATCH_CLOCK_ID ||
      clockMap?.provisional !== false ||
      typeof clockMap.clock_id !== 'string' || !clockMap.clock_id ||
      !Number.isFinite(clockMap.offset_ms) ||
      !Number.isFinite(clockMap.uncertainty_ms) || clockMap.uncertainty_ms < 0 ||
      deadline === null || deadline <= 0n || attempt === null || attempt < deadline ||
      readback === null || readback < attempt ||
      receipt.stop_play_readback !== 'verified' ||
      receipt.status !== 'complete' || receipt.manual_inspection_required === true ||
      receipt.actions?.stop?.outcome !== 'known' || receipt.transport?.play !== 0) {
    throw new Error('E4 transport receipt is not a verified terminal Stop');
  }
  const map = (ns) => Number(ns) / 1e6 - clockMap.offset_ms;
  return {
    state: 'stopped',
    playReadback: 'verified',
    clockId: clockMap.clock_id,
    stopDeadlineAt: map(deadline),
    stopAttemptAt: map(attempt),
    stopReadbackAt: map(readback),
    sourceClockId: receipt.clock_id,
    clockMapping: {
      offset_ms: clockMap.offset_ms,
      uncertainty_ms: clockMap.uncertainty_ms,
    },
  };
}

import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { appendFileSync, chmodSync, closeSync, constants, fstatSync, lstatSync, mkdtempSync, openSync, readFileSync, readSync, renameSync, rmSync, symlinkSync, writeFileSync, writeSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  DISPATCH_CLOCK_ID,
  capturePendingCheckpointIdentity,
  readCheckpointDescriptorBounded,
  adaptE4StopReceipt,
  adaptE4ActiveCheckpoint,
  buildDispatchClockMap,
  buildProvisionalDispatchClockMap,
  readActiveCheckpoint,
  sampleDispatchClock,
  waitForPendingAndAcknowledge,
  waitForActiveCheckpoint,
  waitForTerminalReceipt,
} from '../codex_devtools/live_transport_guard_adapter.mjs';

const source = fileURLToPath(new URL('../codex_devtools/live_transport_clock_probe.swift', import.meta.url));
const directory = mkdtempSync(join(tmpdir(), 'devtools-clock-probe-'));
const probe = join(directory, 'dispatch-clock-probe');
try {
  const receiptPath = join(directory, 'transport.json');
  const attemptId = 'f2044274-a741-4df0-94ed-7aa6490a66ef';
  writeFileSync(receiptPath, JSON.stringify({
    format: 'codex-devtools-live-transport-receipt-v1',
    attempt_id: attemptId,
    clock_id: DISPATCH_CLOCK_ID,
    receipt_state: 'pending',
    launch_ready: true,
  }), { mode: 0o600 });
  chmodSync(receiptPath, 0o600);
  const pendingIdentity = capturePendingCheckpointIdentity(receiptPath, attemptId);
  const activePath = join(directory, 'active.json');
  writeFileSync(activePath, JSON.stringify({
    format: 'codex-devtools-live-transport-active-v1',
    attempt_id: attemptId,
    clock_id: DISPATCH_CLOCK_ID,
    receipt_state: 'active',
  }), { mode: 0o600 });
  renameSync(activePath, receiptPath);
  assert.equal(readActiveCheckpoint(receiptPath, pendingIdentity).attempt_id, attemptId);
  assert.throws(() => readActiveCheckpoint(receiptPath, {
    ...pendingIdentity,
    ino: pendingIdentity.ino + 1,
  }), /observed pending attempt/);
  const forgedPath = join(directory, 'forged.json');
  writeFileSync(forgedPath, JSON.stringify({
    format: 'codex-devtools-live-transport-active-v1',
    attempt_id: 'd2044274-a741-4df0-94ed-7aa6490a66ef',
    clock_id: DISPATCH_CLOCK_ID,
    receipt_state: 'active',
  }), { mode: 0o600 });
  renameSync(forgedPath, receiptPath);
  assert.throws(() => readActiveCheckpoint(receiptPath, pendingIdentity), /observed pending attempt/);
  const symlinkPath = join(directory, 'pending-symlink.json');
  symlinkSync(receiptPath, symlinkPath);
  assert.throws(() => capturePendingCheckpointIdentity(symlinkPath, attemptId), /ELOOP|symbolic link|unsafe/);

  const growingPath = join(directory, 'checkpoint-growing-during-read.json');
  writeFileSync(growingPath, '{"receipt_state":"pending"}', { mode: 0o600 });
  const growingDescriptor = openSync(growingPath, constants.O_RDONLY);
  try {
    const initial = fstatSync(growingDescriptor);
    assert.ok(initial.size < 65_536);
    appendFileSync(growingPath, 'x'.repeat(70_000));
    const sentinelDescriptor = openSync(growingPath, constants.O_WRONLY);
    try {
      writeSync(sentinelDescriptor, Buffer.from('z'), 0, 1, 65_537);
    } finally {
      closeSync(sentinelDescriptor);
    }
    assert.throws(
      () => readCheckpointDescriptorBounded(growingDescriptor),
      /exceeds maximum size while it was read/,
      'growth after the initial fstat is refused at the max+1 byte bound',
    );
    const next = Buffer.alloc(1);
    assert.equal(readSync(growingDescriptor, next, 0, 1, null), 1);
    assert.equal(next.toString(), 'z', 'the reader consumed exactly max+1 bytes');
  } finally {
    closeSync(growingDescriptor);
  }

  const pendingPath = join(directory, 'pending-live.json');
  const pendingAckPath = join(directory, 'pending-live.ack.json');
  const pendingAttemptId = 'a2044274-a741-4df0-94ed-7aa6490a66ef';
  writeFileSync(pendingPath, JSON.stringify({
    format: 'codex-devtools-live-transport-receipt-v1',
    attempt_id: pendingAttemptId,
    clock_id: DISPATCH_CLOCK_ID,
    receipt_state: 'pending',
    launch_ready: true,
  }), { mode: 0o600 });
  chmodSync(pendingPath, 0o600);
  const acknowledgedIdentity = await waitForPendingAndAcknowledge(
    pendingPath, pendingAckPath, pendingAttemptId, { timeoutMs: 100, pollIntervalMs: 2 },
  );
  assert.equal(acknowledgedIdentity.attemptId, pendingAttemptId);
  const ack = JSON.parse(readFileSync(pendingAckPath, 'utf8'));
  assert.equal(ack.pending_device, acknowledgedIdentity.dev);
  assert.equal(ack.pending_inode, acknowledgedIdentity.ino);
  const pythonAckCheck = execFileSync('python3', ['-c', [
    'import json, sys',
    'from pathlib import Path',
    'from codex_devtools.live_transport_control import _wait_for_pending_ack',
    'identity = _wait_for_pending_ack(Path(sys.argv[1]), receipt_identity=(int(sys.argv[2]), int(sys.argv[3])), attempt_id=sys.argv[4], timeout_seconds=0.1)',
    'print(json.dumps(identity))',
  ].join('; '), pendingAckPath, String(acknowledgedIdentity.dev), String(acknowledgedIdentity.ino), pendingAttemptId], {
    encoding: 'utf8',
    env: { ...process.env, PYTHONPATH: process.cwd() },
  });
  assert.deepEqual(JSON.parse(pythonAckCheck), [
    lstatSync(pendingAckPath).dev,
    lstatSync(pendingAckPath).ino,
  ], 'the independent Python launcher accepts only the Node adapter acknowledgment for the pinned inode');
  assert.throws(() => capturePendingCheckpointIdentity(pendingPath, attemptId), /expected pending attempt/);
  await assert.rejects(
    waitForPendingAndAcknowledge(pendingPath, join(directory, 'wrong.ack.json'), attemptId, {
      timeoutMs: 20, pollIntervalMs: 2,
    }),
    /different attempt/,
  );
  await assert.rejects(
    waitForActiveCheckpoint(pendingPath, acknowledgedIdentity, { timeoutMs: 20, pollIntervalMs: 2 }),
    /timed out waiting for matching active checkpoint/,
  );

  execFileSync('/usr/bin/xcrun', ['swiftc', '-O', source, '-o', probe], { timeout: 30_000 });
  const sampleWithinBound = () => {
    for (let attempt = 0; attempt < 4; attempt += 1) {
      try { return sampleDispatchClock(probe); }
      catch (error) {
        if (!String(error).includes('probe bracket exceeds the bound') || attempt === 3) throw error;
      }
    }
    throw new Error('no bounded clock sample was collected');
  };
  const sampleGroup = async () => {
    const samples = [];
    for (let round = 0; round < 3; round += 1) {
      for (let index = 0; index < 3; index += 1) {
        samples.push(sampleWithinBound());
        await new Promise((resolve) => setTimeout(resolve, 20));
      }
      try {
        buildProvisionalDispatchClockMap(samples);
        return samples;
      } catch (error) {
        if (!String(error).includes('uncertainty exceeds the bound') &&
            !String(error).includes('sample intervals do not overlap')) throw error;
      }
    }
    throw new Error('clock sample group remained above the uncertainty bound');
  };
  const before = await sampleGroup();
  const provisionalMap = buildProvisionalDispatchClockMap(before);
  const nowSourceNs = BigInt(before.at(-1).uptime_ns);
  const pressed = nowSourceNs - 100_000_000n;
  const published = nowSourceNs;
  const playObserved = published - 10_000_000n;
  const deadline = pressed + 2_000_000_000n;
  const expires = deadline + 2_000_000_000n;
  const nowMs = performance.now();
  const checkpoint = {
    format: 'codex-devtools-live-transport-active-v1',
    attempt_id: 'f2044274-a741-4df0-94ed-7aa6490a66ef',
    receipt_state: 'active',
    status: 'playing',
    clock_id: DISPATCH_CLOCK_ID,
    target: {
      pid: 58198,
      bundle_identifier: 'com.ableton.live',
      process_generation: 12345,
      launch_date_epoch_ms: 1796344160811,
    },
    set_url: 'file:///private/tmp/case.als',
    set_sha256: 'a'.repeat(64),
    play_readback: 'verified',
    play_started_at_monotonic_ns_decimal: String(pressed),
    play_on_observed_monotonic_ns_decimal: String(playObserved),
    published_at_monotonic_ns_decimal: String(published),
    stop_deadline_monotonic_ns_decimal: String(deadline),
    expires_at_monotonic_ns_decimal: String(expires),
    maximum_play_seconds: 2,
    stop_ack_allowance_seconds: 2,
  };
  const active = adaptE4ActiveCheckpoint(checkpoint, provisionalMap, {
    expectedAttemptId: checkpoint.attempt_id,
    expectedPid: 58198,
    expectedBundleId: 'com.ableton.live',
    expectedSetUrl: checkpoint.set_url,
    expectedSetSha256: checkpoint.set_sha256,
    expectedProcessGeneration: checkpoint.target.process_generation,
    expectedLaunchDateEpochMs: checkpoint.target.launch_date_epoch_ms,
    nowMs,
  });
  assert.equal(active.state, 'active');
  assert.equal(active.clockId, provisionalMap.clock_id);
  assert.ok(active.deadlineAt < active.stopDeadlineAt);
  assert.ok(Math.abs(active.stopDeadlineAt -
    (Number(deadline) / 1e6 - provisionalMap.offset_ms)) < 1e-6);
  assert.throws(() => adaptE4ActiveCheckpoint(checkpoint, provisionalMap, {
    expectedAttemptId: checkpoint.attempt_id,
    expectedPid: 58198,
    expectedBundleId: 'com.ableton.live',
    expectedSetUrl: checkpoint.set_url,
    expectedSetSha256: checkpoint.set_sha256,
    expectedProcessGeneration: checkpoint.target.process_generation,
    expectedLaunchDateEpochMs: checkpoint.target.launch_date_epoch_ms,
    nowMs: nowMs + 501,
  }), /stale or too close/);
  const pinned = {
    expectedAttemptId: checkpoint.attempt_id,
    expectedPid: 58198,
    expectedBundleId: 'com.ableton.live',
    expectedSetUrl: checkpoint.set_url,
    expectedSetSha256: checkpoint.set_sha256,
    expectedProcessGeneration: checkpoint.target.process_generation,
    expectedLaunchDateEpochMs: checkpoint.target.launch_date_epoch_ms,
    nowMs,
  };
  assert.throws(() => adaptE4ActiveCheckpoint(checkpoint, provisionalMap, {
    ...pinned,
    nowMs: nowMs + 900,
    maxCheckpointAgeMs: 60_000,
    clickSafetyMarginMs: 0,
  }), /invalid or mismatched|stale or too close/);
  assert.throws(() => adaptE4ActiveCheckpoint(checkpoint, provisionalMap, {
    ...pinned,
    nowMs: nowMs + 900,
    maxCheckpointAgeMs: 60_000,
  }), /invalid or mismatched|stale or too close/);
  assert.throws(() => adaptE4ActiveCheckpoint(checkpoint, provisionalMap, {
    ...pinned,
    maxCheckpointAgeMs: 60_000,
  }), /invalid or mismatched/);
  assert.throws(() => adaptE4ActiveCheckpoint(checkpoint, provisionalMap, {
    ...pinned,
    clickSafetyMarginMs: 0,
  }), /invalid or mismatched/);
  assert.throws(() => adaptE4ActiveCheckpoint(checkpoint, provisionalMap, {
    ...pinned,
    clickSafetyMarginMs: 9,
  }), /invalid or mismatched/);
  assert.throws(() => adaptE4ActiveCheckpoint(checkpoint, provisionalMap, {
    ...pinned,
    expectedProcessGeneration: checkpoint.target.process_generation + 1,
  }), /invalid or mismatched/);
  assert.throws(() => adaptE4ActiveCheckpoint(checkpoint, provisionalMap, {
    ...pinned,
    expectedLaunchDateEpochMs: checkpoint.target.launch_date_epoch_ms + 1,
  }), /invalid or mismatched/);
  const withoutProcessPins = { ...pinned };
  delete withoutProcessPins.expectedProcessGeneration;
  delete withoutProcessPins.expectedLaunchDateEpochMs;
  assert.throws(
    () => adaptE4ActiveCheckpoint(checkpoint, provisionalMap, withoutProcessPins),
    /invalid or mismatched/,
  );
  let after;
  let clockMap;
  for (let attempt = 0; attempt < 3 && clockMap === undefined; attempt += 1) {
    after = await sampleGroup();
    try {
      clockMap = buildDispatchClockMap(before, after, {
        maxSampleUncertaintyMs: 5,
        maxOffsetDriftMs: 2,
      });
    } catch (error) {
      if (!String(error).includes('uncertainty exceeds the bound') &&
          !String(error).includes('intervals do not overlap') &&
          !String(error).includes('offset drift exceeds the bound')) throw error;
    }
  }
  assert.ok(clockMap, 'bounded before/after probe samples must establish a clock map');
  assert.equal(clockMap.source_clock_id, DISPATCH_CLOCK_ID);
  assert.equal(clockMap.clock_id, 'studio-control.cua-performance-ms/dispatch-bridge-v1');
  assert.ok(clockMap.uncertainty_ms <= 5);
  assert.ok(clockMap.measured_before.uncertainty_ms <= 5);
  assert.ok(clockMap.measured_after.uncertainty_ms <= 5);

  const stop = adaptE4StopReceipt({
    clock_id: DISPATCH_CLOCK_ID,
    status: 'complete',
    manual_inspection_required: false,
    stop_deadline_monotonic_ns_decimal: '1999000000',
    stop_attempt_at_monotonic_ns_decimal: '2000000001',
    stop_play_readback_at_monotonic_ns_decimal: '2000001001',
    stop_play_readback: 'verified',
    actions: { stop: { outcome: 'known' } },
    transport: { play: 0 },
  }, { ...clockMap, offset_ms: 1999 });
  assert.equal(stop.state, 'stopped');
  assert.equal(stop.playReadback, 'verified');
  assert.equal(stop.clockId, clockMap.clock_id);
  assert.ok(Math.abs(stop.stopDeadlineAt - 0) < 1e-9);
  assert.ok(Math.abs(stop.stopAttemptAt - 1.000001) < 1e-9);
  assert.ok(Math.abs(stop.stopReadbackAt - 1.001001) < 1e-9);
  assert.equal(stop.sourceClockId, DISPATCH_CLOCK_ID);
  assert.throws(() => adaptE4StopReceipt({
    clock_id: DISPATCH_CLOCK_ID,
    status: 'complete',
    stop_deadline_monotonic_ns_decimal: '1',
    stop_attempt_at_monotonic_ns_decimal: '2',
    stop_play_readback_at_monotonic_ns_decimal: '3',
    stop_play_readback: 'verified',
    actions: { stop: { outcome: 'known' } },
    transport: { play: 0 },
  }, provisionalMap), /verified terminal Stop/);

  assert.throws(() => buildDispatchClockMap(before, after, { maxSampleUncertaintyMs: 0.0001 }), /uncertainty/);
  const drifted = after.map((sample) => ({
    ...sample,
    uptime_ns: String(BigInt(sample.uptime_ns) + 10_000_000n),
  }));
  assert.throws(() => buildDispatchClockMap(before, drifted, { maxOffsetDriftMs: 2 }), /drift/);
  assert.throws(() => adaptE4StopReceipt({ status: 'stopped' }, clockMap), /verified terminal Stop/);

  const terminalPath = join(directory, 'terminal.json');
  const terminalAttempt = 'b2044274-a741-4df0-94ed-7aa6490a66ef';
  await assert.rejects(
    waitForTerminalReceipt(terminalPath, terminalAttempt, { timeoutMs: 20, pollIntervalMs: 2 }),
    /timed out waiting for terminal receipt/,
  );
  writeFileSync(terminalPath, JSON.stringify({
    format: 'codex-devtools-live-transport-receipt-v1',
    attempt_id: terminalAttempt,
    clock_id: DISPATCH_CLOCK_ID,
    receipt_state: 'terminal_refusal',
    status: 'stopped',
  }), { mode: 0o600 });
  assert.equal((await waitForTerminalReceipt(terminalPath, terminalAttempt, {
    timeoutMs: 100, pollIntervalMs: 2,
  })).receipt_state, 'terminal_refusal');
  process.stdout.write(JSON.stringify({
    status: 'passed',
    cross_process_samples_per_window: before.length,
    measured_before: clockMap.measured_before,
    measured_after: clockMap.measured_after,
    uncertainty_ms: clockMap.uncertainty_ms,
    mapping: { from: DISPATCH_CLOCK_ID, to: clockMap.clock_id },
    evidence_limit: 'same host and current runtime only; no Live UI action',
  }) + '\n');
} finally {
  rmSync(directory, { recursive: true, force: true });
}

import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import {
  DISPATCH_CLOCK_ID,
  waitForActiveCheckpoint,
  waitForPendingAndAcknowledge,
  waitForTerminalReceipt,
} from '../codex_devtools/live_transport_guard_adapter.mjs';

const workerSource = String.raw`
const { lstatSync, readFileSync, renameSync, writeFileSync } = require('node:fs');
const [receiptPath, ackPath, attemptId, mode] = process.argv.slice(1);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const writeAtomic = (path, value) => {
  const temporary = path + '.next';
  writeFileSync(temporary, JSON.stringify(value) + '\n', { mode: 0o600 });
  renameSync(temporary, path);
};
(async () => {
  writeAtomic(receiptPath, {
    format: 'codex-devtools-live-transport-receipt-v1',
    attempt_id: attemptId,
    clock_id: 'devtools.macos.dispatch-time.uptime-ns/v1',
    receipt_state: 'pending',
    launch_ready: mode !== 'no-ack',
  });
  if (mode === 'wait-ack') {
    const started = Date.now();
    while (Date.now() - started < 1500) {
      try {
        const pending = lstatSync(receiptPath);
        const ack = JSON.parse(readFileSync(ackPath, 'utf8'));
        if (ack.pending_device === pending.dev && ack.pending_inode === pending.ino &&
            ack.attempt_id === attemptId) break;
      } catch {}
      await sleep(2);
    }
    const pending = lstatSync(receiptPath);
    const ack = JSON.parse(readFileSync(ackPath, 'utf8'));
    if (ack.pending_device !== pending.dev || ack.pending_inode !== pending.ino ||
        ack.attempt_id !== attemptId) throw new Error('ack did not match launch-ready inode');
  } else {
    await sleep(100);
  }
  writeAtomic(receiptPath, {
    format: 'codex-devtools-live-transport-active-v1',
    attempt_id: attemptId,
    clock_id: 'devtools.macos.dispatch-time.uptime-ns/v1',
    receipt_state: 'active',
    status: 'playing',
  });
  await sleep(30);
  writeAtomic(receiptPath, {
    format: 'codex-devtools-live-transport-receipt-v1',
    attempt_id: attemptId,
    clock_id: 'devtools.macos.dispatch-time.uptime-ns/v1',
    receipt_state: 'terminal_success',
    status: 'complete',
    actions: { stop: { outcome: 'known' } },
    transport: { play: 0 },
  });
})().catch((error) => { process.stderr.write(String(error)); process.exitCode = 1; });
`;

function launchWriter(receiptPath, ackPath, attemptId, mode) {
  return spawn(process.execPath, ['-e', workerSource, receiptPath, ackPath, attemptId, mode], {
    stdio: ['ignore', 'pipe', 'pipe'],
  });
}

function exited(child) {
  return new Promise((resolve, reject) => {
    let stderr = '';
    child.stderr.setEncoding('utf8');
    child.stderr.on('data', (chunk) => { stderr += chunk; });
    child.once('error', reject);
    child.once('close', (code) => code === 0 ? resolve() : reject(new Error(stderr || `writer exited ${code}`)));
  });
}

const directory = mkdtempSync(join(tmpdir(), 'devtools-checkpoint-waiter-'));
try {
  const attemptId = 'c2044274-a741-4df0-94ed-7aa6490a66ef';
  const receipt = join(directory, 'transport.json');
  const ack = join(directory, 'transport.ack.json');
  const writer = launchWriter(receipt, ack, attemptId, 'wait-ack');
  const pending = await waitForPendingAndAcknowledge(receipt, ack, attemptId, {
    timeoutMs: 1000,
    pollIntervalMs: 2,
  });
  const active = await waitForActiveCheckpoint(receipt, pending, {
    timeoutMs: 1000,
    pollIntervalMs: 2,
  });
  const terminal = await waitForTerminalReceipt(receipt, attemptId, {
    timeoutMs: 1000,
    pollIntervalMs: 2,
  });
  assert.equal(active.receipt_state, 'active');
  assert.equal(terminal.receipt_state, 'terminal_success');
  assert.equal(terminal.clock_id, DISPATCH_CLOCK_ID);
  await exited(writer);

  const refusedAttempt = 'd2044274-a741-4df0-94ed-7aa6490a66ef';
  const refusedReceipt = join(directory, 'refused.json');
  const refusedAck = join(directory, 'refused.ack.json');
  const noAckWriter = launchWriter(refusedReceipt, refusedAck, refusedAttempt, 'no-ack');
  await assert.rejects(
    waitForPendingAndAcknowledge(refusedReceipt, refusedAck, refusedAttempt, {
      timeoutMs: 20,
      pollIntervalMs: 2,
    }),
    /timed out waiting for launch-ready pending checkpoint/,
  );
  const independentTerminal = await waitForTerminalReceipt(refusedReceipt, refusedAttempt, {
    timeoutMs: 1000,
    pollIntervalMs: 2,
  });
  assert.equal(independentTerminal.receipt_state, 'terminal_success',
    'timing out the caller waiter does not cancel the independent simulated Stop writer');
  await exited(noAckWriter);

  process.stdout.write(JSON.stringify({
    status: 'passed',
    cross_process_positive: 'pending inode acknowledged → active → terminal',
    timeout_refusal: 'no ack; caller wait timed out while simulated independent Stop reached terminal',
    evidence_limit: 'Node file/process simulation only; no Live, CUA or native Stop',
  }) + '\n');
} finally {
  rmSync(directory, { recursive: true, force: true });
}

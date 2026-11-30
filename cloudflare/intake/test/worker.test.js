import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFile, mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';
import { Miniflare, convertV4MiniflareOptions } from 'miniflare';
const runtime = options => new Miniflare(convertV4MiniflareOptions({ cf: false, ...options }));
const intake = 'intake-test-secret-'.repeat(3), mac = 'mac-test-secret-'.repeat(3);
const migration = await readFile(new URL('../migrations/0001_jobs.sql', import.meta.url), 'utf8');
function spec(id = 'job-1', project = 'synthetic') {
  const now = Date.now();
  return { schema_version: 2, job_id: id, project_id: project,
    scheduled_date: new Date(now - 1000 + 9 * 3600000).toISOString().slice(0, 10),
    kind: 'nightly', task_id: 'task-1', task_revision: 1, task_path: 'research/tasks/task-1.json', code_commit: 'a'.repeat(40),
    not_before: new Date(now - 1000).toISOString(), deadline: new Date(now + 3600000).toISOString(), weekly: false };
}
async function setup(t, extra = {}) {
  const mf = runtime({ modules: true, scriptPath: new URL('../src/worker.js', import.meta.url).pathname,
    compatibilityDate: '2026-09-21', d1Databases: { DB: 'test-db' },
    bindings: { INTAKE_TOKEN: intake, MAC_TOKEN: mac, MAC_ID: 'local-mac', ALLOWED_PROJECTS: '["synthetic","other"]' }, ...extra });
  t.after(() => mf.dispose());
  const db = await mf.getD1Database('DB');
  // Each top-level CREATE is one statement; keep trigger bodies intact.
  await db.batch(migration.split(/(?=^CREATE )/m).filter(s => s.trim()).map(s => db.prepare(s)));
  const api = async (path, value, token = intake) => {
    const response = await mf.dispatchFetch('http://localhost/v1/' + path, {
      method: value === undefined ? 'GET' : 'POST',
      headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' },
      ...(value === undefined ? {} : { body: JSON.stringify(value) }),
    });
    return { status: response.status, ...await response.json() };
  };
  const claim = async (id = 'job-1', claim_id = randomUUID()) => api(`jobs/${id}/claim`, { claim_id, task_revision: 1 }, mac);
  const start = async (token, id = 'job-1') => api(`jobs/${id}/start`, { attempt_token: token, task_revision: 1 }, mac);
  const report = (outcome = 'COMPLETED') => ({ report_id: randomUUID(), outcome, local_attempt_id: 'local-1', evidence_sha256: 'a'.repeat(64), note: 'Synthetic local evidence' });
  return { mf, db, api, claim, start, report };
}
test('registration deduplicates and retains revision audit', async t => {
  const { api, db } = await setup(t); const s = spec();
  assert.equal((await api('jobs', s)).status, 201);
  assert.equal((await api('jobs', s)).created, false);
  assert.equal((await api('jobs', { ...s, job_id: 'collision' })).status, 409);
  assert.equal((await api('jobs/job-1/revise', { ...s, task_revision: 2, code_commit: 'b'.repeat(40) })).status, 200);
  assert.equal((await db.prepare('SELECT count(*) AS n FROM job_revisions').first()).n, 2);
  assert.equal((await api('jobs/job-1/claim', { claim_id: randomUUID(), task_revision: 1 }, mac)).error, 'stale_revision');
});
test('claim replay is safe and simultaneous starts authorize only once', async t => {
  const { api, claim, start, db } = await setup(t);
  await api('jobs', spec()); const id = randomUUID();
  const first = await claim('job-1', id), retry = await claim('job-1', id);
  assert.equal(first.status, 200); assert.equal(first.execution_authorized, false);
  assert.equal(first.attempt_token, retry.attempt_token);
  assert.equal((await claim()).status, 409);
  const starts = await Promise.all([start(first.attempt_token), start(first.attempt_token)]);
  assert.equal(starts.filter(r => r.execution_authorized === true).length, 1);
  assert.equal((await start(first.attempt_token)).status, 409);
  const row = await db.prepare('SELECT * FROM jobs').first();
  assert.notEqual(row.attempt_hash, first.attempt_token);
  const publicData = JSON.stringify(await api('jobs/job-1'));
  assert.ok(!publicData.includes(first.attempt_token)); assert.ok(!publicData.includes(row.attempt_hash));
});
test('global claim exclusion spans projects', async t => {
  const { api, claim } = await setup(t);
  await api('jobs', spec()); await api('jobs', spec('job-2', 'other'));
  const results = await Promise.all([claim(), claim('job-2')]);
  assert.equal(results.filter(r => r.status === 200).length, 1);
});
test('finish reply loss retries acknowledge identical evidence only', async t => {
  const { api, claim, start, report } = await setup(t);
  await api('jobs', spec()); const c = await claim(); await start(c.attempt_token);
  const payload = { attempt_token: c.attempt_token, report: report() };
  assert.equal((await api('jobs/job-1/finish', payload, mac)).status, 200);
  assert.equal((await api('jobs/job-1/finish', payload, mac)).recorded, true);
  assert.equal((await api('jobs/job-1/finish', { ...payload, report: report() }, mac)).status, 409);
  assert.equal((await api('jobs/job-1/heartbeat', { attempt_token: c.attempt_token, phase: 'RUNNING' }, mac)).status, 409);
});
test('expired owner is UNKNOWN and blocks new work until operator resolution', async t => {
  const { api, claim, start, db, report } = await setup(t);
  await api('jobs', spec()); await api('jobs', spec('job-2', 'other'));
  const c = await claim(); await start(c.attempt_token);
  await db.prepare('UPDATE jobs SET lease_until=0 WHERE job_id=?').bind('job-1').run();
  assert.equal((await claim('job-2')).status, 409);
  assert.equal((await api('jobs/job-1')).job.status, 'UNKNOWN');
  assert.equal((await api('jobs/job-1/finish', { attempt_token: c.attempt_token, report: report() }, mac)).status, 409);
  assert.equal((await api('jobs/job-1/resolve', { note: 'Confirmed local processes stopped and evidence reviewed' })).status, 200);
  assert.equal((await claim('job-2')).status, 200);
  assert.equal((await start(c.attempt_token)).status, 409);
});
test('cancel before start revokes permission; cancel running requires acknowledgement', async t => {
  const { api, claim, start, report } = await setup(t);
  await api('jobs', spec()); const first = await claim();
  assert.equal((await api('jobs/job-1/cancel', {})).job.status, 'CANCELLED');
  assert.equal((await start(first.attempt_token)).status, 409);
  await api('jobs', spec('job-2', 'other')); const c = await claim('job-2'); await start(c.attempt_token, 'job-2');
  assert.equal((await api('jobs/job-2/cancel', {})).job.status, 'RUNNING');
  const beat = await api('jobs/job-2/heartbeat', { attempt_token: c.attempt_token, phase: 'RUNNING' }, mac);
  assert.equal(beat.stop_requested, true);
  assert.equal((await api('jobs/job-2/finish', { attempt_token: c.attempt_token, report: report() }, mac)).status, 409);
  assert.equal((await api('jobs/job-2/finish', { attempt_token: c.attempt_token, report: report('CANCELLED') }, mac)).status, 200);
});
test('authentication, field allowlist and input limits fail closed', async t => {
  const { api } = await setup(t); const s = spec();
  assert.equal((await api('jobs', s, '')).status, 401);
  assert.equal((await api('jobs', s, mac)).status, 403);
  assert.equal((await api('jobs', { ...s, project_id: 'private' })).status, 403);
  assert.equal((await api('jobs', { ...s, repository: '/private/code' })).status, 400);
  assert.equal((await api('jobs', { ...s, task_revision: 1.5 })).status, 400);
  assert.equal((await api('jobs', { ...s, not_before: '2026-02-30T00:00:00Z' })).status, 400);
  assert.equal((await api('jobs', { ...s, objective: 'x'.repeat(17000) })).status, 413);
});
test('future and expired jobs cannot run, phase cannot regress', async t => {
  const { api, claim, start } = await setup(t);
  const old = spec(); old.not_before = '2020-01-01T00:00:00Z'; old.deadline = '2020-01-01T01:00:00Z'; old.scheduled_date = '2020-01-01';
  assert.equal((await api('jobs', old)).job.status, 'HELD'); assert.equal((await claim()).status, 409);
  await api('jobs', spec('job-2', 'other')); const c = await claim('job-2');
  assert.equal((await api('jobs/job-2/heartbeat', { attempt_token: c.attempt_token, phase: 'RUNNING' }, mac)).status, 409);
  await start(c.attempt_token, 'job-2');
  assert.equal((await api('jobs/job-2/heartbeat', { attempt_token: c.attempt_token, phase: 'REPORT_PENDING' }, mac)).status, 200);
  assert.equal((await api('jobs/job-2/heartbeat', { attempt_token: c.attempt_token, phase: 'RUNNING' }, mac)).status, 409);
});
test('persisted running state does not grant permission after runtime restart', async t => {
  const directory = await mkdtemp(join(tmpdir(), 'intake-test-')); t.after(() => rm(directory, { recursive: true, force: true }));
  const { mf, api, claim, start } = await setup(t, { resourcePersistencePath: directory });
  await api('jobs', spec()); const c = await claim(); await start(c.attempt_token); await mf.dispose();
  const next = runtime({ modules: true, scriptPath: new URL('../src/worker.js', import.meta.url).pathname,
    compatibilityDate: '2026-09-21', d1Databases: { DB: 'test-db' }, resourcePersistencePath: directory,
    bindings: { INTAKE_TOKEN: intake, MAC_TOKEN: mac, MAC_ID: 'local-mac', ALLOWED_PROJECTS: '["synthetic"]' } });
  t.after(() => next.dispose());
  const response = await next.dispatchFetch('http://localhost/v1/jobs/job-1/start', { method: 'POST', headers: { Authorization: 'Bearer ' + mac, 'Content-Type': 'application/json' }, body: JSON.stringify({ attempt_token: c.attempt_token, task_revision: 1 }) });
  assert.equal(response.status, 409);
});
test('configuration and storage failures never authorize execution', async t => {
  const { mf, api, db } = await setup(t);
  await db.prepare('DROP TABLE jobs').run();
  const failed = await api('jobs/job-1/start', { attempt_token: 'a'.repeat(64), task_revision: 1 }, mac);
  assert.equal(failed.status, 503); assert.equal(failed.execution_authorized, false);
  await mf.setOptions(convertV4MiniflareOptions({ cf: false, modules: true,
    scriptPath: new URL('../src/worker.js', import.meta.url).pathname,
    compatibilityDate: '2026-09-21', bindings: {} }));
  assert.equal((await api('jobs', spec())).error, 'not_configured');
});
test('recover reports jobs rather than trigger writes and never requeues', async t => {
  const { api, claim, db } = await setup(t);
  await api('jobs', spec()); await claim();
  await db.prepare('UPDATE jobs SET lease_until=0').run();
  assert.equal((await api('recover', {})).unknown, 1);
  assert.equal((await api('recover', {})).unknown, 0);
  assert.equal((await api('jobs?project_id=synthetic')).jobs[0].status, 'UNKNOWN');
});
test('scheduled future work cannot be claimed and claimed work cannot be revised', async t => {
  const { api, claim, db } = await setup(t); const s = spec();
  await api('jobs', s);
  await db.prepare('UPDATE jobs SET not_before=?').bind(Date.now() + 60000).run();
  assert.equal((await claim()).status, 409);
  await db.prepare('UPDATE jobs SET not_before=?').bind(Date.now() - 1000).run();
  await claim();
  assert.equal((await api('jobs/job-1/revise', { ...s, task_revision: 2 })).status, 409);
});
test('claim cannot report success before start and foreign attempts cannot mutate', async t => {
  const { api, claim, report } = await setup(t);
  await api('jobs', spec()); const c = await claim();
  assert.equal((await api('jobs/job-1/finish', { attempt_token: c.attempt_token, report: report() }, mac)).status, 409);
  assert.equal((await api('jobs/job-1/start', { attempt_token: '0'.repeat(64), task_revision: 1 }, mac)).status, 409);
  assert.equal((await api('jobs/job-1/cancel', {}, mac)).status, 403);
  assert.equal((await api('jobs/job-1/finish', { attempt_token: c.attempt_token, report: report('HELD') }, mac)).status, 200);
});

for (const cancel of [false, true]) test('Python intake CLI and Mac HTTP adapter; cancel=' + cancel, { timeout: 30000 }, async t => {
  const { spawn } = await import('node:child_process');
  const { createInterface } = await import('node:readline');
  const { mf, api } = await setup(t);
  const root = new URL('../../..', import.meta.url).pathname;
  const child = spawn(root + '/.venv/bin/python', [root + '/scripts/check_cloud_bridge.py', ...(cancel ? ['--cancel'] : [])], {
    cwd: root, env: { ...process.env, PYTHONPATH: root + '/tests', RESEARCH_OS_MAC_TOKEN: mac, RESEARCH_OS_INTAKE_TOKEN: intake }, stdio: ['pipe', 'pipe', 'pipe'],
  });
  t.after(() => child.kill());
  const done = new Promise((resolve, reject) => {
    child.on('error', reject);
    child.on('close', code => code === 0 ? resolve() : reject(new Error('Python adapter failed: ' + diagnostics)));
  });
  done.catch(() => {}); // The test may fail before awaiting child completion.
  let diagnostics = '';
  child.stderr.on('data', chunk => { diagnostics += chunk.toString(); });
  const lines = createInterface({ input: child.stdout })[Symbol.asyncIterator]();
  const first = await lines.next();
  const task = JSON.parse(first.value);
  child.stdin.end(JSON.stringify({ base_url: (await mf.ready).origin }) + '\n');
  await done;
  const last = await api('jobs/' + task.job_id);
  assert.equal(last.job.status, cancel ? 'CANCELLED' : 'COMPLETED');
  assert.equal(last.job.spec.task_revision, 2);
  if (!cancel) assert.equal(last.job.completion.outcome, 'COMPLETED');
});


test('Task text is rejected; D1 stores only Git references', async t => {
  const { api, db } = await setup(t); const s = spec();
  assert.equal((await api('jobs', {...s, objective: 'private research instruction'})).status, 400);
  assert.equal((await api('jobs', {...s, task_path: '../private.json'})).status, 400);
  assert.equal((await api('jobs', {...s, code_commit: 'main'})).status, 400);
  assert.equal((await api('jobs', {...s, schema_version: 1})).status, 400);
  assert.equal((await api('jobs', s)).status, 201);
  const row = await db.prepare('SELECT spec_json FROM jobs').first();
  assert.deepEqual(Object.keys(JSON.parse(row.spec_json)).sort(), Object.keys(s).sort());
  assert.ok(!row.spec_json.includes('private research instruction'));
  assert.equal((await api('jobs/job-1/revise', {...s, task_revision: 2, rationale: 'private'})).status, 400);
});

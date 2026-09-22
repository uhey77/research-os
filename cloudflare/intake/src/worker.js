// Version 2 intake: Git references only. No model, Docker, external delivery, or automatic reruns.
const BODY_LIMIT = 16 * 1024;
const LEASE_MS = 60_000;
const ID = /^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$/;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const TERMINAL = new Set(['COMPLETED', 'FAILED', 'CANCELLED', 'HELD', 'UNKNOWN']);
const SPEC_FIELDS = ['schema_version', 'job_id', 'project_id', 'scheduled_date', 'kind',
  'task_id', 'task_revision', 'task_path', 'code_commit',
  'not_before', 'deadline', 'weekly'];

class ApiError extends Error {
  constructor(status, code) { super(code); this.status = status; this.code = code; }
}
function fail(status, code) { throw new ApiError(status, code); }
function requireValue(ok, code = 'invalid_request') { if (!ok) fail(400, code); }
function exact(value, fields) {
  requireValue(value && typeof value === 'object' && !Array.isArray(value));
  requireValue(Object.keys(value).length === fields.length && fields.every(k => Object.hasOwn(value, k)), 'unexpected_fields');
}
function identifier(value) { requireValue(typeof value === 'string' && ID.test(value), 'invalid_id'); return value; }
function text(value, max) { requireValue(typeof value === 'string' && value.trim().length > 0 && value.length <= max, 'invalid_text'); }
function revision(value) { requireValue(Number.isSafeInteger(value) && value >= 1, 'invalid_revision'); }
function canonical(value) {
  if (Array.isArray(value)) return JSON.stringify(value.map(v => JSON.parse(canonical(v))));
  if (value && typeof value === 'object') return '{' + Object.keys(value).sort().map(k => JSON.stringify(k) + ':' + canonical(value[k])).join(',') + '}';
  return JSON.stringify(value);
}
function instant(value) {
  requireValue(typeof value === 'string' && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,3})?(Z|[+-]\d{2}:\d{2})$/.test(value), 'invalid_datetime');
  requireValue(Number(value.slice(11, 13)) < 24 && Number(value.slice(14, 16)) < 60 && Number(value.slice(17, 19)) < 60, 'invalid_datetime');
  const time = Date.parse(value);
  requireValue(Number.isFinite(time), 'invalid_datetime');
  // Date.parse normalizes February 30; reject nonexistent local calendar days.
  const calendar = value.slice(0, 10);
  requireValue(new Date(calendar + 'T00:00:00Z').toISOString().slice(0, 10) === calendar, 'invalid_datetime');
  return time;
}
function validateSpec(value, projects) {
  exact(value, SPEC_FIELDS);
  requireValue(value.schema_version === 2 && value.kind === 'nightly', 'unsupported_schema');
  for (const k of ['job_id', 'project_id', 'task_id']) identifier(value[k]);
  if (!projects.includes(value.project_id)) fail(403, 'project_not_allowed');
  revision(value.task_revision);
  requireValue(value.task_path === `research/tasks/${value.task_id}.json`, 'invalid_task_path');
  requireValue(typeof value.code_commit === 'string' && /^[0-9a-f]{40}$/.test(value.code_commit), 'invalid_commit');
  requireValue(typeof value.weekly === 'boolean', 'invalid_weekly');
  const start = instant(value.not_before), end = instant(value.deadline);
  requireValue(end > start, 'invalid_deadline');
  requireValue(value.scheduled_date === new Date(start + 9 * 3600_000).toISOString().slice(0, 10), 'invalid_scheduled_date');
  return { spec: canonical(value), start, end };
}
async function sha(value) {
  const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(value));
  return [...new Uint8Array(bytes)].map(b => b.toString(16).padStart(2, '0')).join('');
}
async function equalSecret(left, right) {
  const a = await sha(left), b = await sha(right);
  let different = 0;
  for (let i = 0; i < a.length; i++) different |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return different === 0;
}
async function authenticate(request, env) {
  if (typeof env.INTAKE_TOKEN !== 'string' || env.INTAKE_TOKEN.length < 32 ||
      typeof env.MAC_TOKEN !== 'string' || env.MAC_TOKEN.length < 32 || env.INTAKE_TOKEN === env.MAC_TOKEN ||
      !ID.test(env.MAC_ID ?? '')) fail(503, 'not_configured');
  const header = request.headers.get('Authorization') ?? '';
  if (header.length > 512 || !header.startsWith('Bearer ')) fail(401, 'unauthorized');
  const token = header.slice(7);
  const [intake, mac] = await Promise.all([equalSecret(token, env.INTAKE_TOKEN), equalSecret(token, env.MAC_TOKEN)]);
  if (!intake && !mac) fail(401, 'unauthorized');
  return intake ? 'intake' : 'mac';
}
function allow(role, expected) { if (role !== expected) fail(403, 'forbidden'); }
async function body(request) {
  if ((request.headers.get('Content-Type') ?? '').split(';')[0].trim() !== 'application/json') fail(415, 'json_required');
  if (request.headers.has('Content-Length') && Number(request.headers.get('Content-Length')) > BODY_LIMIT) fail(413, 'body_too_large');
  const reader = request.body?.getReader();
  if (!reader) fail(400, 'body_required');
  const chunks = []; let length = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      length += value.length;
      if (length > BODY_LIMIT) { await reader.cancel(); fail(413, 'body_too_large'); }
      chunks.push(value);
    }
    const bytes = new Uint8Array(length); let offset = 0;
    for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.length; }
    return JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes));
  } catch (error) {
    if (error instanceof ApiError) throw error;
    fail(400, 'invalid_json');
  } finally { reader.releaseLock(); }
}
function publicJob(row) {
  return {
    spec: JSON.parse(row.spec_json), status: row.status, owner: row.owner,
    cancel_requested: Boolean(row.cancel_requested), lease_until: row.lease_until,
    created_at: row.created_at, updated_at: row.updated_at,
    completion: row.completion_json ? JSON.parse(row.completion_json) : null,
    resolution_note: row.resolution_note,
  };
}
async function get(db, id, projects) {
  const row = await db.prepare('SELECT * FROM jobs WHERE job_id=?').bind(id).first();
  if (!row || !projects.includes(row.project_id)) fail(404, 'job_not_found');
  return row;
}
async function attemptToken(env, row, claimId) {
  // A lost claim response can be reconstructed; only a hash is stored in D1.
  const key = await crypto.subtle.importKey('raw', new TextEncoder().encode(env.MAC_TOKEN), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const signature = await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(canonical([env.MAC_ID, row.job_id, row.task_revision, claimId])));
  return [...new Uint8Array(signature)].map(v => v.toString(16).padStart(2, '0')).join('');
}
async function recover(db, now) {
  // Expiry is never a requeue operation. UNKNOWN retains the single-Mac lock.
  return db.batch([
    db.prepare("UPDATE jobs SET status='UNKNOWN', updated_at=? WHERE status IN ('CLAIMED','RUNNING','REPORT_PENDING') AND (lease_until<=? OR deadline<=?) RETURNING job_id").bind(now, now, now),
    db.prepare("UPDATE jobs SET status='HELD', updated_at=? WHERE status='PENDING' AND deadline<=? RETURNING job_id").bind(now, now),
  ]);
}
async function create(db, value, projects, now) {
  const { spec, start, end } = validateSpec(value, projects);
  const status = end <= now ? 'HELD' : 'PENDING';
  const inserted = await db.prepare(`INSERT INTO jobs(job_id,project_id,scheduled_date,kind,task_id,task_revision,spec_json,not_before,deadline,status,created_at,updated_at)
    VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING`).bind(value.job_id, value.project_id, value.scheduled_date, value.kind, value.task_id, value.task_revision, spec, start, end, status, now, now).run();
  const row = await db.prepare("SELECT * FROM jobs WHERE job_id=? OR (project_id=? AND scheduled_date=? AND kind=?)").bind(value.job_id, value.project_id, value.scheduled_date, value.kind).first();
  if (!row || row.spec_json !== spec) fail(409, 'job_or_slot_conflict');
  return { status: inserted.meta.changes > 0 ? 201 : 200, data: { job: publicJob(row), created: inserted.meta.changes > 0 } };
}
async function revise(db, row, value, projects, now) {
  const { spec, start, end } = validateSpec(value, projects);
  const old = JSON.parse(row.spec_json);
  requireValue(['job_id', 'project_id', 'scheduled_date', 'kind', 'task_id'].every(k => old[k] === value[k]), 'immutable_job_identity');
  if (spec === row.spec_json) return { job: publicJob(row), changed: false };
  requireValue(end > now, 'invalid_deadline');
  if (value.task_revision <= row.task_revision) fail(409, 'stale_revision');
  const update = await db.prepare("UPDATE jobs SET spec_json=?,task_revision=?,not_before=?,deadline=?,updated_at=? WHERE job_id=? AND status='PENDING' AND task_revision=? AND deadline>? AND cancel_requested=0")
    .bind(spec, value.task_revision, start, end, now, row.job_id, row.task_revision, now).run();
  if (update.meta.changes === 0) fail(409, 'revision_not_editable');
  return { job: publicJob(await get(db, row.job_id, projects)), changed: true };
}
async function claim(db, row, value, env, projects, now) {
  exact(value, ['claim_id', 'task_revision']);
  requireValue(typeof value.claim_id === 'string' && UUID.test(value.claim_id), 'invalid_claim_id');
  revision(value.task_revision);
  if (row.task_revision !== value.task_revision) fail(409, 'stale_revision');
  const token = await attemptToken(env, row, value.claim_id), hash = await sha(token);
  const conflict = await db.prepare('SELECT job_id FROM jobs WHERE claim_id=?').bind(value.claim_id).first();
  if (conflict && conflict.job_id !== row.job_id) fail(409, 'claim_id_conflict');
  // Conditional update performs exclusion and ownership assignment in a single statement.
  await db.prepare(`UPDATE jobs SET status='CLAIMED',claim_id=?,owner=?,attempt_hash=?,lease_until=?,updated_at=?
    WHERE job_id=? AND task_revision=? AND status='PENDING' AND cancel_requested=0 AND not_before<=? AND deadline>?
    AND NOT EXISTS(SELECT 1 FROM jobs WHERE status IN ('CLAIMED','RUNNING','REPORT_PENDING','UNKNOWN'))`)
    .bind(value.claim_id, env.MAC_ID, hash, Math.min(now + LEASE_MS, row.deadline), now, row.job_id, value.task_revision, now, now).run();
  row = await get(db, row.job_id, projects);
  if (row.status !== 'CLAIMED' || row.claim_id !== value.claim_id || row.attempt_hash !== hash || row.owner !== env.MAC_ID || row.lease_until <= now || row.deadline <= now || row.cancel_requested) fail(409, 'not_claimable');
  return { job: publicJob(row), attempt_token: token, execution_authorized: false };
}
async function owned(row, value, env) {
  requireValue(typeof value.attempt_token === 'string' && /^[a-f0-9]{64}$/.test(value.attempt_token), 'invalid_attempt_token');
  if (row.owner !== env.MAC_ID || row.attempt_hash !== await sha(value.attempt_token)) fail(409, 'stale_attempt');
}
async function start(db, row, value, env, projects, now) {
  exact(value, ['attempt_token', 'task_revision']);
  await owned(row, value, env); revision(value.task_revision);
  const changed = await db.prepare("UPDATE jobs SET status='RUNNING',updated_at=? WHERE job_id=? AND attempt_hash=? AND task_revision=? AND status='CLAIMED' AND cancel_requested=0 AND lease_until>? AND deadline>?")
    .bind(now, row.job_id, row.attempt_hash, value.task_revision, now, now).run();
  // D1 changes includes audit-trigger writes; zero alone means no transition.
  if (changed.meta.changes === 0) fail(409, 'start_not_authorized');
  row = await get(db, row.job_id, projects);
  if (row.status !== 'RUNNING' || row.cancel_requested || row.lease_until <= Date.now() || row.deadline <= Date.now()) fail(409, 'start_not_authorized');
  return { job: publicJob(row), execution_authorized: true };
}
async function heartbeat(db, row, value, env, projects, now) {
  exact(value, ['attempt_token', 'phase']); await owned(row, value, env);
  requireValue(['RUNNING', 'REPORT_PENDING'].includes(value.phase), 'invalid_phase');
  const changed = await db.prepare(`UPDATE jobs SET status=?,lease_until=MIN(deadline,?),updated_at=?
    WHERE job_id=? AND attempt_hash=? AND status IN ('CLAIMED','RUNNING','REPORT_PENDING') AND lease_until>? AND deadline>?
    AND (status<>'CLAIMED') AND (status<>'REPORT_PENDING' OR ?='REPORT_PENDING')`)
    .bind(value.phase, now + LEASE_MS, now, row.job_id, row.attempt_hash, now, now, value.phase).run();
  // D1 changes includes audit-trigger writes; zero alone means no transition.
  if (changed.meta.changes === 0) fail(409, 'ownership_expired');
  row = await get(db, row.job_id, projects);
  return { job: publicJob(row), stop_requested: Boolean(row.cancel_requested) };
}
async function finish(db, row, value, env, projects, now) {
  exact(value, ['attempt_token', 'report']); await owned(row, value, env);
  exact(value.report, ['report_id', 'outcome', 'local_attempt_id', 'evidence_sha256', 'note']);
  requireValue(typeof value.report.report_id === 'string' && UUID.test(value.report.report_id), 'invalid_report_id');
  identifier(value.report.local_attempt_id);
  requireValue(TERMINAL.has(value.report.outcome), 'invalid_outcome');
  requireValue(typeof value.report.evidence_sha256 === 'string' && /^[0-9a-f]{64}$/.test(value.report.evidence_sha256), 'invalid_evidence_hash');
  text(value.report.note, 500);
  const report = canonical(value.report);
  // Reply-loss retries only acknowledge an identical recorded report, never execute anything.
  if (row.completion_json) {
    if (row.completion_json !== report) fail(409, 'completion_conflict');
    return { job: publicJob(row), recorded: true };
  }
  await db.prepare(`UPDATE jobs SET status=?,completion_json=?,lease_until=NULL,updated_at=?
    WHERE job_id=? AND attempt_hash=? AND status IN ('CLAIMED','RUNNING','REPORT_PENDING') AND lease_until>? AND deadline>?
    AND (status<>'CLAIMED' OR ? IN ('HELD','FAILED','CANCELLED','UNKNOWN'))
    AND (cancel_requested=0 OR ? IN ('CANCELLED','FAILED','UNKNOWN'))`)
    .bind(value.report.outcome, report, now, row.job_id, row.attempt_hash, now, now, value.report.outcome, value.report.outcome).run();
  row = await get(db, row.job_id, projects);
  if (row.completion_json !== report) fail(409, 'completion_not_allowed');
  return { job: publicJob(row), recorded: true };
}
async function cancel(db, row, now, projects) {
  await db.prepare(`UPDATE jobs SET cancel_requested=1,updated_at=?,status=CASE WHEN status IN ('PENDING','CLAIMED','HELD') THEN 'CANCELLED' ELSE status END
    WHERE job_id=? AND status IN ('PENDING','CLAIMED','RUNNING','REPORT_PENDING','HELD','UNKNOWN') AND cancel_requested=0`)
    .bind(now, row.job_id).run();
  return { job: publicJob(await get(db, row.job_id, projects)) };
}
async function resolve(db, row, value, now, projects) {
  exact(value, ['note']); text(value.note, 1000);
  const changed = await db.prepare("UPDATE jobs SET status='FAILED',resolution_note=?,lease_until=NULL,updated_at=? WHERE job_id=? AND status='UNKNOWN'").bind(value.note, now, row.job_id).run();
  // D1 changes includes audit-trigger writes; zero alone means no transition.
  if (changed.meta.changes === 0) fail(409, 'not_unknown');
  return { job: publicJob(await get(db, row.job_id, projects)) };
}
function response(data, status = 200) {
  return Response.json(data, { status, headers: { 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff' } });
}
export default {
  async fetch(request, env) {
    try {
      const role = await authenticate(request, env);
      let projects;
      try { projects = JSON.parse(env.ALLOWED_PROJECTS); } catch { fail(503, 'not_configured'); }
      if (!Array.isArray(projects) || projects.some(p => typeof p !== 'string' || !ID.test(p))) fail(503, 'not_configured');
      const url = new URL(request.url);
      const db = env.DB.withSession('first-primary');
      const now = Date.now();
      if (url.pathname === '/v1/jobs' && request.method === 'POST') {
        allow(role, 'intake');
        const result = await create(db, await body(request), projects, now);
        return response(result.data, result.status);
      }
      if (url.pathname === '/v1/recover' && request.method === 'POST') {
        allow(role, 'intake'); exact(await body(request), []);
        const results = await recover(db, now);
        return response({ unknown: results[0].results.length, held: results[1].results.length });
      }
      if (url.pathname === '/v1/jobs' && request.method === 'GET') {
        const project = identifier(url.searchParams.get('project_id'));
        if (!projects.includes(project)) fail(403, 'project_not_allowed');
        const cursor = url.searchParams.get('after') ?? '';
        if (cursor) identifier(cursor);
        const { results } = await db.prepare('SELECT * FROM jobs WHERE project_id=? AND job_id>? ORDER BY job_id LIMIT 51').bind(project, cursor).all();
        return response({ jobs: results.slice(0, 50).map(publicJob), next_cursor: results.length > 50 ? results[49].job_id : null });
      }
      const match = /^\/v1\/jobs\/([A-Za-z0-9_-]+)(?:\/(revise|claim|start|heartbeat|finish|cancel|resolve))?$/.exec(url.pathname);
      if (!match) fail(404, 'route_not_found');
      const id = identifier(match[1]), action = match[2];
      if (!action && request.method === 'GET') return response({ job: publicJob(await get(db, id, projects)) });
      if (request.method !== 'POST' || !action) fail(405, 'method_not_allowed');
      allow(role, ['revise', 'cancel', 'resolve'].includes(action) ? 'intake' : 'mac');
      const value = await body(request);
      // Mutating Mac operations first fence all expired owners, including this job.
      if (role === 'mac') await recover(db, now);
      const row = await get(db, id, projects);
      let result;
      switch (action) {
        case 'revise': result = await revise(db, row, value, projects, now); break;
        case 'claim': result = await claim(db, row, value, env, projects, now); break;
        case 'start': result = await start(db, row, value, env, projects, now); break;
        case 'heartbeat': result = await heartbeat(db, row, value, env, projects, now); break;
        case 'finish': result = await finish(db, row, value, env, projects, now); break;
        case 'cancel': exact(value, []); result = await cancel(db, row, now, projects); break;
        case 'resolve': result = await resolve(db, row, value, now, projects); break;
      }
      return response(result);
    } catch (error) {
      if (error instanceof ApiError) return response({ error: error.code }, error.status);
      // Never log request bodies, auth, SQL bindings, or provider error details.
      return response({ error: 'storage_unavailable', execution_authorized: false }, 503);
    }
  },
};

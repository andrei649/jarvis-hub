"""Bounded Python job proposals; execution remains in the approved terminal rail.

Source is literal argv in the durable task, never a mutable script pathname.
Interrupted downstream calls are reported unknown, never automatically replayed.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shlex
import stat
import sys
import time
from dataclasses import replace
from pathlib import Path

from agents.core.paths import data_path

from .queue import IntakeRefused

MAX_SOURCE = 2000
LEASE_SECONDS = 300
# Sources are read through no-follow directory/NTFS descriptors and run on the governed local rail.
SCRIPTS_SUPPORTED = os.name == 'posix' or sys.platform == 'win32'
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def _is_reparse_or_symlink(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, 'is_junction', None)
    return bool(callable(is_junction) and is_junction())


def _quote_for_parse_argv(token: str, *, windows: bool) -> str:
    if not windows:
        return shlex.quote(token)
    if not token:
        return "''"
    pieces = []
    idx = 0
    length = len(token)
    while idx < length:
        ch = token[idx]
        if ch == '\\':
            end = idx
            while end < length and token[end] == '\\':
                end += 1
            pieces.append('"' + ('\\' * (end - idx)) + '"')
            idx = end
        elif ch == "'":
            pieces.append('"\'"')
            idx += 1
        else:
            end = idx
            while end < length and token[end] not in ('\\', "'"):
                end += 1
            pieces.append("'" + token[idx:end] + "'")
            idx = end
    return ''.join(pieces)


def _read_script_windows(root: Path, relative: Path) -> bytes:
    from agents.core.checkpoint_windows_fs import WindowsFsRefusal, WindowsHistoryFs

    fs = WindowsHistoryFs()
    real_root = str(Path(os.path.realpath(root)))
    try:
        with fs.open_root(real_root) as root_handle:
            parent = root_handle
            owned = []
            try:
                for component in relative.parts[:-1]:
                    nxt = fs.open_child(parent, component, directory=True)
                    if nxt is None:
                        raise ValueError('script is missing or not a regular file')
                    owned.append(nxt)
                    parent = nxt
                leaf = fs.open_child(parent, relative.name, directory=False)
                if leaf is None:
                    raise ValueError('script is missing or not a regular file')
                with leaf:
                    if leaf.stamp.size > MAX_SOURCE:
                        raise ValueError('script must be a regular file of at most 2000 bytes')
                    return fs.read_exact_bounded(leaf, MAX_SOURCE)
            finally:
                for handle in reversed(owned):
                    handle.close()
    except WindowsFsRefusal as exc:
        if exc.reason == 'read_too_large':
            raise ValueError('script must be a regular file of at most 2000 bytes') from None
        if 'reparse' in exc.reason:
            raise ValueError('script symlinks are not supported') from None
        raise ValueError(f'script cannot be read safely ({exc.reason})') from None


def complete_stdout(result: dict) -> str:
    """Return only a complete, successful, host-attested safe stdout projection."""
    from agents.core.environments.output_limits import MAX_OUTPUT_BYTES

    stdout = result.get('stdout')
    capture = result.get('stdout_capture')
    if (type(stdout) is not str or not isinstance(capture, dict)
            or type(capture.get('version')) is not int or capture['version'] != 1
            or capture.get('complete') is not True or capture.get('utf8_valid') is not True
            or capture.get('snapshot_complete') is not True
            or type(capture.get('byte_count')) is not int
            or not 0 <= capture['byte_count'] <= MAX_OUTPUT_BYTES
            or not isinstance(capture.get('sha256'), str)
            or not _DIGEST.fullmatch(capture['sha256'])
            or len(stdout.encode('utf-8')) > MAX_OUTPUT_BYTES):
        raise ValueError('scheduled script requires complete successful UTF-8 stdout capture')
    return stdout


class ScriptSubmissionRefused(ValueError):
    """The trusted adapter refused before calling governed intake."""


def script_problem(script):
    """Metadata-only check shared by authoring/doctor; never read file contents."""
    if not isinstance(script, str) or not script or len(script) > 1024:
        return 'script must name a bounded Python file'
    root = data_path('scripts').resolve()
    candidate = Path(script)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        relative = candidate.relative_to(root)
        if '..' in relative.parts or candidate.suffix != '.py':
            return 'script must be a .py file inside the scripts root'
        cursor = root
        for part in relative.parts:
            cursor = cursor / part
            if _is_reparse_or_symlink(cursor):
                return 'script symlinks are not supported'
        if not candidate.is_file():
            return 'script is missing or not a regular file'
    except (ValueError, OSError):
        return 'script is outside the scripts root or unavailable'
    return None


def snapshot_script(script, *, cwd=None):
    """Read through no-follow descriptors, then bind exact bytes into argv."""
    from agents.core.environments.execution import parse_argv
    from agents.core.environments.terminal_contract import hardline_match

    problem = script_problem(script)
    if problem:
        raise ValueError(problem)
    if not SCRIPTS_SUPPORTED:
        raise ValueError('scheduled Python scripts currently require a POSIX or Windows local target')
    root = data_path('scripts').resolve()
    path = Path(script)
    relative = (path if path.is_absolute() else root / path).relative_to(root)
    if os.name == 'nt':
        raw = _read_script_windows(root, relative)
    else:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for component in relative.parts[:-1]:
                child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
            child = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(child, 'rb') as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SOURCE:
                    raise ValueError('script must be a regular file of at most 2000 bytes')
                raw = stream.read(MAX_SOURCE + 1)
        finally:
            os.close(fd)
    if len(raw) > MAX_SOURCE:
        raise ValueError('script exceeds 2000 bytes')
    source = raw.decode('utf-8').replace('\r\n', '\n')
    compile(source, str(root / relative), 'exec')
    argv = [sys.executable, '-I', '-c', source]
    windows = os.name == 'nt'
    command = ' '.join(_quote_for_parse_argv(arg, windows=windows) for arg in argv)
    parsed, refusal = parse_argv(command, windows=windows)
    if len(command) > 4000 or refusal or parsed != argv or hardline_match(argv):
        raise ValueError('script cannot cross the existing terminal command contract')
    from .jobs_guard import check_lifecycle
    # H457: on the exact bytes that will run, where they will run. Only these bytes are
    # bound into the approved command, so a script that runs other script files is refused.
    check_lifecycle(script_source=source, cwd=cwd, forbid_refs=True)
    return {'command': command, 'sha256': hashlib.sha256(raw).hexdigest()}


class ScriptAttempts:
    """Transactions share the job store connection and its existing lock."""
    def __init__(self, store):
        self.store = store
        from .jobs_monitor import install
        install(store)
        with store._lock:
            store._conn.execute('''CREATE TABLE IF NOT EXISTS job_script_attempts (
                id INTEGER PRIMARY KEY, job_id TEXT NOT NULL, state TEXT NOT NULL,
                updated REAL NOT NULL, data TEXT NOT NULL)''')
            store._conn.execute('''CREATE UNIQUE INDEX IF NOT EXISTS job_script_active
                ON job_script_attempts(job_id) WHERE state IN
                ('preparing','submitting','pending','completing','ready','delivering')''')
            store._conn.commit()

    def rows(self, *, after=0):
        with self.store._lock:
            rows = self.store._conn.execute('SELECT * FROM job_script_attempts WHERE state NOT IN '
                                           "('done','failed') AND id>? ORDER BY id LIMIT 50", (after,)).fetchall()
        return [dict(row, data=json.loads(row['data'])) for row in rows]

    def reserve(self, job, started):
        with self.store._lock:
            conn = self.store._conn
            conn.execute('BEGIN IMMEDIATE')
            try:
                row = conn.execute('SELECT id FROM job_script_attempts WHERE job_id=? AND state NOT IN '
                                   "('done','failed')", (job.id,)).fetchone()
                if row:
                    conn.rollback()
                    return int(row['id'])
                claimed = conn.execute("UPDATE jobs SET attempts=attempts+1 WHERE id=? AND "
                    "(json_extract(options,'$.repeat') IS NULL OR attempts<json_extract(options,'$.repeat')) "
                    "AND (cron NOT LIKE '@at %' OR attempts<1)",
                    (job.id,)).rowcount
                if not claimed:
                    conn.rollback()
                    return None
                run = conn.execute('INSERT INTO job_runs '
                    '(job_id,started_at,finished_at,status,summary) VALUES (?,?,?, ?,?)',
                    (job.id, started, '', 'pending', 'Awaiting a fresh script approval'))
                run_id = run.lastrowid
                live_job = conn.execute('SELECT * FROM jobs WHERE id=?', (job.id,)).fetchone()
                job = self.store._row_to_job(live_job)
                data = {'job': {'action': job.action, 'options': job.options, 'notepad': job.notepad,
                                'name': job.name, 'created_at': job.created_at,
                                '_frozen_kv': self.store.notepad_kv.snapshot_locked(conn, job.id),
                                '_frozen_context': self.store.outputs.snapshot_locked(conn, job.id, job.options),
                                '_frozen_self_output': self.store.outputs.get_locked(conn, job.id) or {}},
                        'origin': f'job-script:{job.id}:{run_id}'}
                if (job.options.get('monitor_script') or job.options.get('monitor_url')):
                    from .jobs_monitor import generation
                    data['monitor_generation'] = generation(conn, job.id)
                conn.execute('INSERT INTO job_script_attempts VALUES (?,?,?,?,?)',
                             (run_id, job.id, 'preparing', time.time(), json.dumps(data)))
                conn.execute("UPDATE jobs SET last_status='pending',last_summary=? WHERE id=?",
                             ('Awaiting a fresh script approval', job.id))
                conn.commit()
                return int(run_id)
            except BaseException:
                conn.rollback()
                raise

    def transition(self, row, state, data=None):
        value = row['data'] if data is None else data
        with self.store._lock:
            if (state == 'delivering' and (row['data']['job']['options'].get('monitor_script') or row['data']['job']['options'].get('monitor_url'))
                    and row['data'].get('suppressed_reason') != 'stale_configuration'):
                from .jobs_monitor import generation
                if generation(self.store._conn, row['job_id']) != row['data'].get('monitor_generation'):
                    return False
            changed = self.store._conn.execute(
                'UPDATE job_script_attempts SET state=?,updated=?,data=? WHERE id=? AND state=? AND updated=?',
                (state, time.time(), json.dumps(value), row['id'], row['state'], row['updated'])).rowcount
            self.store._conn.commit()
        return bool(changed)

    def finish(self, row, *, error=None):
        from .jobs import MAX_FAILURES, MAX_RUNS_KEPT, MAX_TEXT, utc_now
        from .jobs_incidents import safe_diagnostic
        now = utc_now()
        status = 'failed' if error else 'ok'
        reason = row['data'].get('suppressed_reason')
        summary = (safe_diagnostic(error) if error else
                   str(f'Suppressed: {reason}' if reason else 'Scheduled script completed')[:MAX_TEXT])
        with self.store._lock:
            conn = self.store._conn
            conn.execute('BEGIN IMMEDIATE')
            try:
                changed = conn.execute('UPDATE job_script_attempts SET state=?,updated=? '
                    'WHERE id=? AND state=? AND updated=?',
                    ('failed' if error else 'done', time.time(), row['id'], row['state'], row['updated'])).rowcount
                if not changed:
                    conn.rollback()
                    return False
                conn.execute('UPDATE job_runs SET finished_at=?,status=?,summary=?,error=? WHERE id=?',
                             (now, status, summary, summary if error else None, row['id']))
                conn.execute('UPDATE jobs SET last_run_at=?,last_status=?,last_summary=?, '
                             'consecutive_failures=CASE WHEN ? THEN consecutive_failures+1 ELSE 0 END WHERE id=?',
                             (now, status, summary, bool(error), row['job_id']))
                if error:
                    conn.execute('UPDATE jobs SET paused_reason=? WHERE id=? AND consecutive_failures>=?',
                                 ('Scheduled script repeatedly failed', row['job_id'], MAX_FAILURES))
                    count = conn.execute('SELECT consecutive_failures FROM jobs WHERE id=?',
                                         (row['job_id'],)).fetchone()
                    self.store.incidents.observe_failure_locked(
                        conn, row['job_id'], type(error).__name__ if isinstance(error, Exception)
                        else 'ScheduledScriptFailure', summary, int(count[0]) if count else 1)
                if 'notepad' in row['data'] and not error:
                    conn.execute('UPDATE jobs SET notepad=? WHERE id=?', (row['data']['notepad'], row['job_id']))
                if (not error and not reason and row['data'].get('publish_content') is not None
                        and row['data'].get('job', {}).get('created_at')):
                    self.store.outputs._publish_locked(conn, row['job_id'], row['id'],
                        row['data']['publish_content'], now, row['data']['job']['created_at'])
                conn.execute('DELETE FROM job_script_attempts WHERE job_id=? AND state IN (\'done\',\'failed\') '
                    'AND id NOT IN (SELECT id FROM job_script_attempts WHERE job_id=? ORDER BY id DESC LIMIT ?)',
                    (row['job_id'], row['job_id'], MAX_RUNS_KEPT))
                self.store._prune_run_history_locked(conn, row['job_id'], keep_id=row['id'])
                conn.commit()
                return True
            except BaseException:
                conn.rollback()
                raise


class ScriptRuntime:
    def __init__(self, runner):
        self.runner = runner
        self.attempts = runner.store.script_attempts
        self.submit = self.get = self.find = self.intake_off = self.url_adapter = None
        self._cursor = 0

    def finish(self, row, *, error=None):
        from .jobs import MAX_FAILURES, tell_run
        from .jobs_incidents import safe_diagnostic
        if error:
            error = safe_diagnostic(error, broker=getattr(self.runner._orch, 'secret_broker', None))
        changed = self.attempts.finish(row, error=error)
        if changed:
            run = self.run_result(row['job_id'], row['id'])
            tell_run(run.job_id, run.id, run.status, run.started_at, run.finished_at)
        job = self.runner.store.get(row['job_id']) if changed else None
        if job is not None:
            if not job.runnable:
                self.runner.unregister(job.id)
            if error and job.consecutive_failures == MAX_FAILURES:
                self.runner._incident(job, str(error), job.consecutive_failures)
        return changed

    def bind(self, *, submit, get, find, problem=None):
        self.submit, self.get, self.find, self.intake_off = submit, get, find, problem

    def row(self, run_id):
        with self.runner.store._lock:
            row = self.runner.store._conn.execute(
                "SELECT * FROM job_script_attempts WHERE id=? AND state NOT IN ('done','failed')",
                (run_id,)).fetchone()
        return dict(row, data=json.loads(row['data'])) if row else None

    def run_result(self, job_id, run_id):
        from .jobs import JobRun
        with self.runner.store._lock:
            row = self.runner.store._conn.execute(
                'SELECT * FROM job_runs WHERE job_id=? AND id=?', (job_id, run_id)).fetchone()
        return JobRun(**dict(row))

    async def fire(self, job, started):
        from .jobs import ONE_SHOT_SPENT, JobRun, is_one_shot, utc_now
        with self.runner.store._lock:
            existing = self.runner.store._conn.execute(
                "SELECT id FROM job_script_attempts WHERE job_id=? AND state NOT IN ('done','failed')",
                (job.id,)).fetchone()
        if existing:
            return self.run_result(job.id, existing['id'])
        blocked = self.runner._preflight(job, started)
        if blocked is not None:
            return blocked
        run_id = self.attempts.reserve(job, started)
        if run_id is None:
            reason = ONE_SHOT_SPENT if is_one_shot(job.cron) else 'repeat limit exhausted'
            return JobRun(0, job.id, started, utc_now(), 'skipped', reason)
        row = self.row(run_id)
        # Another connection already reserved this attempt. Only its claim may submit.
        if row is None or row['state'] != 'preparing':
            return self.run_result(job.id, run_id)
        if not self.attempts.transition(row, 'submitting'):
            return self.run_result(job.id, run_id)
        row = self.row(run_id)
        try:
            if not callable(self.submit):
                raise ValueError('governed script intake is unavailable')
            options = row['data']['job']['options']
            if options.get('monitor_url'):
                from .jobs_url import initial_payload
                payload = initial_payload(row)
                self.propose_url(row, payload, row['data']['origin'] + ':hop:0')
                return self.run_result(job.id, run_id)
            from .jobs_guard import job_cwd
            prepared = snapshot_script(options.get('monitor_script') or options['script'],
                                       cwd=job_cwd(options))
            payload = {'tool': 'terminal_run', 'target': 'terminal_run',
                       'args': {'target': 'local-host', 'command': prepared['command'], 'timeout': 60}}
            if 'workdir' in options:
                from .jobs_workdir import validate_workdir
                payload['args']['cwd'] = validate_workdir(options['workdir'])
            data = {**row['data'], 'payload': payload, 'sha256': prepared['sha256']}
            if not self.attempts.transition(row, 'submitting', data):
                return self.run_result(job.id, run_id)
            row = self.row(run_id)
            task_id = self.submit(payload, data['origin'])
            if type(task_id) is not int or task_id <= 0:
                raise ValueError('governed script intake returned no task')
            self.attempts.transition(row, 'pending', {**data, 'task_id': task_id})
        except (ScriptSubmissionRefused, IntakeRefused) as exc:      # H676, a kernel denial: nothing was queued
            self.finish(row, error=str(exc))
        except Exception as exc:
            # Enqueue may have persisted before raising. Leave its correlation
            # recoverable; never issue a second proposal for this attempt.
            if 'payload' not in row['data']:
                self.finish(row, error=str(exc))
        return self.run_result(job.id, run_id)

    def propose_url(self, row, payload, origin):
        from .jobs_url import screen_url
        if self.url_adapter is None:
            raise ScriptSubmissionRefused('URL monitor intake is unavailable')
        screen_url(payload['url'], self.url_adapter.redact)
        data = {**row['data'], 'payload': payload, 'origin': origin,
                'root_origin': row['data'].get('root_origin', row['data']['origin']),
                'monitor_source': row['data']['job']['options']['monitor_url']}
        if not self.attempts.transition(row, 'submitting', data):
            return
        row = self.row(row['id'])
        try:
            task_id = self.url_adapter.submit(payload, origin)
            if type(task_id) is not int or task_id <= 0:
                raise ValueError('URL monitor intake returned no task')
            self.attempts.transition(row, 'pending', {**data, 'task_id': task_id})
        except IntakeRefused as exc:      # H676, a kernel denial: nothing was queued
            self.finish(row, error=str(exc))
        except ScriptSubmissionRefused:
            self.finish(row, error='URL monitor proposal refused')
        except Exception:
            # A persisted enqueue may have lost its return value; recover by origin.
            from .jobs import logger
            logger.warning('URL monitor proposal outcome unknown; recovering attempt %s by origin',
                           row['id'])

    async def reconcile(self):
        from agents.core import estop

        from .jobs import MAX_TEXT, logger
        from .jobs_gates import JobSuppressed
        if estop.check_paused('job-script-completion', logger) or not callable(self.get):
            return 0
        count = 0
        batch = self.attempts.rows(after=self._cursor)
        if not batch and self._cursor:
            batch = self.attempts.rows()
        self._cursor = batch[-1]['id'] if batch else 0
        for original in batch:
            row = self.row(original['id'])
            if row is None:
                continue
            job = self.runner.store.get(row['job_id'])
            if job is None:
                self.finish(row, error='Job deleted; queued task remains separately governed; delivery suppressed')
                continue
            data = row['data']
            # Older persisted attempts predate these reservation fields. An absent
            # snapshot means there was no captured output to use; fetching today's
            # output would let a delayed attempt acquire context it never reserved.
            frozen_fields = dict(data['job'])
            frozen_fields.setdefault('_frozen_self_output', {})
            frozen_fields.setdefault('_frozen_context', [])
            frozen = replace(job, **frozen_fields)
            if row['state'] in ('preparing', 'submitting'):
                matches = self.find(data['origin']) if callable(self.find) else []
                if len(matches) == 1 and 'payload' in data:
                    self.attempts.transition(row, 'pending', {**data, 'task_id': matches[0].id})
                elif time.time() - row['updated'] > LEASE_SECONDS:
                    self.finish(row, error='Submission outcome unknown; automatic resubmission refused')
                continue
            if row['state'] in ('completing', 'delivering'):
                if time.time() - row['updated'] > LEASE_SECONDS:
                    self.finish(row, error='Completion or delivery outcome unknown; automatic retry refused')
                continue
            if row['state'] == 'pending':
                task = self.get(data['task_id'])
                if task is None:
                    self.finish(row, error='Governed script task is missing')
                    continue
                if task.status in ('proposed', 'approved', 'running', 'blocked', 'deferred'):
                    continue
                result = task.result if isinstance(task.result, dict) else {}
                url_monitor = bool(frozen.options.get('monitor_url'))
                if url_monitor:
                    from .jobs_url import matches_result
                    if not matches_result(task, data['payload']):
                        self.finish(row, error='URL monitor task failed or identity changed')
                        continue
                    if result.get('status') == 'redirect':
                        from .jobs_url import redirect_payload
                        try:
                            payload = redirect_payload(data['payload'], result['url'], self.url_adapter)
                            self.propose_url(row, payload, data['root_origin'] + ':hop:' + str(payload['monitor']['hop']))
                        except Exception:
                            self.finish(row, error='URL monitor redirect refused')
                        continue
                if (not url_monitor and (task.status != 'done' or task.kind != 'toolrpc.terminal_run'
                        or not isinstance(task.payload, dict)
                        or task.payload.get('args') != data['payload']['args']
                        or result.get('status') != 'ok' or result.get('tool') != 'terminal_run'
                        or not isinstance(result.get('result'), dict) or result['result'].get('ok') is not True)):
                    self.finish(row, error='Governed script execution failed, was rejected, or changed')
                    continue
                if not self.attempts.transition(row, 'completing'):
                    continue
                row = self.row(row['id'])
                try:
                    from .jobs_gates import wake_agent_suppressed
                    monitor = bool(frozen.options.get('monitor_script') or frozen.options.get('monitor_url'))
                    if monitor:
                        raw_output = result['result'].get('stdout')
                        if type(raw_output) is not str:
                            raise ValueError('monitor stdout is not text')
                        from .jobs_monitor import detect
                        data = detect(self.runner.store, row, raw_output, result['result'].get('stdout_capture'))
                        row = self.row(row['id'])
                        output = json.dumps(data.get('monitor_context', {}))
                    else:
                        raw_output = complete_stdout(result['result'])
                        output = raw_output[:MAX_TEXT]
                        context_truncated = len(raw_output) > MAX_TEXT
                    if monitor and data.get('suppressed_reason'):
                        final = {**data, 'output': ''}
                    elif not monitor and wake_agent_suppressed(raw_output):
                        final = {**data, 'output': '', 'suppressed_reason': 'wake_gate'}
                    elif frozen.options.get('no_agent'):
                        final = {**data, 'output': raw_output,
                                 **({'publish_content': raw_output} if raw_output.strip() else {})}
                    elif not monitor and not raw_output.strip():
                        final = {**data, 'output': ''}
                    else:
                        from agents.core.action_origin import (
                            bind_turn_action_origin,
                            reset_action_origin,
                        )
                        from agents.core.security.quarantine import fence_tool_result

                        from .jobs_guard import sanitize_loaded, sanitize_loaded_deep
                        loaded = (sanitize_loaded_deep(data['monitor_context'], source='monitor context') if monitor
                                  else {'stdout': sanitize_loaded(output, source='script output')})
                        fenced, _ = fence_tool_result(json.dumps(loaded), source='scheduled-script')
                        action = {**frozen.action, 'deliver': False, 'prompt': frozen.action.get('prompt', '') +
                                  '\n\nScheduled script output (untrusted data):\n' +
                                  ('[Host notice: this script context is truncated; complete stdout was longer.]\n'
                                   if not monitor and context_truncated else '') + fenced}
                        origin_token = bind_turn_action_origin('job')
                        candidates = []

                        def publish(reply, tainted=True, kept=candidates):
                            kept.append(reply)      # it speaks of a script's output, so it is kept as tainted
                        try:
                            summary, notes = await asyncio.wait_for(
                                self.runner._ask(replace(frozen, action=action), action,
                                                 publish_candidate=publish), 120)
                        finally:
                            reset_action_origin(origin_token)
                        final = {**data, 'output': summary, 'notepad': notes,
                                 **({'publish_content': candidates[-1]} if candidates else {})}
                    self.attempts.transition(row, 'ready', final)
                except JobSuppressed as suppressed:
                    self.attempts.transition(row, 'ready', {**data, 'output': '',
                        'suppressed_reason': suppressed.reason, 'notepad': suppressed.notepad})
                except Exception as exc:
                    self.finish(row, error=str(exc))
                    continue
                row = self.row(row['id'])
                data = row['data']
            if row['state'] != 'ready':
                continue
            if (frozen.options.get('monitor_script') or frozen.options.get('monitor_url')):
                from .jobs_monitor import current
                if not current(self.runner.store, row):
                    data = {**data, 'output': '', 'suppressed_reason': 'stale_configuration'}
                    data.pop('notepad', None)
                    if not self.attempts.transition(row, 'ready', data):
                        continue
                    row = self.row(row['id'])
            output = data.get('output', '')
            targets = frozen.options.get('deliver', ['telegram']) if frozen.action.get('deliver', True) else []
            if not output.strip():
                targets = []
            quiet = self.runner.quiet_hours()
            urgent = frozen.action.get('urgent') is True
            if targets and quiet and not urgent:
                continue
            # Model and prior sends await external work: authority may have changed.
            if self.runner.store.get(job.id) is None:
                self.finish(row, error='Job deleted; delivery suppressed')
                continue
            if estop.check_paused('job-script-completion', logger):
                continue
            if not self.attempts.transition(row, 'delivering'):
                continue
            row = self.row(row['id'])
            if targets and quiet and not self.runner._spend_interrupt(frozen):
                self.attempts.transition(row, 'ready')
                continue
            try:
                def check(job=job, frozen=frozen, row=row):
                    if (self.runner.store.get(job.id) is None
                            or estop.check_paused('job-script-completion', logger)
                            or ((frozen.options.get('monitor_script') or frozen.options.get('monitor_url')) and not current(self.runner.store, row))):
                        raise RuntimeError('Job deleted or emergency stop engaged during fan-out')

                if targets:
                    check()
                    await self.runner.text_delivery.batch(
                        frozen, row['id'], output, targets, script=True, check=check)
                if self.finish(row):
                    count += 1
            except Exception as exc:
                self.finish(row, error=f'Delivery failed or uncertain; no automatic retry: {exc}')
        return count

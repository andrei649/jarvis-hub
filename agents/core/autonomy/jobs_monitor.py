"""Bounded, scrubbed script snapshots with atomic pre-model detection."""
import difflib
import hashlib
import json
import re
import time

from agents.core.digest import feed_entries
from agents.core.environments.output_limits import MAX_OUTPUT_BYTES

# How much of a watched feed one run hands to the model, and how many entries a job remembers
# (entries the feed still lists are always remembered).
MAX_FEED_CONTEXT = 8000
MAX_SEEN_ENTRIES = 5000


def install(store):
    with store._lock:
        store._conn.executescript('''
        CREATE TABLE IF NOT EXISTS job_monitor_generations (job_id TEXT PRIMARY KEY, generation INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS job_monitor_baselines
            (job_id TEXT PRIMARY KEY, generation INTEGER NOT NULL, source_sha TEXT NOT NULL,
             output_sha TEXT NOT NULL, snapshot TEXT NOT NULL, scrubbed INTEGER NOT NULL, changed_at REAL NOT NULL);
        CREATE TRIGGER IF NOT EXISTS job_monitor_config_change
        AFTER UPDATE OF action,options,name,schedule_text ON jobs BEGIN
            INSERT INTO job_monitor_generations VALUES (NEW.id,1)
            ON CONFLICT(job_id) DO UPDATE SET generation=generation+1;
        END;
        CREATE TRIGGER IF NOT EXISTS job_monitor_delete AFTER DELETE ON jobs BEGIN
            DELETE FROM job_monitor_generations WHERE job_id=OLD.id;
            DELETE FROM job_monitor_baselines WHERE job_id=OLD.id;
        END;
        CREATE TABLE IF NOT EXISTS job_monitor_seen
            (job_id TEXT NOT NULL, entry TEXT NOT NULL, seen_at REAL NOT NULL, PRIMARY KEY (job_id, entry));
        CREATE TRIGGER IF NOT EXISTS job_monitor_seen_delete AFTER DELETE ON jobs BEGIN
            DELETE FROM job_monitor_seen WHERE job_id=OLD.id;
        END;
        ''')
        store._conn.commit()


def generation(conn, job_id):
    row = conn.execute('SELECT generation FROM job_monitor_generations WHERE job_id=?', (job_id,)).fetchone()
    return int(row[0]) if row else 0


def current(store, row):
    with store._lock:
        return (store._conn.execute('SELECT 1 FROM jobs WHERE id=?', (row['job_id'],)).fetchone() is not None
                and generation(store._conn, row['job_id']) == row['data'].get('monitor_generation'))


def _capture(stdout, metadata, limit=MAX_OUTPUT_BYTES):
    if (not isinstance(metadata, dict) or type(metadata.get('version')) is not int or metadata['version'] != 1
            or metadata.get('complete') is not True or metadata.get('utf8_valid') is not True
            or metadata.get('snapshot_complete') is not True):
        raise ValueError('monitor requires complete successful UTF-8 stdout capture')
    count, digest = metadata.get('byte_count'), metadata.get('sha256')
    if type(count) is not int or not 0 <= count <= limit or len(stdout.encode('utf-8')) > limit:
        raise ValueError('monitor output exceeds the complete snapshot bound')
    if not isinstance(digest, str) or not re.fullmatch('[a-f0-9]{64}', digest):
        raise ValueError('monitor capture digest is invalid')
    scrubbed = hashlib.sha256(stdout.encode('utf-8')).hexdigest() != digest
    return digest, scrubbed


def _keyed(entries):
    """Entries by what identifies them: their own id, else their link, else their text."""
    keyed = {}
    for entry in entries:
        identity = entry['id'] or entry['link'] or entry['title'] + entry['summary']
        if identity:
            keyed.setdefault(hashlib.sha256(identity.encode('utf-8')).hexdigest(), entry)
    return keyed


def _clip(text, limit):
    return text if len(text) <= limit else text[:limit - 1] + '…'


def _feed_context(conn, job_id, entries, prior, prior_entries):
    """What this run says about a watched feed, or None when it lists nothing unseen.

    Only entries this job has not seen are passed on. What does not fit stays unseen, so
    the next run reports it. The first readable feed is the baseline: all of it is seen."""
    now, listed = time.time(), _keyed(entries)
    baseline = prior_entries is None
    if baseline:  # what an earlier configuration of this job saw does not count
        conn.execute('DELETE FROM job_monitor_seen WHERE job_id=?', (job_id,))
    seen = {row[0] for row in conn.execute('SELECT entry FROM job_monitor_seen WHERE job_id=?', (job_id,))}
    remember = set()
    if not seen and prior_entries:  # a baseline stored before entries were remembered
        seen = remember = set(_keyed(prior_entries))
    fresh = [key for key in listed if key not in seen]
    shown, size = [], 0
    for key in fresh:
        entry = listed[key]
        item = {'title': _clip(entry['title'], 300), 'link': entry['link'] if len(entry['link']) <= 2048 else '',
                'date': entry['date'], 'summary': _clip(entry['summary'], 500)}
        size += len(json.dumps(item, ensure_ascii=False))
        if shown and size > MAX_FEED_CONTEXT:
            break
        shown.append(item)
    held = 0 if baseline else len(fresh) - len(shown)
    remember = remember | (listed.keys() & seen) | set(fresh[:len(fresh) - held])
    conn.executemany('INSERT INTO job_monitor_seen VALUES (?,?,?) '
                     'ON CONFLICT(job_id,entry) DO UPDATE SET seen_at=excluded.seen_at',
                     [(job_id, key, now) for key in remember])
    conn.execute('DELETE FROM job_monitor_seen WHERE job_id=? AND seen_at<? AND entry NOT IN '
                 '(SELECT entry FROM job_monitor_seen WHERE job_id=? ORDER BY seen_at DESC LIMIT ?)',
                 (job_id, now, job_id, MAX_SEEN_ENTRIES))
    if baseline:
        label = 'Monitor Baseline (first readable feed)' if prior else 'Monitor Baseline (first run)'
    elif fresh:
        label = 'NEW FEED ENTRIES'
    else:
        return None
    return {'event': label, 'entries': shown, 'entry_count': len(fresh),
            'entries_truncated': len(shown) < len(fresh), 'held_for_next_run': held}


def detect(store, row, stdout, metadata):
    """CAS the observation and baseline in one transaction, before any model await."""
    limit = MAX_OUTPUT_BYTES
    if row['data']['job']['options'].get('monitor_url'):
        from .jobs_url import MAX_BYTES
        limit = MAX_BYTES
    digest, scrubbed = _capture(stdout, metadata, limit)
    data = dict(row['data'])
    source = hashlib.sha256(json.dumps(data.get('monitor_source', data['payload'].get('args')), sort_keys=True).encode()).hexdigest()
    with store._lock:
        conn = store._conn
        conn.execute('BEGIN IMMEDIATE')
        try:
            live = conn.execute('SELECT state,updated FROM job_script_attempts WHERE id=?', (row['id'],)).fetchone()
            if not live or live['state'] != row['state'] or live['updated'] != row['updated']:
                raise ValueError('monitor attempt claim changed')
            epoch = generation(conn, row['job_id'])
            exists = conn.execute('SELECT 1 FROM jobs WHERE id=?', (row['job_id'],)).fetchone()
            if not exists or epoch != data.get('monitor_generation'):
                data['suppressed_reason'] = 'stale_configuration'
            else:
                prior = conn.execute('SELECT * FROM job_monitor_baselines WHERE job_id=?', (row['job_id'],)).fetchone()
                same_source = prior and prior['generation'] == epoch and prior['source_sha'] == source
                feed = prior_feed = None
                if data['job']['options'].get('monitor_url'):
                    feed = feed_entries(stdout)
                    prior_feed = feed_entries(prior['snapshot']) if same_source else None
                    if feed is None and prior_feed is not None:
                        # An error page is no news, and it must not replace what was seen.
                        raise ValueError('the watched address did not return a readable feed this time; '
                                         'edit the job if it no longer serves one')
                context = (_feed_context(conn, row['job_id'], feed, same_source, prior_feed)
                           if feed is not None else None)
                if context is None and (feed is not None or (same_source and prior['output_sha'] == digest)):
                    data['suppressed_reason'] = 'no_change'
                else:
                    label = 'Monitor Baseline (first run)'
                    diff = ''
                    if context is None and same_source:
                        label = 'MONITOR CHANGE DETECTED'
                        lines = difflib.unified_diff(prior['snapshot'].splitlines(keepends=True),
                            stdout.splitlines(keepends=True), fromfile='previous', tofile='current')
                        diff = ''.join(line if line.endswith('\n') else line + '\n\\ No newline at end of file\n'
                                       for line in lines)
                    if context is None:
                        context = {'event': label, 'diff': diff[:4000], 'current_output': stdout[:8000],
                                   'diff_truncated': len(diff) > 4000, 'output_truncated': len(stdout) > 8000}
                    payload = {**context,
                               'snapshot_kind': 'scrubbed' if scrubbed or (same_source and prior['scrubbed']) else 'text'}
                    data['monitor_context'] = payload
                    conn.execute('INSERT INTO job_monitor_baselines VALUES (?,?,?,?,?,?,?) '
                        'ON CONFLICT(job_id) DO UPDATE SET generation=excluded.generation,source_sha=excluded.source_sha,'
                        'output_sha=excluded.output_sha,snapshot=excluded.snapshot,scrubbed=excluded.scrubbed,changed_at=excluded.changed_at',
                        (row['job_id'], epoch, source, digest, stdout, int(scrubbed), time.time()))
            conn.execute('UPDATE job_script_attempts SET data=?,updated=? WHERE id=?',
                         (json.dumps(data), time.time(), row['id']))
            conn.commit()
            return data
        except BaseException:
            conn.rollback()
            raise

"""Optional FIT cache used by the existing collector. No separate poller."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import gzip
import hashlib
from http.client import HTTPException
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import tempfile
import urllib.error
import urllib.request
from urllib.parse import urlsplit
import zlib

from scripts import swim_fit
from scripts import swim_sections

MAX_FILE_BYTES = 32 * 1024 * 1024


class SwimFileError(Exception):
    def __init__(self, code, retry_s=900):
        super().__init__(code)
        self.code, self.retry_s = code, retry_s


class SameOriginRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urlsplit(req.full_url), urlsplit(newurl)
        if (new.scheme, new.netloc) != (old.scheme, old.netloc) or new.scheme != 'https':
            raise SwimFileError('unsafe_redirect', 86400)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def retry_seconds(value):
    try:
        delay = int(value)
    except (ValueError, TypeError):
        try:
            delay = (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            delay = 900
    return min(86400, max(60, delay))


def download_file(url, headers):
    """Return bounded original bytes, supporting raw FIT and gzip responses."""
    req = urllib.request.Request(url, headers=headers)
    try:
        opener = urllib.request.build_opener(SameOriginRedirect())
        with opener.open(req, timeout=60) as response:
            content = response.read(MAX_FILE_BYTES + 1)
        if len(content) > MAX_FILE_BYTES:
            raise SwimFileError('file_too_large', 86400)
        if content.startswith(b'\x1f\x8b'):
            with gzip.GzipFile(fileobj=io.BytesIO(content)) as compressed:
                content = compressed.read(MAX_FILE_BYTES + 1)
        if len(content) > MAX_FILE_BYTES:
            raise SwimFileError('file_too_large', 86400)
        if len(content) < 12 or content[8:12] != b'.FIT':
            raise SwimFileError('not_fit', 86400)
        return content
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code == 429:
            raise SwimFileError('rate_limited', retry_seconds(exc.headers.get('Retry-After'))) from exc
        delay = 86400 if exc.code in (401, 403, 404) else 900
        raise SwimFileError(f'http_{exc.code}', delay) from exc
    except (urllib.error.URLError, TimeoutError, HTTPException) as exc:
        raise SwimFileError('network_error') from exc
    except (gzip.BadGzipFile, EOFError, zlib.error) as exc:
        raise SwimFileError('invalid_gzip', 86400) from exc
    except OSError as exc:
        raise SwimFileError('network_error') from exc


def atomic_write(path, content):
    """Same-directory replace; interrupted writes cannot expose partial FIT/JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def paths(base, activity):
    icu_id = activity['id']
    if not isinstance(icu_id, str) or not re.fullmatch(r'i[0-9]+', icu_id):
        raise SwimFileError('invalid_activity_id', 86400)
    try:
        day = datetime.strptime(activity['start_date_local'][:10], '%Y-%m-%d').date().isoformat()
    except (KeyError, ValueError, TypeError) as exc:
        raise SwimFileError('invalid_activity_date', 86400) from exc
    aid = 10**12 + int(icu_id[1:])
    return base / 'original-files' / f'{day}_{icu_id}.fit', base / 'swim-sections' / f'{day}_{aid}.json'


def stamp(path):
    try:
        stat = path.stat()
        return [stat.st_size, stat.st_mtime_ns]
    except FileNotFoundError:
        return None


def due(base, activity, entry, now, force=False):
    if force:
        return True
    try:
        retry = swim_fit.utc(entry.get('next_retry_at'))
        if retry is not None and retry > now:
            return False
        original, sidecar = paths(base, activity)
        return not (entry.get('status') == 'ready' and entry.get('parser_version') == swim_fit.VERSION
                    and entry.get('evidence_version') == swim_sections.VERSION
                    and stamp(original) is not None and stamp(sidecar) is not None
                    and entry.get('original_stamp') == stamp(original)
                    and entry.get('sidecar_stamp') == stamp(sidecar))
    except (OSError, SwimFileError):
        return True


def decoder_available():
    return importlib.util.find_spec('fitparse') is not None


def process(base, activity, download, refresh=False):
    if not decoder_available():
        raise SwimFileError('decoder_unavailable', 3600)
    original, sidecar = paths(base, activity)
    content = None
    result = None
    if original.exists() and not refresh:
        content = original.read_bytes()
        try:
            result = swim_fit.normalize_messages(swim_fit.decode_fit(content))
        except swim_fit.SwimFitError:
            # A damaged cache is repaired through the same collector, at most once per attempt.
            content = None
    downloaded = content is None
    if downloaded:
        content = download(activity['id'])
        result = swim_fit.normalize_messages(swim_fit.decode_fit(content))
    digest = hashlib.sha256(content).hexdigest()
    result['source'] = {'format': 'fit', 'sha256': digest, 'decoder': 'fitparse'}
    result['activity_id'] = 10**12 + int(activity['id'][1:])
    result['intervals_id'] = activity['id']
    result['section_evidence'] = swim_sections.summarize(result)
    payload = (json.dumps(result, ensure_ascii=False, allow_nan=False, indent=1) + '\n').encode()
    # Validate before replacing either artifact. If JSON replacement fails, retry from the FIT.
    if downloaded:
        atomic_write(original, content)
    atomic_write(sidecar, payload)
    return {'status': 'ready', 'parser_version': swim_fit.VERSION, 'source_sha256': digest,
            'evidence_version': swim_sections.VERSION,
            'original_stamp': stamp(original), 'sidecar_stamp': stamp(sidecar),
            'has_lengths': bool(result['lengths'])}


def sync(activities, base, state, download, *, limit=10, refresh=False, reprocess=False,
         dry=False, now=None, save=None):
    """FIT-only updates never alter seen/lap state or the pipeline NEW count."""
    if limit < 1:
        raise ValueError('swim-fit-limit must be positive')
    now = now or datetime.now(timezone.utc)
    cooldown = swim_fit.utc(state.get('swim_fit_retry_at'))
    if not (refresh or reprocess) and cooldown is not None and cooldown > now:
        return {'pending': 0, 'attempted': 0, 'ready': 0, 'failed': 0, 'cooldown': True}
    entries = state.get('swim_fit_files', {})
    candidates = [a for a in activities if a.get('type') in ('Swim', 'OpenWaterSwim')]
    candidates.sort(key=lambda a: (a.get('start_date_local') or '', a['id']), reverse=True)
    pending = [a for a in candidates if due(base, a, entries.get(a['id'], {}), now, refresh or reprocess)]
    counts = {'pending': len(pending), 'attempted': 0, 'ready': 0, 'failed': 0}
    if dry:
        return counts
    entries = state.setdefault('swim_fit_files', {})
    for activity in pending[:limit]:
        counts['attempted'] += 1
        try:
            entry = process(base, activity, download, refresh=refresh)
            counts['ready'] += 1
        except (SwimFileError, swim_fit.SwimFitError, OSError) as exc:
            code = exc.code if isinstance(exc, SwimFileError) else ('parse_failed' if isinstance(exc, swim_fit.SwimFitError) else 'io_error')
            delay = exc.retry_s if isinstance(exc, SwimFileError) else 900
            entry = {'status': 'unavailable', 'failure_code': code,
                     'next_retry_at': (now + timedelta(seconds=delay)).isoformat()}
            counts['failed'] += 1
            # Only stable codes are logged, never response bodies, URLs, credentials or local paths.
            print(f"    [FIT] {activity['id']} {code}")
        entry['last_attempt_at'] = now.isoformat()
        entries[activity['id']] = entry
        stop = entry.get('failure_code') in ('rate_limited', 'http_401', 'http_503',
                                            'credentials_missing', 'decoder_unavailable', 'network_error')
        if stop:
            state['swim_fit_retry_at'] = entry['next_retry_at']
        else:
            state.pop('swim_fit_retry_at', None)
        if save is not None:
            save(state)
        if stop:
            break
    return counts

"""Bounded read-only JSONL following; raw partial lines never enter history."""
from copy import deepcopy
from datetime import datetime, timezone
import os
from pathlib import Path
from . import history as common
from .privacy import Policy


class Follower:
    def __init__(self, paths, policy=None, product='auto', batch_bytes=1024*1024):
        if product not in {'auto', 'claude', 'codex'} or type(batch_bytes) is not int or batch_bytes < 1:
            raise ValueError('invalid follower options')
        self.policy = policy or Policy()
        self.product, self.batch_bytes = product, batch_bytes
        self.paths = list(dict.fromkeys(Path(p).resolve() for p in paths))
        if not self.paths:
            raise ValueError('sources required')
        self.events, self.sources, self.cursors = {}, {}, {}
        self.cached = None
        for path in self.paths:
            sid = common.source_id(path)
            self.sources[sid] = {'file': self.policy.path(str(path)), 'lines': 0, 'bytes': 0,
                'invalid': 0, 'unsupported': 0, 'truncated': False, 'clock': 'unverified',
                'collection': 'live_file', 'issues': [], 'generation': 0, 'pending_bytes': 0,
                'unread_bytes': 0, 'availability': 'not_checked', 'complete_capture': 'unknown'}
            self.cursors[sid] = {'identity': None, 'offset': 0, 'line': 0, 'sequence': 0,
                'pending': b'', 'anchor': b'', 'anchor_offset': 0, 'session': None,
                'selected': None if product == 'auto' else product}

    def poll(self, only_changes=False):
        """Return a detached common revision observed up to this poll, not future facts."""
        changed = self.cached is None
        for path in self.paths:
            sid = common.source_id(path)
            c, info = self.cursors[sid], self.sources[sid]
            before = common.canonical(info)
            try:
                with common.open_source(path) as stream:
                    st = os.fstat(stream.fileno())
                    identity = (st.st_dev, st.st_ino)
                    reason = None
                    if c['identity'] is not None:
                        if identity != c['identity']:
                            reason = 'rotation'
                        elif st.st_size < c['offset']:
                            reason = 'truncation'
                        elif c['anchor']:
                            stream.seek(c['anchor_offset'])
                            if stream.read(len(c['anchor'])) != c['anchor']:
                                reason = 'rewrite_or_truncate_regrow'
                    if reason:
                        info['issues'].append({'reason': reason, 'generation': info['generation'],
                            'offset': c['offset'], 'pending_bytes_discarded': len(c['pending']),
                            'evidence': {'source_id': sid, 'file': info['file'],
                                         'offset': c['anchor_offset'], 'length': len(c['anchor']),
                                         'digest': common.digest(c['anchor'])}})
                        info['generation'] += 1
                        c.update(offset=0, line=0, pending=b'', anchor=b'', session=None,
                                 selected=None if self.product == 'auto' else self.product)
                    c['identity'] = identity
                    info['availability'] = 'available'
                    if not info['truncated']:
                        stream.seek(c['offset'])
                        received = datetime.now(timezone.utc).isoformat()
                        budget = min(self.batch_bytes, common.MAX_BYTES-c['offset'])
                        while budget > 0 and len(self.events) < common.MAX_EVENTS:
                            raw = stream.readline(min(budget, common.MAX_LINE+1-len(c['pending'])))
                            if not raw:
                                break
                            c['offset'] += len(raw)
                            budget -= len(raw)
                            c['pending'] += raw
                            changed = True
                            if len(c['pending']) > common.MAX_LINE:
                                info['truncated'] = True
                                info['issues'].append({'reason': 'line_limit', 'generation': info['generation'],
                                                       'evidence': {'source_id': sid, 'file': info['file'],
                            'line': c['line']+1, 'offset': c['offset']-len(c['pending']),
                            'length': len(c['pending']), 'digest': common.digest(c['pending'])}})
                                c['pending'] = b''
                                break
                            if not c['pending'].endswith(b'\n'):
                                continue
                            raw, c['pending'] = c['pending'], b''
                            c['line'] += 1
                            c['sequence'] += 1
                            evidence = {'source_id': sid, 'file': info['file'], 'line': c['line'],
                                'offset': c['offset']-len(raw), 'length': len(raw), 'digest': common.digest(raw)}
                            if info['generation']:
                                evidence['generation'] = info['generation']
                            c['selected'], c['session'] = common.ingest(raw, evidence, path, self.policy,
                                info, self.events, c['selected'], c['session'], received,
                                c['sequence'], info['generation'])
                            if info['truncated']:
                                break
                        if c['offset'] >= common.MAX_BYTES or len(self.events) >= common.MAX_EVENTS:
                            info['truncated'] = True
                        stream.seek(max(0, c['offset']-4096))
                        c['anchor_offset'] = stream.tell()
                        c['anchor'] = stream.read(c['offset']-c['anchor_offset'])
                    info.update(lines=c['sequence'], bytes=c['offset'], pending_bytes=len(c['pending']),
                                unread_bytes=max(0, st.st_size-c['offset']))
            except FileNotFoundError:
                info['availability'] = 'deleted_or_unavailable'
            changed = changed or before != common.canonical(info)
        if changed:
            self.cached = common.seal(self.events, self.sources, self.policy)
        if only_changes and not changed:
            return None
        return deepcopy(self.cached)

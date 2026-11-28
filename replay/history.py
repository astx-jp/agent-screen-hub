"""Bounded file collection and an immutable, versioned common history."""
import hashlib
import heapq
import json
import os
from pathlib import Path
import stat
from datetime import datetime, timezone
from . import SCHEMA_VERSION, ADAPTER_VERSION, REDUCER_VERSION
from .claude import adapt, timestamp
from . import codex
from .privacy import Policy

MAX_LINE = 4 * 1024 * 1024
MAX_BYTES = 64 * 1024 * 1024
MAX_EVENTS = 100000


def digest(value):
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def source_id(path):
    return digest(str(Path(path).resolve()))[:24]


def open_source(path):
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0))
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError('source must be a regular file')
    return os.fdopen(fd, 'rb')


def ordered(events):
    """Merge by event time while preserving each source's recorded order."""
    groups = {}
    for event in events:
        groups.setdefault(event['source_id'], []).append(event)
    heap = []
    for sid, group in groups.items():
        group.sort(key=lambda e: (e['source_sequence'], e['block_index'], e['id']))
        first = group[0]
        heapq.heappush(heap, (first['occurred_at'] or '', sid, 0))
    result = []
    while heap:
        _, sid, index = heapq.heappop(heap)
        event = groups[sid][index]
        result.append(event)
        index += 1
        if index < len(groups[sid]):
            following = groups[sid][index]
            heapq.heappush(heap, (following['occurred_at'] or '', sid, index))
    for pos, event in enumerate(result, 1):
        event['position'] = pos
    return result


def collect(paths, policy=None, base=None, product="auto"):
    if product not in {"auto", "claude", "codex"}:
        raise ValueError("invalid product")
    policy = policy or Policy()
    if base and base['policy'] != policy.manifest():
        raise ValueError('privacy policy differs from existing history')
    if base:
        validate(base)
        if any(s.get('collection') == 'live_file' for s in base['sources'].values()):
            raise ValueError('live revisions cannot be recollected as a saved-file base')
    by_id = {e['id']: json.loads(canonical(e)) for e in (base or {}).get('events', [])}
    sources = dict((base or {}).get('sources', {}))
    received = datetime.now(timezone.utc).isoformat()
    for path in paths:
        path = Path(path).resolve()
        sid = source_id(path)
        info = {'file': policy.path(str(path)), 'lines': 0, 'bytes': 0, 'invalid': 0,
                'unsupported': 0, 'truncated': False, 'clock': 'unverified',
                'collection': 'saved_file', 'issues': []}
        selected = None if product == 'auto' else product
        codex_session = None
        with open_source(path) as stream:
            seq = 0
            offset = 0
            while offset < MAX_BYTES and len(by_id) < MAX_EVENTS:
                raw = stream.readline(min(MAX_LINE + 1, MAX_BYTES - offset))
                if not raw:
                    break
                seq += 1
                evidence = {'source_id': sid, 'file': info['file'], 'line': seq,
                            'offset': offset, 'length': len(raw), 'digest': digest(raw)}
                offset += len(raw)
                info.update(lines=seq, bytes=offset)
                if len(raw) > MAX_LINE:
                    info['truncated'] = True
                    info['issues'].append({'reason': 'line_limit', 'evidence': evidence})
                    break
                selected, codex_session = ingest(raw, evidence, path, policy, info, by_id,
                                                  selected, codex_session, received)
                if info['truncated']:
                    break
            if offset >= MAX_BYTES or len(by_id) >= MAX_EVENTS:
                info['truncated'] = True
        sources[sid] = info
    return seal(by_id, sources, policy)


def ingest(raw, evidence, path, policy, info, by_id, selected, codex_session, received,
           sequence=None, generation=0):
    """Shared saved/live conversion: sanitize and fully materialize before insertion."""
    sid, seq = evidence['source_id'], evidence['line']
    fallback_origin = sid+(':'+str(generation) if generation else '')+':'+str(seq)
    try:
        record = json.loads(raw)
        if not isinstance(record, dict):
            raise ValueError('not an object')
        if selected is None:
            selected = 'codex' if record.get('type') in {'session_meta', 'turn_context', 'response_item', 'event_msg', 'token_usage_record', 'world_state'} and isinstance(record.get('payload'), dict) else 'claude'
        info['collector'] = selected
        session = record.get('sessionId', record.get('session_id'))
        session = policy.text(session) if isinstance(session, str) else None
        # Subagent filenames and agentId are explicit identifiers, not guessed parents.
        agent = record.get('agentId', record.get('agent_id'))
        if not agent and path.parent.name == 'subagents' and path.stem.startswith('agent-'):
            agent = path.stem
        actor = policy.text(agent) if isinstance(agent, str) else ('orphan:'+sid if record.get('isSidechain') else 'main')
        occurred = timestamp(record.get('timestamp'))
        uuid = record.get('uuid')
        origin = str(uuid) if isinstance(uuid, str) else fallback_origin
        # Fully materialize before insertion so malformed records cannot leave partial events.
        if selected == 'codex':
            codex_session = codex.context(record, codex_session, policy)
            session = 'codex:'+codex_session if codex_session else None
            actor = 'main'
            ordinal = record.get('ordinal')
            uuid = 'ordinal:'+str(ordinal) if type(ordinal) is int else None
            origin = 'ordinal:'+str(ordinal) if type(ordinal) is int and session else fallback_origin
        mapped = list((codex.adapt if selected == 'codex' else adapt)(record, policy))
        pending = []
        for block, (kind, payload, tool) in enumerate(mapped):
            identity = canonical([session, actor, origin, block, kind])
            eid = digest(identity)[:32]
            event = {'id': eid, 'kind': kind, 'session_id': session, 'actor_id': actor,
                     'work_id': None, 'run_id': None, 'span_id': policy.text(tool) if isinstance(tool, str) else None,
                     'source_id': sid, 'source_sequence': sequence if sequence is not None else seq, 'block_index': block,
                     'occurred_at': occurred, 'received_at': received,
                     'source_record_id': policy.text(uuid) if isinstance(uuid, str) else None,
                     'relations': {'conversation_parent': policy.text(record['parentUuid']) if selected == 'claude' and isinstance(record.get('parentUuid'), str) else None,
                                   'retry_of': None, 'depends_on': None},
                     'quality': {'basis': 'observed', 'redaction': policy.manifest(),
                                 'clock': 'unverified', 'missing_time': occurred is None},
                     'payload': payload, 'evidence': [evidence]}
            if generation:
                event['source_generation'] = generation
            # Fail closed if non-JSON values reach selected data.
            canonical(event)
            pending.append(event)
        additions = set()
        for candidate in pending:
            old = by_id.get(candidate['id'])
            cid = candidate['id']
            if old and (old['payload'] != candidate['payload'] or old['occurred_at'] != candidate['occurred_at']):
                cid = digest(cid+digest(raw))[:32]
            if cid not in by_id:
                additions.add(cid)
        if len(by_id) + len(additions) > MAX_EVENTS:
            info['truncated'] = True
            info['issues'].append({'reason': 'event_limit', 'evidence': evidence})
            return selected, codex_session
        for event in pending:
            old = by_id.get(event['id'])
            if old:
                if old['payload'] != event['payload'] or old['occurred_at'] != event['occurred_at']:
                    info['issues'].append({'reason': 'identity_conflict', 'evidence': evidence})
                    event['id'] = digest(event['id']+digest(raw))[:32]
                    by_id.setdefault(event['id'], event)
                elif evidence not in old['evidence']:
                    old['evidence'].append(evidence)
            else:
                by_id[event['id']] = event
            info['unsupported'] += event['kind'] == 'record.unsupported'
    except (ValueError, TypeError, AttributeError, RecursionError, UnicodeError):
        info['invalid'] += 1
        info['issues'].append({'reason': 'invalid_record', 'evidence': evidence})
    return selected, codex_session


def seal(by_id, sources, policy):
    """Build a common revision; callers own their input events."""
    events = ordered(list(by_id.values()))
    revision = digest(canonical({'events': [[e['id'], e['payload'], e['occurred_at'], e['evidence']] for e in events],
                                 'sources': sources, 'policy': policy.manifest(),
                                 'schema': SCHEMA_VERSION, 'adapter': ADAPTER_VERSION, 'reducer': REDUCER_VERSION}))
    return {'schema_version': SCHEMA_VERSION, 'adapter_version': ADAPTER_VERSION,
            'reducer_version': REDUCER_VERSION, 'revision': revision, 'policy': policy.manifest(),
            'sources': sources, 'events': events}


def validate(history):
    if (history.get('schema_version') != SCHEMA_VERSION or
        history.get('adapter_version') not in {ADAPTER_VERSION, 'saved-logs-2', 'claude-code-1'} or
        history.get('reducer_version') not in {REDUCER_VERSION, '1'}):
        raise ValueError('unsupported history version')
    events = history.get('events')
    if not isinstance(events, list) or len(events) > MAX_EVENTS:
        raise ValueError('invalid history')
    for position, event in enumerate(events, 1):
        if event.get('position') != position or not event.get('evidence'):
            raise ValueError('invalid event position or evidence')


def load(path):
    with open_source(path) as f:
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError('history exceeds size limit')
    history = json.loads(data)
    validate(history)
    return history


def evidence_record(history, position, path):
    """Explicit source reopening; return selected, redacted data only."""
    validate(history)
    if not 1 <= position <= len(history['events']):
        raise ValueError('invalid event position')
    event = history['events'][position-1]
    origins = [e for e in event['evidence'] if e['source_id'] == source_id(path)]
    if not origins:
        return {'status': 'source_mismatch'}
    origin = origins[0]
    verified = False
    try:
        with open_source(path) as f:
            for candidate in origins:
                if (type(candidate['offset']) is not int or candidate['offset'] < 0 or
                    type(candidate['length']) is not int or not 0 <= candidate['length'] <= MAX_LINE+1):
                    raise ValueError('invalid evidence range')
                f.seek(candidate['offset'])
                raw = f.read(candidate['length'])
                if digest(raw) == candidate['digest']:
                    origin, verified = candidate, True
                    break
    except FileNotFoundError:
        return {'status': 'deleted_or_unavailable', 'evidence': origin}
    if not verified:
        return {'status': 'source_changed', 'evidence': origin}
    p = history['policy']
    policy = Policy(p['include_body'], p['paths'], p['names'])
    try:
        adapter = codex.adapt if history['sources'][origin['source_id']].get('collector') == 'codex' else adapt
        records = list(adapter(json.loads(raw), policy))
        kind, payload, _ = records[event['block_index']]
        return {'status': 'verified_redacted', 'kind': kind, 'payload': payload, 'evidence': origin}
    except (ValueError, TypeError, IndexError, AttributeError, KeyError):
        return {'status': 'unavailable', 'evidence': origin}

"""Pure deterministic state reduction, independent of collection and display."""
from copy import deepcopy
from . import REDUCER_VERSION
from .history import validate


def empty():
    return {'position': 0, 'reducer_version': REDUCER_VERSION, 'sessions': {}, 'tools': {},
            'messages': [], 'files': {}, 'usage': {}, 'verification': 'not_observed',
            'acceptance': 'not_observed', 'cost': None,
            'observation': {'last_confirmed_at': None, 'omitted': 0, 'unsupported': 0}}


def apply(state, event):
    """Return a fresh state; neither events nor prior snapshots are mutated."""
    return _reduce(deepcopy(state), event)


def event_context(event):
    source_context = event['source_id']
    if event.get('source_generation'):
        source_context = (source_context, event['source_generation'])
    return (event['session_id'], event['actor_id'], source_context if event['session_id'] is None else None)


def _reduce(state, event):
    """Mutate only a privately owned reconstruction accumulator."""
    state['position'] = event['position']
    context = event_context(event)
    key = repr(context)
    session = state['sessions'].setdefault(key, {'session_id': context[0], 'actor_id': context[1],
        'phase': 'unknown', 'completion': 'not_observed', 'evidence': [], 'missing_session_id': context[0] is None})
    kind, payload = event['kind'], deepcopy(event['payload'])
    ref = {'event_id': event['id'], 'position': event['position'], 'evidence': deepcopy(event['evidence'])}
    state['observation']['last_confirmed_at'] = event['occurred_at']
    if kind == 'session.phase':
        session.update(phase=payload['phase'], evidence=[ref])
    elif kind == 'message':
        state['messages'].append({**payload, **ref, 'session_id': context[0], 'actor_id': context[1]})
    elif kind in {'tool.started', 'tool.finished'}:
        tid = event['span_id']
        tkey = repr((*context, tid)) if tid else 'orphan:'+event['id']
        tool = state['tools'].setdefault(tkey, {'id': tid, 'session_id': context[0], 'actor_id': context[1],
            'status': 'unknown', 'start': None, 'end': None, 'input': None, 'output': None, 'evidence': []})
        tool['evidence'].append(ref)
        if kind == 'tool.started':
            tool.update(start=event['occurred_at'], input=payload)
            tool['start_observed'] = True
            # A late start never erases an already observed result.
            if not tool.get('end_observed'):
                tool['status'] = 'end_not_observed'
        else:
            tool.update(end=event['occurred_at'], output=payload, status=payload['status'], end_observed=True)
        inp = tool['input'] or {}
        path = inp.get('path')
        if path:
            # Masked paths must not collapse distinct artifacts into one file.
            fkey = path if path != '[path]' else 'masked:'+tkey
            file = state['files'].setdefault(fkey, {'path': path, 'versions': [], 'accesses': [], 'content': 'not_observed', 'latest_observed_version': None})
            file['accesses'].append({'operation': inp['operation'], 'status': tool['status'], **ref})
            if tool.get('end_observed') and tool['status'] == 'succeeded' and inp['operation'] in {'Write', 'Edit'}:
                if not any(v['tool_key'] == tkey for v in file['versions']):
                    version = {'id': event['id'], 'tool_key': tkey, 'operation': inp['operation'],
                               'basis': 'tool_reported_success', 'verification': 'not_observed',
                               'acceptance': 'not_observed', 'content': 'not_observed', **ref}
                    version['evidence'] = list(tool['evidence'])
                    if 'input' in inp:
                        if inp['operation'] == 'Write':
                            version['content'] = inp['input'].get('content', 'not_observed')
                        else:
                            version['patch'] = {k: inp['input'][k] for k in ('old_string', 'new_string', 'replace_all') if k in inp['input']}
                    file['versions'].append(version)
                    file['latest_observed_version'] = version['id']
                    file['content'] = version['content']
    elif kind == 'usage.observed':
        # Streaming fragments are snapshots of the same message, never additive.
        ukey = repr((*context, payload.get('measure_id', payload.get('message_id')))) if payload.get('measure_id', payload.get('message_id')) else 'orphan:'+event['id']
        state['usage'][ukey] = {**payload, **ref}
    elif kind == 'record.unsupported':
        state['observation']['unsupported'] += 1
    elif kind == 'content.omitted':
        state['observation']['omitted'] += 1
    return state


def reconstruct(history, position=None):
    validate(history)
    if position is None:
        position = len(history['events'])
    if type(position) is not int or not 0 <= position <= len(history['events']):
        raise ValueError('position outside history')
    state = empty()
    for event in history['events'][:position]:
        state = _reduce(state, event)
    state['revision'] = history['revision']
    state['observation']['sources'] = deepcopy(history['sources'])
    state['observation']['scope'] = deepcopy(history['policy'])
    state['observation']['limits'] = 'Observed records only; no record proves complete capture. Gaps do not establish waiting.'
    state['observation']['view'] = 'received_revision' if any(s.get('collection') == 'live_file' for s in history['sources'].values()) else 'retrospective_revision'
    return state

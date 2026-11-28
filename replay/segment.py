"""Inclusive event ranges, carrying the complete prefix state into the range."""
from copy import deepcopy
from .history import validate
from .state import reconstruct, _reduce


def bounds(history, start=1, end=None):
    validate(history)
    end = len(history['events']) if end is None else end
    if type(start) is not int or type(end) is not int or not 1 <= start <= end <= len(history['events']):
        raise ValueError('invalid replay range')
    return start, end


def _states(history, start=1, end=None):
    """Borrowed accumulator for immediate rendering only; never retain or modify it."""
    start, end = bounds(history, start, end)
    state = reconstruct(history, start-1)
    yield state
    for event in history['events'][start-1:end]:
        _reduce(state, event)
        yield state


def frames(history, start=1, end=None):
    """Detached snapshots for callers that retain or edit returned states."""
    for state in _states(history, start, end):
        yield deepcopy(state)


def data(history, start=1, end=None, position=None):
    start, end = bounds(history, start, end)
    position = end if position is None else position
    if type(position) is not int or not start-1 <= position <= end:
        raise ValueError('position outside range')
    return {'revision': history['revision'], 'start': start, 'end': end,
            'baseline_position': start-1, 'position': position,
            'basis': 'recorded_history', 'state_scope': 'full_prefix',
            'evidence': [{'event_id': e['id'], 'position': e['position'], 'evidence': deepcopy(e['evidence'])}
                         for e in history['events'][start-1:end]],
            'state': reconstruct(history, position)}

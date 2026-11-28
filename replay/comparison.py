"""Immutable comparison sidecars: explicit membership, grounded facts and annotations."""
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
from .history import canonical, digest, open_source, source_id, validate, MAX_BYTES, ordered
from .privacy import Policy
from .state import reconstruct, event_context

VERSION = 1
CONDITIONS = ('requirement', 'starting_code', 'model_settings', 'instructions_skills',
              'tools', 'acceptance', 'observation_scope')
COST_BASES = ('actual_billed', 'estimated', 'observed_subtotal')


def read_manifest(path):
    with open_source(path) as f:
        raw = f.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError('manifest too large')
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError('invalid manifest')
    return data, raw


def policy_for(bundle):
    p = bundle['policy']
    return Policy(p['include_body'], p['paths'], p['names'])


def safe_id(value, policy):
    if not isinstance(value, str) or not value or policy.text(value) != value:
        raise ValueError('invalid or private identifier')
    return value


def reference(event):
    return {'event_id': event['id'], 'evidence': deepcopy(event['evidence'])}


def unknown():
    return {'value': 'unknown', 'basis': 'not_observed', 'evidence': []}


def fact(value, evidence, policy, basis='declared'):
    if value is None or value == 'unknown':
        return unknown()
    return {'value': policy.clean(value), 'basis': basis, 'evidence': deepcopy(evidence)}


def seal(bundle):
    bundle['revision'] = digest(canonical({k: v for k, v in bundle.items() if k != 'revision'}))
    if len(canonical(bundle).encode('utf-8'))+1 > MAX_BYTES:
        raise ValueError('comparison too large')
    return bundle


def create(histories, manifest_path):
    """The caller supplies exact histories and explicit selectors; no name/time matching."""
    if not histories:
        raise ValueError('histories required')
    for h in histories:
        validate(h)
        if h['policy'] != histories[0]['policy']:
            raise ValueError('different privacy policies')
    policy = Policy(**{k: histories[0]['policy'][k] for k in ('include_body', 'paths', 'names')})
    manifest, raw = read_manifest(manifest_path)
    origin = {'source_id': source_id(manifest_path), 'file': policy.path(str(Path(manifest_path).resolve())),
              'line': 1, 'offset': 0, 'length': len(raw), 'digest': digest(raw)}
    declared = [{'evidence': [origin]}]
    hs = {h['revision']: deepcopy(h) for h in histories}
    bundle = {'comparison_version': VERSION, 'policy': policy.manifest(), 'histories': hs,
              'works': {}, 'runs': {}, 'annotations': [], 'experiment': None, 'manifest_evidence': [origin]}
    for w in manifest.get('works', []):
        wid = safe_id(w['id'], policy)
        if wid in bundle['works']:
            raise ValueError('duplicate work')
        bundle['works'][wid] = {'id': wid, **{k: fact(w.get(k), declared, policy) for k in ('requirement', 'acceptance')}}
    assigned = set()
    for spec in manifest.get('runs', []):
        rid = safe_id(spec['id'], policy)
        if rid in bundle['runs']:
            raise ValueError('duplicate run')
        wid = spec.get('work_id')
        if wid is not None and wid not in bundle['works']:
            raise ValueError('unknown work')
        members = []
        events = {}
        for selector in spec.get('selectors', []):
            revision = selector['revision']
            h = hs[revision]
            if not selector.get('session_id') and not selector.get('event_ids'):
                raise ValueError('explicit identifiers required')
            selected = [e for e in h['events'] if
                        ('session_id' not in selector or e['session_id'] == selector['session_id']) and
                        ('actor_id' not in selector or e['actor_id'] == selector['actor_id']) and
                        ('event_ids' not in selector or e['id'] in selector['event_ids'])]
            if not selected or ('event_ids' in selector and {e['id'] for e in selected} != set(selector['event_ids'])):
                raise ValueError('unresolved selector')
            for e in selected:
                eid = e['id']
                if eid in assigned:
                    raise ValueError('event assigned to multiple runs')
                if eid in events and any(events[eid][k] != e[k] for k in ('payload', 'occurred_at', 'session_id', 'actor_id', 'span_id')):
                    raise ValueError('conflicting event revisions')
                events[eid] = e
                member = {'revision': revision, 'event_id': eid}
                if member not in members:
                    members.append(member)
        if not members:
            raise ValueError('empty run')
        assigned.update(events)
        conditions = {k: unknown() for k in CONDITIONS}
        if wid:
            for k in ('requirement', 'acceptance'):
                conditions[k] = deepcopy(bundle['works'][wid][k])
        ordered_events = ordered(deepcopy(list(events.values())))
        for e in ordered_events:
            if e['kind'] == 'conditions.observed':
                for k, value in e['payload']['conditions'].items():
                    if k in CONDITIONS:
                        existing = conditions[k]
                        observed = fact(value, [reference(e)], policy, 'observed')
                        if existing['basis'] == 'not_observed':
                            conditions[k] = observed
                        elif existing['value'] != observed['value']:
                            # Keep the history of changing settings; never select a convenient one.
                            variants = existing['value'].get('variants') if isinstance(existing['value'], dict) else None
                            conditions[k] = {'value': {'variants': (variants or [existing['value']])+[observed['value']]},
                                             'basis': 'observed_changes', 'evidence': existing['evidence']+observed['evidence']}
        tools = [e for e in ordered_events if e['kind'] == 'tool.started']
        if tools:
            conditions['tools'] = fact(sorted({e['payload']['name'] for e in tools}), [reference(e) for e in tools], policy, 'observed')
        sources = {sid: s for m in members for sid, s in hs[m['revision']]['sources'].items()
                   if any(ref['source_id'] == sid for ref in events[m['event_id']]['evidence'])}
        conditions['observation_scope'] = fact({'policy': policy.manifest(), 'capture': 'saved_records',
            'complete_capture': 'unknown', 'clock': 'unverified',
            'invalid': sum(s['invalid'] for s in sources.values()),
            'unsupported': sum(s['unsupported'] for s in sources.values()),
            'truncated': any(s['truncated'] for s in sources.values())}, [reference(e) for e in ordered_events], policy, 'observed')
        for k, value in spec.get('conditions', {}).items():
            if k not in CONDITIONS:
                raise ValueError('invalid condition')
            # Explicit declarations remain distinct from observations; do not overwrite conflicts.
            observed = conditions[k]
            conditions[k] = fact(value, declared, policy)
            if observed['basis'] != 'not_observed':
                conditions[k]['observed'] = observed
        outcome = spec.get('outcome', 'unknown')
        if outcome not in {'unknown', 'succeeded', 'failed', 'cancelled'}:
            raise ValueError('invalid outcome')
        run = {'id': rid, 'work_id': wid, 'members': members, 'conditions': conditions,
               'outcome': fact(outcome, declared, policy), 'costs': []}
        for cost in spec.get('costs', []):
            cid = safe_id(cost['id'], policy)
            refs = cost.get('event_ids', [])
            covers = cost.get('covers', [])
            amount = cost['amount']
            if (cost['basis'] not in COST_BASES or type(amount) not in (int, float) or amount < 0
                or not isinstance(cost.get('currency'), str) or not cost['currency']
                or not covers or not all(isinstance(c, str) and c for c in covers)
                or not refs or not set(refs) <= events.keys() or any(c['id'] == cid for c in run['costs'])):
                raise ValueError('invalid cost declaration')
            canonical(amount)
            run['costs'].append({'id': cid, 'basis': cost['basis'], 'amount': amount,
                'currency': policy.text(cost['currency']), 'covers': [safe_id(c, policy) for c in covers],
                'event_ids': refs, 'evidence': declared+[reference(events[eid]) for eid in refs],
                'method_version': policy.text(cost.get('method_version', 'unknown'))})
        bundle['runs'][rid] = run
    bundle['orphans'] = [{'revision': rev, 'event_id': e['id']} for rev, h in hs.items()
                         for e in h['events'] if e['id'] not in assigned]
    experiment = manifest.get('experiment')
    if experiment is not None:
        held, varied = experiment.get('controlled_fields', []), experiment.get('varied_fields', [])
        if (not varied or set(held) & set(varied) or set(held) | set(varied) != set(CONDITIONS)
            or len(set(held)) != len(held) or len(set(varied)) != len(varied)):
            raise ValueError('incomplete experiment design')
        bundle['experiment'] = {'controlled_fields': held, 'varied_fields': varied,
                                'protocol': fact(experiment.get('protocol'), declared, policy)}
    return seal(bundle)


def validate_bundle(bundle):
    if bundle.get('comparison_version') != VERSION:
        raise ValueError('unsupported comparison version')
    if bundle.get('revision') != digest(canonical({k: v for k, v in bundle.items() if k != 'revision'})):
        raise ValueError('changed comparison')
    for h in bundle['histories'].values():
        validate(h)


def load_bundle(path):
    bundle, _ = read_manifest(path)
    validate_bundle(bundle)
    return bundle


def run_history(bundle, run_id, position=None):
    validate_bundle(bundle)
    run = bundle['runs'][run_id]
    events, sources = {}, {}
    indexes = {rev: {e['id']: e for e in h['events']} for rev, h in bundle['histories'].items()}
    for m in run['members']:
        h = bundle['histories'][m['revision']]
        if m['event_id'] not in events:
            events[m['event_id']] = indexes[m['revision']][m['event_id']]
        else:
            candidate = indexes[m['revision']][m['event_id']]
            old = deepcopy(events[m['event_id']])
            for ref in candidate['evidence']:
                if ref not in old['evidence']:
                    old['evidence'].append(deepcopy(ref))
            events[m['event_id']] = old
        event = indexes[m['revision']][m['event_id']]
        sources.update({ref['source_id']: h['sources'][ref['source_id']] for ref in event['evidence']})
    first = next(iter(bundle['histories'].values()))
    h = {k: deepcopy(first[k]) for k in ('schema_version', 'adapter_version', 'reducer_version')}
    h.update(revision=bundle['revision'], policy=deepcopy(bundle['policy']), sources=deepcopy(sources),
             events=ordered(deepcopy(list(events.values()))))
    if position is not None:
        if type(position) is not int or not 0 <= position <= len(h['events']):
            raise ValueError('invalid run position')
        h['events'] = h['events'][:position]
    return h


def metric(value, refs, basis='calculated'):
    return {'value': value, 'basis': basis, 'evidence': deepcopy(refs)}


def aggregate(bundle, run_id, position=None):
    """One calculation for list, detail and replay at an identical observed scope."""
    h = run_history(bundle, run_id, position)
    return _aggregate(h, bundle['runs'][run_id]['costs'], bundle['manifest_evidence'])


def aggregate_all(bundle, run_ids=None, position=None):
    ids = list(bundle['runs']) if run_ids is None else run_ids
    if len(ids) == 1:
        return aggregate(bundle, ids[0], position)
    events, sources, costs = {}, {}, []
    first = next(iter(bundle['histories'].values()))
    for rid in ids:
        h = run_history(bundle, rid, position)
        events.update({e['id']: e for e in h['events']})
        sources.update(h['sources'])
        costs.extend({**c, 'id': rid+':'+c['id']} for c in bundle['runs'][rid]['costs'])
    h = {k: deepcopy(first[k]) for k in ('schema_version', 'adapter_version', 'reducer_version')}
    h.update(revision=bundle['revision'], policy=deepcopy(bundle['policy']), sources=sources, events=ordered(deepcopy(list(events.values()))))
    return _aggregate(h, costs, bundle['manifest_evidence'])


def _aggregate(h, declared_costs, selection_evidence):
    state = reconstruct(h)
    events = h['events']
    refs = [reference(e) for e in events] or [{'evidence': deepcopy(selection_evidence)}]
    event_index = {e['id']: e for e in events}
    counts = {k: 0 for k in ('succeeded', 'failed', 'cancelled', 'unknown', 'end_not_observed')}
    intervals = []
    interval_refs = []
    incomplete = 0
    interval_sources = set()
    for t in state['tools'].values():
        counts[t['status']] += 1
        if t['start'] and t['end']:
            start, end = datetime.fromisoformat(t['start']), datetime.fromisoformat(t['end'])
            tool_sources = {(event_index[r['event_id']]['source_id'], event_index[r['event_id']].get('source_generation', 0)) for r in t['evidence']}
            if end >= start and len(tool_sources) == 1:
                intervals.append((start, end))
                interval_refs.extend(t['evidence'])
                interval_sources.update(tool_sources)
            else:
                incomplete += 1
        else:
            incomplete += 1
    work_seconds = sum((b-a).total_seconds() for a,b in intervals)
    union_seconds = 0
    previous = None
    for start, end in sorted(intervals):
        if previous is None or start > previous:
            union_seconds += (end-start).total_seconds()
        elif end > previous:
            union_seconds += (end-previous).total_seconds()
        previous = max(previous, end) if previous else end
    same_clock = len(interval_sources) <= 1
    times = [e['occurred_at'] for e in events if e['occurred_at']]
    clocks = {(e['source_id'], e.get('source_generation', 0)) for e in events if e['occurred_at']}
    elapsed = (datetime.fromisoformat(max(times))-datetime.fromisoformat(min(times))).total_seconds() if times and len(clocks) == 1 else None
    values, usage_refs = {}, []
    # A session total covers message snapshots from that same identified session/actor.
    sessions_with_total = {event_context(e)
                           for e in events if e['kind'] == 'usage.observed' and e['payload']['scope'] == 'session_snapshot'}
    for u in state['usage'].values():
        e = event_index[u['event_id']]
        context = event_context(e)
        if context in sessions_with_total and u['scope'] != 'session_snapshot':
            continue
        usage_refs.append(reference(e))
        for k, v in u['values'].items():
            values[k] = values.get(k, 0)+v
    visible = {e['id'] for e in events}
    costs = {}
    for basis in COST_BASES:
        rows = [c for c in declared_costs if c['basis'] == basis and set(c['event_ids']) <= visible]
        currencies = sorted({c['currency'] for c in rows})
        costs[basis] = {}
        for currency in currencies:
            entries = sorted([c for c in rows if c['currency'] == currency], key=lambda c: (-len(set(c['covers'])), c['id']))
            covered, included, excluded = set(), [], []
            ambiguous = False
            for c in entries:
                units = set(c['covers'])
                if units <= covered:
                    if any(set(i['covers']) == units and i['amount'] != c['amount'] for i in included):
                        ambiguous = True
                    excluded.append(c)
                elif units & covered:
                    ambiguous = True
                    excluded.append(c)
                else:
                    covered.update(units)
                    included.append(c)
            costs[basis][currency] = {**metric(None if ambiguous else sum(c['amount'] for c in included),
                                               [r for c in entries for r in c['evidence']]),
                'included': [c['id'] for c in included], 'excluded_overlap': [c['id'] for c in excluded],
                'scope': 'declared_coverage_only', 'ambiguous_overlap': ambiguous}
    return {'events': metric(len(events), refs), 'tools': metric(counts, [r for t in state['tools'].values() for r in t['evidence']] or refs),
            'usage': metric(values or None, usage_refs, 'observed_snapshot'), 'costs': costs,
            'elapsed_seconds': metric(elapsed, refs, 'recorded_clock_unverified'),
            'work_seconds': metric(work_seconds if intervals else None, interval_refs, 'recorded_clock_unverified'),
            'parallel_elapsed_seconds': metric(union_seconds if intervals and same_clock else None, interval_refs, 'recorded_clock_unverified'),
            'incomplete_intervals': metric(incomplete, [r for t in state['tools'].values() for r in t['evidence']] or refs),
            'human_intervention_seconds': unknown(), 'rework': unknown(), 'critical_path': unknown()}


def incomplete(value):
    if value is None or (isinstance(value, str) and (value == 'unknown' or any(marker in value for marker in ('[redacted]', '[name]', '[path]', '[email]', '[home]', '[project]')))):
        return True
    if isinstance(value, dict):
        return not value or any(incomplete(v) for v in value.values())
    if isinstance(value, list):
        return not value or any(incomplete(v) for v in value)
    return False


def consistent(declared, observed):
    if incomplete(observed) and not isinstance(observed, (dict, list)):
        return True
    if isinstance(observed, dict):
        return isinstance(declared, dict) and all(k in declared and consistent(declared[k], v) for k, v in observed.items())
    return declared == observed


def differences(bundle):
    validate_bundle(bundle)
    runs = list(bundle['runs'].values())
    fields = {}
    for k in CONDITIONS:
        facts = {r['id']: deepcopy(r['conditions'][k]) for r in runs}
        fields[k] = {'runs': facts, 'different': len({canonical(f['value']) for f in facts.values()}) > 1,
                     'incomplete': any(incomplete(f['value']) for f in facts.values())}
    exp = bundle.get('experiment')
    controlled = bool(exp and len(runs) > 1 and not incomplete(exp['protocol']['value']) and
                      all(not fields[k]['incomplete'] for k in CONDITIONS) and
                      all(not fields[k]['different'] for k in exp['controlled_fields']) and
                      all(consistent(r['conditions'][k]['value'], r['conditions'][k].get('observed', {}).get('value', r['conditions'][k]['value']))
                          for r in runs for k in CONDITIONS if r['conditions'][k].get('observed')))
    return {'mode': 'recorded_conditions_controlled' if controlled else 'correlation', 'fields': fields,
            'experiment': deepcopy(exp), 'ranking': 'not_inferred',
            'limits': '記録外の要因は統制未確認。成功・失敗だけでは優劣や因果を判定しません。'}


def annotate(bundle, run_id, event_ids, text, hypothesis=None, counterevidence=None,
             status='unverified', model=None, method_version=None):
    validate_bundle(bundle)
    if status not in {'unverified', 'confirmed', 'refuted'}:
        raise ValueError('invalid annotation status')
    h = run_history(bundle, run_id)
    selected = [e for e in h['events'] if e['id'] in event_ids]
    if not event_ids or {e['id'] for e in selected} != set(event_ids):
        raise ValueError('annotation requires resolved evidence')
    policy = policy_for(bundle)
    note = {'run_id': run_id, 'event_ids': list(dict.fromkeys(event_ids)),
            'text': policy.text(text), 'hypothesis': policy.text(hypothesis) if hypothesis else None,
            'counterevidence': policy.text(counterevidence) if counterevidence else None,
            'status': status, 'basis': 'interpretation', 'model': policy.text(model) if model else 'unknown',
            'method_version': policy.text(method_version) if method_version else 'unknown',
            'evidence': [reference(e) for e in selected], 'history_revisions': sorted({m['revision'] for m in bundle['runs'][run_id]['members']})}
    note['id'] = digest(canonical(note))[:32]
    result = deepcopy(bundle)
    if not any(a['id'] == note['id'] for a in result['annotations']):
        result['annotations'].append(note)
    return seal(result)


def manifest_evidence(bundle, path):
    """Verify metadata provenance without returning any raw manifest content."""
    validate_bundle(bundle)
    origin = next((e for e in bundle['manifest_evidence'] if e['source_id'] == source_id(path)), None)
    if origin is None:
        return {'status': 'source_mismatch'}
    try:
        with open_source(path) as f:
            raw = f.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return {'status': 'deleted_or_unavailable', 'evidence': origin}
    return {'status': 'verified_redacted' if digest(raw) == origin['digest'] else 'source_changed', 'evidence': deepcopy(origin)}

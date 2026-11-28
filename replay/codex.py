"""Selected mappings from read-only inspection of saved Codex rollout JSONL."""
import hashlib


def identifier(value, policy):
    if not isinstance(value, str) or not value:
        return None
    clean = policy.text(value)
    return clean if clean == value else 'redacted-id:'+hashlib.sha256(value.encode()).hexdigest()[:24]


def context(record, session, policy):
    payload = record.get('payload')
    if not isinstance(payload, dict):
        raise ValueError('invalid payload')
    if record.get('type') == 'session_meta':
        session = identifier(payload.get('id'), policy)
    explicit = identifier(payload.get('session_id', payload.get('thread_id')), policy)
    if explicit and session and explicit != session:
        raise ValueError('conflicting session identifiers')
    return explicit or session


def usage(values):
    fields = ('input_tokens', 'output_tokens', 'cached_input_tokens',
              'cache_write_input_tokens', 'reasoning_output_tokens', 'total_tokens')
    return {k: v for k, v in values.items() if k in fields and type(v) is int and v >= 0}


def adapt(record, policy):
    p = record.get('payload')
    if not isinstance(p, dict):
        raise ValueError('invalid payload')
    typ, kind = record.get('type'), p.get('type')
    if typ == 'session_meta':
        git = p.get('git') or {}
        data = {'conditions': {}}
        if isinstance(git, dict) and isinstance(git.get('commit_hash'), str):
            data['conditions']['starting_code'] = {'commit': policy.text(git['commit_hash']), 'diff': 'unknown'}
        # Keep only the version digest; instruction bodies never enter common history.
        instructions = p.get('base_instructions')
        if isinstance(instructions, dict):
            instructions = instructions.get('text')
        if isinstance(instructions, str):
            data['conditions']['instructions_skills'] = {'instructions_digest': hashlib.sha256(instructions.encode()).hexdigest(), 'skills': 'unknown'}
        yield 'conditions.observed', data, None
    elif typ == 'turn_context':
        settings = {k: policy.text(p[k]) for k in ('model', 'effort') if isinstance(p.get(k), str)}
        yield 'conditions.observed', {'conditions': {'model_settings': settings} if settings else {}}, None
    elif typ == 'token_usage_record' or (typ == 'event_msg' and kind == 'token_count'):
        values = p.get('thread_token_usage') if typ == 'token_usage_record' else (p.get('info') or {}).get('total_token_usage')
        if not isinstance(values, dict):
            yield 'record.unsupported', {'category': 'usage_without_total'}, None
        else:
            yield 'usage.observed', {'message_id': None, 'measure_id': 'session_total',
                                    'values': usage(values), 'scope': 'session_snapshot', 'cost': None}, None
    elif typ == 'response_item':
        if kind == 'message':
            role = p.get('role')
            if role not in {'user', 'assistant', 'developer', 'system'}:
                role = 'unknown'
            content = p.get('content')
            if not isinstance(content, list):
                raise ValueError('invalid content')
            for block in content:
                if not isinstance(block, dict):
                    raise ValueError('invalid block')
                if block.get('type') in {'input_text', 'output_text', 'text'}:
                    data = {'role': role, 'body': 'not_collected'}
                    if policy.include_body:
                        data.update(body='collected_redacted', text=policy.text(block.get('text', '')))
                    yield 'message', data, None
                else:
                    yield 'content.omitted', {'category': policy.name(block.get('type', 'unknown')), 'reason': 'outside_collection_scope'}, None
        elif kind in {'function_call', 'custom_tool_call'}:
            data = {'name': policy.name(p.get('name') or 'unknown'), 'operation': 'other'}
            if policy.include_body:
                data['input'] = policy.clean(p.get('arguments', p.get('input')))
            yield 'tool.started', data, identifier(p.get('call_id'), policy)
        elif kind in {'function_call_output', 'custom_tool_call_output'}:
            # Saved output text is not a reliable machine-readable success flag.
            data = {'status': 'unknown'}
            if policy.include_body:
                data['output'] = policy.clean(p.get('output'))
            yield 'tool.finished', data, identifier(p.get('call_id'), policy)
        else:
            yield 'content.omitted', {'category': policy.name(kind or 'unknown'), 'reason': 'outside_collection_scope'}, None
    elif typ == 'event_msg' and kind == 'item_completed':
        item = p.get('item')
        if not isinstance(item, dict):
            raise ValueError('invalid item')
        if item.get('type') == 'CommandExecution':
            # Item id and call_id are different identifiers: do not merge by command/time.
            data = {'status': {'completed': 'succeeded', 'failed': 'failed', 'cancelled': 'cancelled'}.get(item.get('status'), 'unknown')}
            if type(item.get('exit_code')) is int:
                data['exit_code'] = item['exit_code']
            if policy.include_body:
                data['output'] = policy.clean({k: item[k] for k in ('stdout', 'stderr') if k in item})
            yield 'tool.finished', data, identifier(item.get('id'), policy)
        else:
            yield 'record.unsupported', {'category': 'item_completed'}, None
    elif typ == 'event_msg' and kind in {'task_started', 'task_complete'}:
        yield 'session.phase', {'phase': 'active' if kind == 'task_started' else 'idle'}, None
    else:
        yield 'record.unsupported', {'category': policy.name(kind or typ or 'unknown')}, None

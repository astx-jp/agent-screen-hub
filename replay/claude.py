"""Mapping of inspected Claude transcript records and saved hook inputs."""
from datetime import datetime, timezone


def timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            return None
        return dt.astimezone(timezone.utc).isoformat()
    except ValueError:
        return None


def adapt(record, policy):
    """Yield (kind, payload, tool id). Unknown fields never enter storage."""
    hook = record.get('hook_event_name')
    if isinstance(hook, str):
        tool = record.get('tool_name')
        tid = record.get('tool_use_id')
        if hook == 'PreToolUse':
            yield 'tool.started', tool_payload(tool, record.get('tool_input'), policy), tid
        elif hook in {'PostToolUse', 'PostToolUseFailure'}:
            data = {'status': 'failed' if hook.endswith('Failure') else 'succeeded'}
            if policy.include_body:
                data['output'] = policy.clean(record.get('tool_response', record.get('error')))
            yield 'tool.finished', data, tid
        phases = {'SessionStart': 'starting', 'UserPromptSubmit': 'active', 'PreCompact': 'active',
                  'PermissionRequest': 'waiting_permission', 'Elicitation': 'waiting_input',
                  'ElicitationResult': 'active', 'PermissionDenied': 'active',
                  'PostToolUse': 'active', 'PostToolUseFailure': 'active',
                  'SessionEnd': 'ended', 'StopFailure': 'failed'}
        phase = phases.get(hook)
        if hook == 'PreToolUse':
            phase = {'AskUserQuestion': 'waiting_choice', 'ExitPlanMode': 'waiting_permission'}.get(tool, 'active')
        if hook == 'Stop':
            tasks, crons = record.get('background_tasks'), record.get('session_crons')
            phase = ('background' if tasks or crons else 'idle') if isinstance(tasks, list) and isinstance(crons, list) else 'unknown'
        if hook == 'Notification':
            phase = {'permission_prompt': 'waiting_permission', 'elicitation_dialog': 'waiting_input'}.get(record.get('notification_type'))
        if phase:
            yield 'session.phase', {'phase': phase, 'hook': policy.name(hook)}, None
        elif hook not in {'PreToolUse', 'PostToolUse', 'PostToolUseFailure'}:
            yield 'record.unsupported', {'category': 'hook'}, None
        return
    typ = record.get('type')
    if typ not in {'user', 'assistant'}:
        yield 'record.unsupported', {'category': policy.name(typ or 'unknown')}, None
        return
    message = record.get('message')
    if not isinstance(message, dict):
        raise ValueError('invalid message')
    content = message.get('content')
    if isinstance(content, str):
        content = [{'type': 'text', 'text': content}]
    if not isinstance(content, list):
        raise ValueError('invalid content')
    for block in content:
        if not isinstance(block, dict):
            raise ValueError('invalid content block')
        kind = block.get('type')
        if kind == 'tool_use':
            yield 'tool.started', tool_payload(block.get('name'), block.get('input'), policy), block.get('id')
        elif kind == 'tool_result':
            if 'is_error' in block and type(block['is_error']) is not bool:
                raise ValueError('invalid result status')
            data = {'status': 'failed' if block.get('is_error') is True else 'succeeded'}
            if policy.include_body:
                data['output'] = policy.clean(block.get('content'))
            yield 'tool.finished', data, block.get('tool_use_id')
        elif kind == 'text':
            data = {'role': typ, 'body': 'not_collected'}
            if policy.include_body:
                data.update(body='collected_redacted', text=policy.text(block.get('text', '')))
            yield 'message', data, None
        else:
            yield 'content.omitted', {'category': policy.name(kind or 'unknown'), 'reason': 'outside_collection_scope'}, None
    usage = message.get('usage')
    if isinstance(usage, dict):
        fields = ('input_tokens', 'output_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens')
        values = {k: v for k, v in usage.items() if k in fields and type(v) is int and v >= 0}
        yield 'usage.observed', {'message_id': policy.text(message.get('id', '')) or None,
                                'values': values, 'scope': 'message_snapshot', 'cost': None}, None


def tool_payload(name, inputs, policy):
    data = {'name': policy.name(name or 'unknown'), 'operation': name if name in {'Read', 'Write', 'Edit'} else 'other'}
    if isinstance(inputs, dict):
        if name in {'Read', 'Write', 'Edit'} and isinstance(inputs.get('file_path'), str):
            data['path'] = policy.path(inputs['file_path'])
        if policy.include_body:
            data['input'] = policy.clean(inputs)
            if policy.paths == 'mask' and 'file_path' in data['input']:
                data['input']['file_path'] = '[path]'
    return data

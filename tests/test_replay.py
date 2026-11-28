"""Synthetic fixtures shaped like inspected Claude Code records; no real bodies."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from replay.history import collect, evidence_record, canonical, load
from replay.privacy import Policy
from replay.state import reconstruct, apply, empty
from replay import view, comparison


def record(uid, role='assistant', content=None, **fields):
    return {'type': role, 'uuid': uid, 'parentUuid': 'previous', 'sessionId': 'session-1',
            'timestamp': '2026-10-04T01:00:00Z', 'cwd': '/Users/synthetic/project',
            'message': {'role': role, 'content': content or [{'type': 'text', 'text': 'done'}]}, **fields}


def start(uid='r1', tid='t1', name='Write', **inputs):
    return record(uid, content=[{'type': 'tool_use', 'id': tid, 'name': name,
                                'input': {'file_path': '/Users/synthetic/project/demo.py', **inputs}}])


def finish(uid='r2', tid='t1', failed=False):
    return record(uid, 'user', [{'type': 'tool_result', 'tool_use_id': tid,
                                'content': 'synthetic output', 'is_error': failed}])


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root/'source.jsonl'

    def write(self, records, path=None):
        path = path or self.path
        path.write_text(''.join(json.dumps(r, ensure_ascii=False)+'\n' for r in records))
        return path

    def history(self, records, policy=None):
        return collect([self.write(records)], policy)

    def cli(self, *args):
        return subprocess.run([sys.executable, '-m', 'replay', *map(str, args)], cwd=ROOT,
                              capture_output=True, text=True)

    def test_default_does_not_collect_body_or_arguments(self):
        h = self.history([record('1', content=[{'type': 'text', 'text': 'private business prose'}]),
                          start(command='private shell command', content='private file content'), finish()])
        data = canonical(h)
        for value in ('private business prose', 'private shell command', 'private file content', '/Users/synthetic'):
            self.assertNotIn(value, data)
        self.assertEqual(h['policy']['body'], 'not_collected')

    def test_opt_in_redacts_recursive_values_and_dictionary_keys(self):
        body = 'mail@example.test /Users/synthetic/key sk-syntheticabcdef123 Authorization: Bearer ABCDEF012345 api_key=abcXYZ123'
        h = self.history([start(content=body, nested={'password': 'pass-value', 'Authorization': 'auth-value',
                                                   'mail@example.test': 'text', 'access_token': 'token-value'}),
                          record('3', content=[{'type': 'text', 'text': body}])], Policy(True))
        for value in ('mail@example.test', '/Users/synthetic', 'sk-syntheticabcdef123', 'ABCDEF012345', 'abcXYZ123', 'pass-value', 'auth-value', 'token-value'):
            self.assertNotIn(value, canonical(h))
        self.assertIn('[redacted]', canonical(h))

    def test_private_key_jwt_cookie_and_basic_auth(self):
        p = Policy()
        values = ['-----BEGIN PRIVATE KEY-----\nsynthetic\n-----END PRIVATE KEY-----',
                  'eyJabc.eyJdef.synthetic', 'Cookie: SESSIONVALUE', 'Basic SYNTHETICVALUE',
                  'https://user:synthetic-pass@example.test', '-Users-synthetic-project']
        for value in values:
            self.assertNotEqual(value, p.text(value))

    def test_evidence_offsets_are_bytes_and_can_be_verified(self):
        h = self.history([record('1', content=[{'type': 'text', 'text': '日本語'}]), start(), finish()], Policy(True))
        e = h['events'][1]['evidence'][0]
        self.assertEqual(e['line'], 2)
        self.assertEqual(e['offset'], len(self.path.read_bytes().splitlines(keepends=True)[0]))
        self.assertEqual(evidence_record(h, 2, self.path)['status'], 'verified_redacted')
        self.path.write_text('{}\n')
        self.assertEqual(evidence_record(h, 2, self.path)['status'], 'source_changed')

    def test_evidence_deletion_and_wrong_source(self):
        h = self.history([start()])
        other = self.write([start()], self.root/'other.jsonl')
        self.assertEqual(evidence_record(h, 1, other)['status'], 'source_mismatch')
        self.path.unlink()
        self.assertEqual(evidence_record(h, 1, self.path)['status'], 'deleted_or_unavailable')

    def test_seek_matches_sequential_and_is_pure(self):
        h = self.history([record('0'), start(content='print(1)'), finish(), record('3')], Policy(True))
        original = canonical(h)
        state = empty()
        for pos in range(len(h['events'])+1):
            sought = reconstruct(h, pos)
            for key in state:
                if key == 'observation':
                    for obs_key, value in state[key].items():
                        self.assertEqual(sought[key][obs_key], value)
                else:
                    self.assertEqual(sought[key], state[key])
            if pos < len(h['events']):
                previous = canonical(state)
                new_state = apply(state, h['events'][pos])
                self.assertEqual(previous, canonical(state))
                state = new_state
        self.assertEqual(original, canonical(h))

    def test_success_file_version_has_no_verification_or_acceptance(self):
        h = self.history([start(content='print(1)'), finish()], Policy(True))
        file = next(iter(reconstruct(h)['files'].values()))
        self.assertEqual(len(file['versions']), 1)
        self.assertEqual(file['versions'][0]['content'], 'print(1)')
        self.assertEqual(file['versions'][0]['verification'], 'not_observed')
        self.assertEqual(file['versions'][0]['acceptance'], 'not_observed')
        self.assertTrue(file['versions'][0]['evidence'])

    def test_edit_records_patch_not_fabricated_complete_file(self):
        h = self.history([start(name='Edit', old_string='before', new_string='after'), finish()], Policy(True))
        version = next(iter(reconstruct(h)['files'].values()))['versions'][0]
        self.assertEqual(version['content'], 'not_observed')
        self.assertEqual(version['patch'], {'old_string': 'before', 'new_string': 'after'})

    def test_failed_file_operation_does_not_create_version(self):
        h = self.history([start(), finish(failed=True)])
        self.assertEqual(next(iter(reconstruct(h)['files'].values()))['versions'], [])

    def test_missing_end_is_not_success_or_confirmed_running(self):
        state = reconstruct(self.history([start()]))
        self.assertEqual(next(iter(state['tools'].values()))['status'], 'end_not_observed')
        self.assertEqual(next(iter(state['sessions'].values()))['phase'], 'unknown')

    def test_missing_start_preserves_observed_failure(self):
        tool = next(iter(reconstruct(self.history([finish(failed=True)]))['tools'].values()))
        self.assertEqual(tool['status'], 'failed')
        self.assertIsNone(tool['start'])
        self.assertEqual(tool['input'], None)

    def test_same_tool_id_in_other_session_does_not_join(self):
        r = finish(); r['sessionId'] = 'session-2'
        self.assertEqual(len(reconstruct(self.history([start(), r]))['tools']), 2)

    def test_subagent_is_separate_without_fabricated_parent(self):
        r = start(); r['agentId'] = 'agent-synthetic'
        h = self.history([start(), r])
        self.assertEqual(len(reconstruct(h)['tools']), 2)
        self.assertIsNone(h['events'][0]['relations']['depends_on'])

    def test_duplicate_ingestion_and_copy_deduplicate_but_retry_does_not(self):
        self.write([start(), finish(), start(uid='retry', tid='t2')])
        h = collect([self.path])
        again = collect([self.path], base=h)
        self.assertEqual(h['revision'], again['revision'])
        self.assertEqual(len(again['events']), 3)
        other = self.root/'copy.jsonl'; other.write_bytes(self.path.read_bytes())
        copied = collect([self.path, other])
        self.assertEqual(len(copied['events']), 3)
        self.assertEqual(len(copied['events'][0]['evidence']), 2)

    def test_identity_conflict_is_visible_not_silently_dropped(self):
        h = self.history([start(), start(name='Edit')])
        self.assertEqual(len(h['events']), 2)
        self.assertEqual(next(iter(h['sources'].values()))['issues'][0]['reason'], 'identity_conflict')

    def test_delay_revises_history_and_preserves_missing_start(self):
        h = self.history([finish()])
        self.write([start(timestamp='2026-10-04T00:00:00Z'), finish()])
        changed = collect([self.path], base=h)
        self.assertNotEqual(changed['revision'], h['revision'])
        tool = next(iter(reconstruct(changed)['tools'].values()))
        self.assertEqual(tool['status'], 'succeeded')
        self.assertTrue(tool['start_observed'])

    def test_source_order_is_preserved_despite_clock_regression(self):
        h = self.history([record('1', timestamp='2026-10-04T02:00:00Z'), record('2')])
        self.assertEqual([e['source_record_id'] for e in h['events']], ['1', '2'])
        self.assertEqual(h['events'][0]['quality']['clock'], 'unverified')

    def test_bad_time_is_missing_not_replaced_with_ingestion_time(self):
        e = self.history([record('1', timestamp='invalid')])['events'][0]
        self.assertIsNone(e['occurred_at'])
        self.assertTrue(e['quality']['missing_time'])

    def test_invalid_and_unsupported_records_are_counted_without_raw_quarantine(self):
        self.path.write_text('not-json-private-value\n'+json.dumps({'type':'file-history-snapshot','private':'raw-value'})+'\n'+json.dumps({'type':'assistant','message':{}})+'\n')
        h = collect([self.path])
        source = next(iter(h['sources'].values()))
        self.assertEqual(source['invalid'], 2)
        self.assertEqual(source['unsupported'], 1)
        self.assertNotIn('raw-value', canonical(h))
        self.assertNotIn('not-json-private-value', canonical(h))

    def test_no_partial_events_on_invalid_block(self):
        h = self.history([record('1', content=[{'type':'text','text':'ok'}, None])])
        self.assertEqual(h['events'], [])
        self.assertEqual(next(iter(h['sources'].values()))['invalid'], 1)

    def test_bounds_stop_without_claiming_complete_capture(self):
        self.write([start(), finish()])
        with mock.patch('replay.history.MAX_LINE', 10):
            h = collect([self.path])
        self.assertEqual(h['events'], [])
        self.assertTrue(next(iter(h['sources'].values()))['truncated'])

    def test_byte_and_event_bounds_are_enforced(self):
        self.write([record('1', content=[{'type':'text','text':'one'}, {'type':'text','text':'two'}])])
        with mock.patch('replay.history.MAX_EVENTS', 1):
            h = collect([self.path])
        self.assertEqual(h['events'], [])
        self.assertTrue(next(iter(h['sources'].values()))['truncated'])
        with mock.patch('replay.history.MAX_BYTES', 12):
            h = collect([self.path])
        self.assertLessEqual(next(iter(h['sources'].values()))['bytes'], 12)
        self.assertTrue(next(iter(h['sources'].values()))['truncated'])

    def test_hooks_wait_stop_end_and_failure_are_distinct(self):
        def hook(name, **fields):
            return {'hook_event_name': name, 'session_id':'s', **fields}
        records = [hook('SessionStart'), hook('PermissionRequest', tool_name='Bash', tool_use_id='t'),
                   hook('PostToolUseFailure', tool_use_id='t'), hook('Stop'),
                   hook('Stop', background_tasks=[], session_crons=[]), hook('SessionEnd')]
        h = self.history(records)
        phases = [e['payload']['phase'] for e in h['events'] if e['kind']=='session.phase']
        self.assertEqual(phases, ['starting','waiting_permission','active','unknown','idle','ended'])
        self.assertEqual(next(iter(reconstruct(h)['sessions'].values()))['completion'], 'not_observed')
        self.assertTrue(all(e['occurred_at'] is None for e in h['events']))

    def test_hook_and_transcript_are_not_merged_by_time_or_name(self):
        hook = {'hook_event_name':'PreToolUse', 'session_id':'session-1', 'tool_use_id':'t1', 'tool_name':'Write'}
        h = self.history([start(), hook])
        self.assertEqual(len(h['events']), 3)
        self.assertEqual(len(next(iter(reconstruct(h)['tools'].values()))['evidence']), 2)

    def test_usage_snapshots_not_summed_and_cost_unknown(self):
        a = record('a'); b = record('b')
        a['message'].update(id='msg1', usage={'input_tokens':10, 'output_tokens':2})
        b['message'].update(id='msg1', usage={'input_tokens':10, 'output_tokens':4})
        s = reconstruct(self.history([a,b]))
        self.assertEqual(len(s['usage']), 1)
        self.assertEqual(next(iter(s['usage'].values()))['values']['output_tokens'], 4)
        self.assertIsNone(s['cost'])

    def test_thinking_and_images_are_outside_scope(self):
        h = self.history([record('1', content=[{'type':'thinking','thinking':'private thought'}, {'type':'image','source':{'data':'private bytes'}}])], Policy(True))
        self.assertNotIn('private thought', canonical(h))
        self.assertNotIn('private bytes', canonical(h))
        self.assertEqual(reconstruct(h)['observation']['omitted'], 2)

    def test_html_escapes_all_log_data_has_no_external_requests(self):
        h = self.history([record('1', content=[{'type':'text','text':'<script>alert(1)</script><img src="https://evil.test">'}])], Policy(True))
        page = view.html(h)
        self.assertNotIn('<script>', page)
        self.assertNotIn('<img', page)
        self.assertIn('&lt;script&gt;', page)
        self.assertIn("default-src 'none'", page)
        self.assertIn('href="#evidence-1"', page)

    def test_masked_paths_and_names(self):
        h = self.history([start(), start('r2','t2')], Policy(paths='mask', names='mask'))
        self.assertNotIn('demo.py', canonical(h))
        self.assertEqual(len(reconstruct(h)['files']), 2)
        self.assertEqual(h['events'][0]['payload']['name'], '[name]')

    def test_no_execution_source_readonly_and_cli_flow(self):
        marker = self.root/'must-not-exist'
        self.write([start(name='Bash', command='touch '+str(marker)), finish()])
        before = self.path.read_bytes()
        output = self.root/'history.json'
        r = self.cli('collect', self.path, '--output', output, '--include-body')
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.cli('show', output, '--at','1')
        self.assertEqual(r.returncode, 0, r.stderr)
        page = self.root/'report.html'
        self.assertEqual(self.cli('show', output, '--format','html','--output',page).returncode, 0)
        self.assertEqual(self.cli('evidence', output, '--at','1','--source',self.path).returncode, 0)
        self.assertFalse(marker.exists())
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)

    def test_output_never_overwrites_source_or_existing_file(self):
        self.write([start()]); before = self.path.read_bytes()
        r = self.cli('collect', self.path, '--output', self.path)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(before, self.path.read_bytes())
        self.assertNotIn(str(self.path), r.stderr)

    def test_invalid_positions_and_versions_rejected(self):
        h = self.history([start()])
        for pos in (-1,2):
            with self.assertRaises(ValueError): reconstruct(h,pos)
        h['schema_version'] = 2
        with self.assertRaises(ValueError): reconstruct(h)

    def test_returned_state_cannot_mutate_history(self):
        h = self.history([start(), finish()])
        original = canonical(h)
        state = reconstruct(h)
        next(iter(state['tools'].values()))['input']['name'] = 'changed'
        state['observation']['sources'].clear()
        self.assertEqual(canonical(h), original)

    def test_missing_session_id_does_not_join_independent_sources(self):
        a = start(); b = finish(); del a['sessionId']; del b['sessionId']
        other = self.write([b], self.root/'other.jsonl')
        self.write([a])
        h = collect([self.path, other])
        self.assertEqual(len(reconstruct(h)['tools']), 2)

    def test_invalid_error_flag_cannot_confirm_success(self):
        r = finish(); r['message']['content'][0]['is_error'] = 'false'
        h = self.history([r])
        self.assertEqual(h['events'], [])
        self.assertEqual(next(iter(h['sources'].values()))['invalid'], 1)

    def test_quality_only_change_also_changes_revision(self):
        h = self.history([start()])
        with self.path.open('a') as f: f.write('malformed\n')
        changed = collect([self.path], base=h)
        self.assertEqual(len(h['events']), len(changed['events']))
        self.assertNotEqual(h['revision'], changed['revision'])

    def test_quoted_secrets_cookie_pairs_and_masked_body_paths(self):
        p = Policy(True)
        for secret in ('password="two word secret"', "api_key='two word secret'", 'Cookie: a=first; b=second'):
            text = p.text(secret)
            self.assertNotIn('two word secret', text)
            self.assertNotIn('second', text)
        text = Policy(True, paths='mask').text('read /tmp/project/demo.py and /Users/synthetic/demo.py')
        self.assertNotIn('demo.py', text)

    def test_policy_cannot_change_during_merge(self):
        h = self.history([start()])
        with self.assertRaises(ValueError): collect([self.path], Policy(True), h)


    def bundle(self, histories, runs=None, **extra):
        histories = histories if isinstance(histories, list) else [histories]
        if runs is None:
            h = histories[0]
            runs = [{'id': 'r', 'selectors': [{'revision': h['revision'], 'event_ids': [e['id'] for e in h['events']]}]}]
        manifest = self.root/'manifest.json'
        manifest.write_text(json.dumps({'runs': runs, **extra}))
        return comparison.create(histories, manifest)

    def codex(self, kind, payload, ordinal=0):
        return {'type': kind, 'timestamp': '2026-10-04T01:00:00Z', 'ordinal': ordinal, 'payload': payload}

    def codex_history(self, records, policy=None):
        meta = self.codex('session_meta', {'id': 'cx-session', 'base_instructions': {'text': 'synthetic instructions'},
                                           'git': {'commit_hash': 'synthetic-commit'}}, -1)
        return self.history([meta]+records, policy)

    def test_codex_actual_envelopes_share_common_event_types(self):
        h = self.codex_history([
            self.codex('turn_context', {'model': 'synthetic-model', 'effort': 'high'}, 1),
            self.codex('response_item', {'type': 'custom_tool_call', 'call_id': 'call', 'name': 'shell', 'input': 'private command'}, 2),
            self.codex('response_item', {'type': 'custom_tool_call_output', 'call_id': 'call', 'output': 'private output'}, 3),
            self.codex('event_msg', {'type': 'task_complete'}, 4)])
        self.assertEqual({e['kind'] for e in h['events']}, {'conditions.observed', 'tool.started', 'tool.finished', 'session.phase'})
        self.assertNotIn('private command', canonical(h))
        self.assertNotIn('private output', canonical(h))
        tool = next(iter(reconstruct(h)['tools'].values()))
        self.assertEqual(tool['status'], 'unknown')
        self.assertEqual(len(tool['evidence']), 2)
        self.assertEqual(evidence_record(h, 3, self.path)['status'], 'verified_redacted')

    def test_codex_item_id_not_joined_to_call_id_by_command_or_time(self):
        h = self.codex_history([
            self.codex('response_item', {'type': 'function_call', 'call_id': 'call', 'name': 'shell', 'arguments': '{}'}, 1),
            self.codex('event_msg', {'type': 'item_completed', 'item': {'type': 'CommandExecution', 'id': 'item', 'status': 'failed', 'exit_code': 1}}, 2)])
        tools = reconstruct(h)['tools']
        self.assertEqual(len(tools), 2)
        self.assertEqual({t['status'] for t in tools.values()}, {'failed', 'end_not_observed'})

    def test_codex_cumulative_usage_snapshots_do_not_double_count(self):
        h = self.codex_history([
            self.codex('event_msg', {'type': 'token_count', 'info': {'total_token_usage': {'input_tokens': 10, 'output_tokens': 2}, 'last_token_usage': {'input_tokens': 7}}}, 1),
            self.codex('token_usage_record', {'session_id': 'cx-session', 'thread_token_usage': {'input_tokens': 20, 'output_tokens': 4}, 'usage': {'input_tokens': 10}}, 2)])
        self.assertEqual(len(reconstruct(h)['usage']), 1)
        b = self.bundle(h)
        self.assertEqual(comparison.aggregate(b, 'r')['usage']['value'], {'input_tokens': 20, 'output_tokens': 4})

    def test_codex_ordinal_dedup_preserves_retry(self):
        h = self.codex_history([self.codex('response_item', {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'same'}]}, n) for n in (1,2)])
        other = self.root/'copy.jsonl'; other.write_bytes(self.path.read_bytes())
        copied = collect([self.path, other])
        self.assertEqual(len(copied['events']), len(h['events']))
        self.assertTrue(all(len(e['evidence']) == 2 for e in copied['events']))

    def test_codex_without_identifiers_preserves_orphans(self):
        r = self.codex('response_item', {'type': 'custom_tool_call_output', 'call_id': 'call', 'output': 'same'})
        a = self.write([r]); other = self.write([r], self.root/'other.jsonl')
        h = collect([a, other])
        self.assertEqual(len(reconstruct(h)['tools']), 2)
        self.assertTrue(all(e['session_id'] is None for e in h['events']))

    def test_codex_conflicting_session_is_quarantined(self):
        h = self.codex_history([self.codex('token_usage_record', {'session_id': 'different', 'thread_token_usage': {'input_tokens': 4}}, 1)])
        self.assertEqual(next(iter(h['sources'].values()))['invalid'], 1)

    def test_codex_redaction_precedes_storage_including_identifiers(self):
        h = self.codex_history([self.codex('response_item', {'type': 'custom_tool_call', 'call_id': 'sk-syntheticabcdef123', 'name': 'shell', 'input': 'password="two word secret" /Users/synthetic/private'}, 1)], Policy(True, paths='mask'))
        self.assertNotIn('two word secret', canonical(h))
        self.assertNotIn('sk-syntheticabcdef123', canonical(h))
        self.assertNotIn('/Users/synthetic', canonical(h))

    def test_codex_reasoning_and_unknown_records_never_keep_body(self):
        h = self.codex_history([self.codex('response_item', {'type': 'reasoning', 'encrypted_content': 'private-bytes', 'summary': 'private-thought'}, 1),
                                self.codex('world_state', {'state': {'secret': 'private-value'}}, 2)], Policy(True))
        for value in ('private-bytes','private-thought','private-value'):
            self.assertNotIn(value, canonical(h))
        self.assertEqual(reconstruct(h)['observation']['omitted'], 1)
        self.assertEqual(reconstruct(h)['observation']['unsupported'], 1)

    def test_codex_malformed_record_leaves_no_partial_events(self):
        h = self.codex_history([self.codex('response_item', {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'ok'}, None]}, 1)])
        self.assertEqual(len(h['events']), 1)
        self.assertEqual(next(iter(h['sources'].values()))['invalid'], 1)

    def test_stage2_adapter_version_can_still_be_loaded(self):
        h = self.history([start()]); h['adapter_version'] = 'claude-code-1'
        self.assertEqual(len(reconstruct(h)['tools']), 1)

    def test_bundle_unknown_conditions_and_unchanged_original(self):
        h = self.history([start(),finish()]); before = canonical(h)
        b = self.bundle(h)
        self.assertEqual(b['runs']['r']['conditions']['requirement']['value'], 'unknown')
        self.assertEqual(canonical(h), before)
        self.assertIsNone(h['events'][0]['run_id'])
        self.assertTrue(b['runs']['r']['conditions']['tools']['evidence'])

    def test_work_binds_multiple_runs_and_run_binds_multiple_histories(self):
        a = self.history([record('1')]); second = record('2'); second['sessionId'] = 's2'
        b = collect([self.write([second], self.root/'second.jsonl')])
        runs = [{'id': 'r', 'work_id': 'w', 'selectors': [{'revision': h['revision'], 'session_id': h['events'][0]['session_id']} for h in (a,b)]}]
        grouped = self.bundle([a,b], runs, works=[{'id': 'w', 'requirement': 'synthetic goal', 'acceptance': 'synthetic tests'}])
        self.assertEqual(comparison.aggregate(grouped, 'r')['events']['value'], 2)
        self.assertEqual(grouped['runs']['r']['conditions']['requirement']['value'], 'synthetic goal')

    def test_unbound_records_remain_orphans_without_time_name_matching(self):
        h = self.history([start(), record('orphan')])
        runs = [{'id':'r','selectors':[{'revision':h['revision'],'event_ids':[h['events'][0]['id']]}]}]
        b = self.bundle(h, runs)
        self.assertEqual(len(b['orphans']), 1)
        self.assertEqual(b['orphans'][0]['event_id'], h['events'][1]['id'])

    def test_bundle_rejects_unknown_selector_and_shared_membership(self):
        h = self.history([start()])
        for selectors in ([{'revision': h['revision']}], [{'revision': h['revision'], 'event_ids':['missing']}],
                          [{'revision': h['revision'], 'session_id':'missing'}]):
            with self.assertRaises(ValueError): self.bundle(h, [{'id':'r','selectors':selectors}])
        selector = [{'revision': h['revision'], 'session_id':'session-1'}]
        with self.assertRaises(ValueError): self.bundle(h, [{'id':'r','selectors':selector},{'id':'r2','selectors':selector}])

    def test_bundle_policy_difference_rejected(self):
        a = self.history([start()]); b = self.history([finish()], Policy(True))
        with self.assertRaises(ValueError): self.bundle([a,b])

    def test_list_detail_replay_quantities_match_and_partial_is_bounded(self):
        h = self.history([start(),finish()]); b = self.bundle(h)
        listing = view.comparison_data(b)['runs']['r']['metrics']
        detail = view.comparison_data(b,'r')['runs']['r']['metrics']
        replay = view.comparison_data(b,'r',len(h['events']))['runs']['r']['metrics']
        self.assertEqual(listing, detail); self.assertEqual(detail, replay)
        self.assertEqual(comparison.aggregate(b,'r',1)['tools']['value']['end_not_observed'], 1)
        self.assertIsNone(comparison.aggregate(b,'r',0)['usage']['value'])
        with self.assertRaises(ValueError): view.comparison_data(b,position=1)

    def test_parallel_time_union_not_sum_and_incomplete_intervals_visible(self):
        a=start('a','a',timestamp='2026-10-04T01:00:00Z')
        b=start('b','b',timestamp='2026-10-04T01:00:00Z')
        x=finish('x','a'); x['timestamp']='2026-10-04T01:10:00Z'
        y=finish('y','b'); y['timestamp']='2026-10-04T01:10:00Z'
        grouped=self.bundle(self.history([a,b,x,y,start('missing','missing')]))
        m=comparison.aggregate(grouped,'r')
        self.assertEqual(m['work_seconds']['value'],1200)
        self.assertEqual(m['parallel_elapsed_seconds']['value'],600)
        self.assertEqual(m['elapsed_seconds']['value'],600)
        self.assertEqual(m['incomplete_intervals']['value'],1)
        self.assertTrue(m['parallel_elapsed_seconds']['evidence'])

    def test_cross_source_clocks_do_not_establish_parallel_elapsed(self):
        a = self.history([start('a','a'), {**finish('x','a'), 'timestamp':'2026-10-04T01:10:00Z'}])
        r=start('b','b'); r['sessionId']='s2'
        z=finish('y','b'); z.update(sessionId='s2',timestamp='2026-10-04T01:10:00Z')
        b=collect([self.write([r,z], self.root/'second.jsonl')])
        runs=[{'id':'r','selectors':[{'revision':h['revision'],'event_ids':[e['id'] for e in h['events']]} for h in (a,b)]}]
        m=comparison.aggregate(self.bundle([a,b],runs),'r')
        self.assertIsNone(m['parallel_elapsed_seconds']['value'])
        self.assertIsNone(m['elapsed_seconds']['value'])

    def test_cost_parent_includes_child_and_bases_currencies_separate(self):
        h=self.history([start(),finish()]); eid=h['events'][-1]['id']
        def cost(cid,amount,covers,basis='actual_billed',currency='USD'):
            return {'id':cid,'amount':amount,'covers':covers,'basis':basis,'currency':currency,'event_ids':[eid]}
        costs=[cost('parent',3,['a','b']),cost('child',1,['b']),cost('estimate',7,['a','b'],'estimated'),
               cost('subtotal',2,['c'],'observed_subtotal'),cost('yen',100,['d'],currency='JPY')]
        runs=[{'id':'r','selectors':[{'revision':h['revision'],'session_id':'session-1'}],'costs':costs}]
        b=self.bundle(h,runs); m=comparison.aggregate(b,'r')['costs']
        self.assertEqual(m['actual_billed']['USD']['value'],3)
        self.assertEqual(m['actual_billed']['USD']['excluded_overlap'],['child'])
        self.assertEqual(m['actual_billed']['JPY']['value'],100)
        self.assertEqual(m['estimated']['USD']['value'],7)
        self.assertEqual(m['observed_subtotal']['USD']['value'],2)
        self.assertEqual(comparison.aggregate(b,'r',1)['costs']['actual_billed'],{})
        self.assertTrue(m['actual_billed']['USD']['evidence'])

    def test_ambiguous_cost_overlap_or_conflict_is_unknown(self):
        h=self.history([start()]); eid=h['events'][0]['id']
        for covers in (['b','c'], ['a','b']):
            costs=[{'id':cid,'amount':amount,'covers':units,'basis':'estimated','currency':'USD','event_ids':[eid]}
                   for cid,amount,units in [('one',2,['a','b']),('two',3,covers)]]
            b=self.bundle(h,[{'id':'r','selectors':[{'revision':h['revision'],'session_id':'session-1'}],'costs':costs}])
            self.assertIsNone(comparison.aggregate(b,'r')['costs']['estimated']['USD']['value'])

    def test_invalid_or_ungrounded_cost_is_rejected(self):
        h=self.history([start()]); c={'id':'cost','amount':-1,'covers':['a'],'basis':'estimated','currency':'USD','event_ids':[h['events'][0]['id']]}
        for bad in (c,{**c,'amount':1,'event_ids':[]},{**c,'amount':1,'covers':[]},{**c,'amount':float('nan')}):
            with self.assertRaises(ValueError):self.bundle(h,[{'id':'r','selectors':[{'revision':h['revision'],'session_id':'session-1'}],'costs':[bad]}])

    def test_conditions_metadata_and_annotations_redacted_before_persistence(self):
        h=self.history([record('1')]); runs=[{'id':'r','selectors':[{'revision':h['revision'],'session_id':'session-1'}],
                                          'conditions':{'requirement':'password="two word secret"','model_settings':{'api_key':'private-key'}}}]
        b=self.bundle(h,runs)
        updated=comparison.annotate(b,'r',[h['events'][0]['id']],'<script>password="two word secret"</script>',model='synthetic-model',method_version='v1')
        self.assertNotIn('two word secret',canonical(updated));self.assertNotIn('private-key',canonical(updated))
        page=view.comparison_html(updated)
        self.assertNotIn('<script>',page);self.assertIn('&lt;script&gt;',page)
        self.assertIn('href="#common-'+h['events'][0]['id']+'"',page)

    def test_annotations_immutable_idempotent_grounded_and_versioned(self):
        h=self.history([start()]); b=self.bundle(h); before=canonical(b)
        eid=h['events'][0]['id']
        args=(b,'r',[eid],'observed pattern')
        a=comparison.annotate(*args,hypothesis='possible duplicate',counterevidence='independent task',status='unverified',model='synthetic',method_version='v1')
        self.assertEqual(canonical(b),before);self.assertEqual(a['histories'],b['histories'])
        self.assertNotEqual(a['revision'],b['revision'])
        self.assertEqual(a['annotations'][0]['evidence'][0]['evidence'],h['events'][0]['evidence'])
        self.assertEqual(comparison.annotate(a,'r',[eid],'observed pattern',hypothesis='possible duplicate',counterevidence='independent task',status='unverified',model='synthetic',method_version='v1')['revision'],a['revision'])
        with self.assertRaises(ValueError):comparison.annotate(b,'r',['unknown'],'text')

    def test_conditions_success_failure_do_not_imply_ranking(self):
        h=self.history([record('a'),record('b')])
        runs=[{'id':rid,'outcome':outcome,'conditions':{'model_settings':{'model':model}},
               'selectors':[{'revision':h['revision'],'event_ids':[e['id']]}]}
              for rid,outcome,model,e in zip(('r1','r2'),('succeeded','failed'),('model1','model2'),h['events'])]
        d=comparison.differences(self.bundle(h,runs))
        self.assertEqual(d['mode'],'correlation');self.assertEqual(d['ranking'],'not_inferred')
        self.assertTrue(d['fields']['model_settings']['different'])
        self.assertTrue(d['fields']['starting_code']['incomplete'])

    def controlled_bundle(self, mismatch=False):
        h=self.history([record('a'),record('b')]); runs=[]
        for index,e in enumerate(h['events']):
            conditions={k:'synthetic-known' for k in comparison.CONDITIONS}
            conditions['model_settings']={'model':'model'+str(index)}
            scope={'policy':h['policy'],'capture':'saved_records','complete_capture':'declared','clock':'unverified','invalid':0,'unsupported':0,'truncated':False}
            conditions['observation_scope']=scope
            if mismatch and index:conditions['requirement']='different goal'
            runs.append({'id':'r'+str(index),'conditions':conditions,'selectors':[{'revision':h['revision'],'event_ids':[e['id']]}]})
        return self.bundle(h,runs,experiment={'controlled_fields':[k for k in comparison.CONDITIONS if k!='model_settings'],
                                            'varied_fields':['model_settings'],'protocol':'synthetic protocol v1'})

    def test_declared_controlled_comparison_distinct_from_correlation(self):
        d=comparison.differences(self.controlled_bundle())
        self.assertEqual(d['mode'],'recorded_conditions_controlled')
        self.assertEqual(d['ranking'],'not_inferred')
        self.assertEqual(comparison.differences(self.controlled_bundle(True))['mode'],'correlation')

    def test_controlled_design_requires_full_condition_coverage(self):
        h=self.history([start()])
        with self.assertRaises(ValueError):self.bundle(h,experiment={'controlled_fields':['requirement'],'varied_fields':['model_settings'],'protocol':'p'})

    def test_observed_codex_model_changes_kept_not_overwritten(self):
        h=self.codex_history([self.codex('turn_context',{'model':'m1'},1),self.codex('turn_context',{'model':'m2'},2)])
        b=self.bundle(h); f=b['runs']['r']['conditions']['model_settings']
        self.assertEqual(f['basis'],'observed_changes');self.assertEqual(f['value']['variants'],[{'model':'m1'},{'model':'m2'}])

    def test_bundle_revision_detects_tampering_and_returned_views_are_pure(self):
        b=self.bundle(self.history([start()]));before=canonical(b)
        data=view.comparison_data(b,'r');data['runs']['r']['conditions']['tools']['value'].clear()
        self.assertEqual(canonical(b),before)
        b['runs']['r']['outcome']['value']='failed'
        with self.assertRaises(ValueError):comparison.validate_bundle(b)

    def test_cli_comparison_and_annotation_saved_separately_no_execution(self):
        marker=self.root/'must-not-exist'
        h=self.history([start(name='Bash',command='touch '+str(marker)),finish()])
        hp=self.root/'history.json';hp.write_text(canonical(h))
        b=self.bundle(h);manifest=self.root/'manifest.json';bp=self.root/'bundle.json'
        result=self.cli('bundle',hp,'--manifest',manifest,'--output',bp)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(self.cli('compare',bp,'--run','r','--at',len(h['events'])).returncode,0)
        page=self.root/'compare.html'
        self.assertEqual(self.cli('compare',bp,'--format','html','--output',page).returncode,0)
        ap=self.root/'annotated.json'
        self.assertEqual(self.cli('annotate',bp,'--run','r','--events',h['events'][0]['id'],'--text','note','--output',ap).returncode,0)
        self.assertEqual(len(comparison.load_bundle(ap)['annotations']),1)
        self.assertEqual(comparison.load_bundle(bp)['annotations'],[])
        self.assertFalse(marker.exists());self.assertEqual(ap.stat().st_mode&0o777,0o600)
        self.assertEqual(self.cli('compare',bp,'--output',self.path).returncode,1)


    def test_multi_run_totals_deduplicate_parent_coverage_and_parallel_time(self):
        h=self.history([start('a','a'),start('b','b'),{**finish('x','a'),'timestamp':'2026-10-04T01:10:00Z'},
                        {**finish('y','b'),'timestamp':'2026-10-04T01:10:00Z'}])
        runs=[]
        for rid,indices,cost in [('parent',[0,2],{'id':'parent-cost','amount':3,'covers':['bill-a','bill-b']}),
                                  ('child',[1,3],{'id':'child-cost','amount':1,'covers':['bill-b']})]:
            eids=[h['events'][i]['id'] for i in indices]
            runs.append({'id':rid,'selectors':[{'revision':h['revision'],'event_ids':eids}],
                         'costs':[{**cost,'basis':'actual_billed','currency':'USD','event_ids':[eids[-1]]}]})
        b=self.bundle(h,runs); m=comparison.aggregate_all(b)
        self.assertEqual(m['events']['value'],4)
        self.assertEqual(m['work_seconds']['value'],1200)
        self.assertEqual(m['parallel_elapsed_seconds']['value'],600)
        self.assertEqual(m['costs']['actual_billed']['USD']['value'],3)
        self.assertEqual(view.comparison_data(b)['totals'],m)
        self.assertEqual(view.comparison_data(b,'parent')['totals'],comparison.aggregate(b,'parent'))

    def test_snapshot_aggregate_seek_matches_sequential_at_every_position(self):
        h=self.codex_history([self.codex('event_msg',{'type':'token_count','info':{'total_token_usage':{'input_tokens':n}}},n) for n in (1,2,3)])
        b=self.bundle(h); projected=comparison.run_history(b,'r'); state=empty()
        for pos in range(len(projected['events'])+1):
            metrics=comparison.aggregate(b,'r',pos)
            self.assertEqual(metrics['events']['value'],pos)
            for key in ('tools','usage','messages'):
                self.assertEqual(reconstruct(comparison.run_history(b,'r',pos))[key],state[key])
            if pos<len(projected['events']):state=apply(state,projected['events'][pos])

    def test_manifest_and_annotation_event_evidence_cli(self):
        h=self.history([start()]); b=self.bundle(h)
        bp=self.root/'bundle.json';bp.write_text(canonical(b))
        manifest=self.root/'manifest.json'
        self.assertEqual(comparison.manifest_evidence(b,manifest)['status'],'verified_redacted')
        r=self.cli('evidence',bp,'--run','r','--event',h['events'][0]['id'],'--source',self.path)
        self.assertEqual(r.returncode,0,r.stderr);self.assertEqual(json.loads(r.stdout)['status'],'verified_redacted')
        self.assertEqual(self.cli('manifest-evidence',bp,'--source',manifest).returncode,0)
        manifest.write_text('{}')
        self.assertEqual(comparison.manifest_evidence(b,manifest)['status'],'source_changed')
        manifest.unlink()
        self.assertEqual(comparison.manifest_evidence(b,manifest)['status'],'deleted_or_unavailable')

    def test_condition_unknown_prevents_controlled_label_even_with_protocol(self):
        b=self.controlled_bundle()
        b['runs']['r0']['conditions']['starting_code']=comparison.unknown();comparison.seal(b)
        self.assertEqual(comparison.differences(b)['mode'],'correlation')

    def test_declared_condition_conflict_with_observation_is_retained(self):
        h=self.codex_history([self.codex('turn_context',{'model':'observed-model'},1)])
        runs=[{'id':'r','selectors':[{'revision':h['revision'],'session_id':'codex:cx-session'}],
               'conditions':{'model_settings':{'model':'declared-model'}}}]
        f=self.bundle(h,runs)['runs']['r']['conditions']['model_settings']
        self.assertEqual(f['value'],{'model':'declared-model'})
        self.assertEqual(f['observed']['value'],{'model':'observed-model'})

    def test_two_product_sessions_with_same_native_id_do_not_join(self):
        c=self.codex_history([self.codex('response_item',{'type':'custom_tool_call','call_id':'t1','name':'shell'},1)])
        r=start();r['sessionId']='cx-session'
        a=collect([self.write([r],self.root/'claude.jsonl')],base=c)
        self.assertEqual(len(reconstruct(a)['sessions']),2)
        self.assertEqual(len(reconstruct(a)['tools']),2)

    def test_codex_explicit_product_handles_fragment_and_bad_time(self):
        r=self.codex('response_item',{'type':'function_call_output','call_id':'c','output':'synthetic'},1)
        r['timestamp']='bad-time'
        h=collect([self.write([r])],product='codex')
        self.assertIsNone(h['events'][0]['occurred_at']);self.assertIsNone(h['events'][0]['session_id'])
        self.assertEqual(reconstruct(h)['tools'].popitem()[1]['status'],'unknown')

    def test_forged_timing_across_unsynchronized_sources_is_not_calculated(self):
        a=self.write([start()]);other=self.write([{**finish(),'timestamp':'2026-10-04T01:10:00Z'}],self.root/'end.jsonl')
        m=comparison.aggregate(self.bundle(collect([a,other])),'r')
        self.assertIsNone(m['work_seconds']['value'])
        self.assertIsNone(m['parallel_elapsed_seconds']['value'])
        self.assertEqual(m['incomplete_intervals']['value'],1)

    def follower(self, records, **kwargs):
        from replay.live import Follower
        self.write(records)
        return Follower([self.path], **kwargs)

    def append(self, records):
        with self.path.open('ab') as f:
            for r in records:
                f.write((json.dumps(r, ensure_ascii=False)+'\n').encode())

    def test_live_complete_lines_match_saved_collection(self):
        f = self.follower([start(), finish()]); h = f.poll(); saved = collect([self.path])
        self.assertEqual(len(h['events']), len(saved['events']))
        for a, b in zip(h['events'], saved['events']):
            self.assertEqual({k:v for k,v in a.items() if k!='received_at'}, {k:v for k,v in b.items() if k!='received_at'})
        self.assertEqual(reconstruct(h)['tools'], reconstruct(saved)['tools'])
        self.assertEqual(reconstruct(h)['observation']['view'], 'received_revision')

    def test_live_append_offsets_ids_and_old_snapshot_are_immutable(self):
        f = self.follower([start()]); before = f.poll(); frozen = canonical(before)
        offset = self.path.stat().st_size; self.append([finish()]); after = f.poll()
        self.assertEqual(canonical(before), frozen)
        self.assertEqual(after['events'][1]['evidence'][0]['offset'], offset)
        self.assertEqual(after['events'][1]['evidence'][0]['line'], 2)
        self.assertEqual(after['events'][0]['id'], before['events'][0]['id'])
        self.assertEqual(evidence_record(after, 2, self.path)['status'], 'verified_redacted')

    def test_live_partial_valid_json_waits_for_newline(self):
        f = self.follower([]); raw = json.dumps(start()).encode()
        self.path.write_bytes(raw); pending = f.poll()
        self.assertEqual(pending['events'], [])
        self.assertEqual(next(iter(pending['sources'].values()))['pending_bytes'], len(raw))
        self.path.open('ab').close()
        with self.path.open('ab') as stream: stream.write(b'\n')
        h = f.poll(); self.assertEqual(len(h['events']), 1)
        self.assertEqual(next(iter(h['sources'].values()))['invalid'], 0)
        self.assertEqual(evidence_record(h, 1, self.path)['status'], 'verified_redacted')

    def test_live_split_utf8_and_json_across_polls(self):
        f = self.follower([], policy=Policy(True), batch_bytes=3)
        raw = (json.dumps(record('jp', content=[{'type':'text','text':'日本語'}]), ensure_ascii=False)+'\n').encode()
        self.path.write_bytes(raw)
        for _ in range(len(raw)//3+2): h = f.poll()
        self.assertEqual(h['events'][0]['payload']['text'], '日本語')
        self.assertEqual(next(iter(h['sources'].values()))['invalid'], 0)

    def test_live_poll_only_reads_append_and_small_anchor(self):
        f = self.follower([record(str(i)) for i in range(100)])
        h = f.poll(); sid = next(iter(h['sources']))
        self.assertEqual(f.cursors[sid]['offset'], self.path.stat().st_size)
        self.assertLessEqual(len(f.cursors[sid]['anchor']), 4096)
        self.assertEqual(f.poll()['revision'], h['revision'])
        returned = f.poll(); returned['events'].clear()
        self.assertEqual(len(f.poll()['events']), 100)

    def test_live_invalid_complete_line_uses_common_failure_quality(self):
        f = self.follower([])
        self.path.write_bytes(b'private-not-json\n'); h = f.poll()
        self.assertEqual(next(iter(h['sources'].values()))['invalid'], 1)
        self.assertNotIn('private-not-json', canonical(h))
        self.assertTrue(next(iter(h['sources'].values()))['issues'][0]['evidence'])

    def test_live_redaction_before_common_storage_and_default_body_scope(self):
        r = start(command='password="two word secret" <script>bad()</script>')
        f = self.follower([r], policy=Policy(True, paths='mask'))
        h = f.poll(); self.assertNotIn('two word secret', canonical(h))
        self.assertNotIn('/Users/synthetic', canonical(h))
        self.assertNotIn('two word secret', view.html(h))
        self.assertNotIn('<script>bad()', view.html(h))
        default = self.follower([r]).poll()
        self.assertNotIn('bad()', canonical(default))

    def test_live_truncation_preserves_old_evidence_and_resets_partial(self):
        f = self.follower([start()]); old = f.poll()
        with self.path.open('ab') as out: out.write(b'{"private":')
        f.poll(); self.write([finish()]); new = f.poll()
        info = next(iter(new['sources'].values()))
        self.assertEqual(info['generation'], 1)
        self.assertEqual(info['issues'][0]['reason'], 'truncation')
        self.assertGreater(info['issues'][0]['pending_bytes_discarded'], 0)
        self.assertEqual(len(new['events']), 2)
        self.assertEqual(evidence_record(new, 1, self.path)['status'], 'source_changed')
        self.assertEqual(evidence_record(new, 2, self.path)['status'], 'verified_redacted')
        self.assertNotEqual(new['revision'], old['revision'])

    def test_live_rotation_no_uuid_reuses_line_without_collapsing(self):
        r = record('unused'); del r['uuid']
        f = self.follower([r]); first = f.poll()
        self.path.rename(self.root/'rotated.jsonl'); self.write([r]); h = f.poll()
        self.assertEqual(len(h['events']), 2)
        self.assertNotEqual(h['events'][0]['id'], h['events'][1]['id'])
        self.assertEqual([e['source_sequence'] for e in h['events']], [1,2])
        self.assertEqual(next(iter(h['sources'].values()))['issues'][0]['reason'], 'rotation')
        self.assertEqual(len(first['events']), 1)

    def test_live_same_size_truncate_regrow_is_detected(self):
        f = self.follower([record('one')]); f.poll()
        self.write([record('two')]); h = f.poll()
        self.assertEqual(len(h['events']), 2)
        self.assertEqual(next(iter(h['sources'].values()))['issues'][0]['reason'], 'rewrite_or_truncate_regrow')

    def test_live_deleted_source_keeps_history_and_marks_unavailable(self):
        f = self.follower([start()]); f.poll(); self.path.unlink(); h = f.poll()
        self.assertEqual(len(h['events']), 1)
        self.assertEqual(next(iter(h['sources'].values()))['availability'], 'deleted_or_unavailable')
        self.write([finish()]); self.assertEqual(len(f.poll()['events']), 2)

    def test_live_source_readonly_and_no_execution(self):
        marker = self.root/'never-created'
        f = self.follower([start(name='Bash', command='touch '+str(marker))], policy=Policy(True))
        raw = self.path.read_bytes(); f.poll(); f.poll()
        self.assertFalse(marker.exists()); self.assertEqual(raw, self.path.read_bytes())

    def test_live_batch_limit_backlog_is_visible_and_drains(self):
        f = self.follower([start(), finish()], batch_bytes=20)
        first = f.poll(); self.assertGreater(next(iter(first['sources'].values()))['unread_bytes'], 0)
        for _ in range(100): h = f.poll()
        self.assertEqual(len(h['events']), 2)
        self.assertEqual(next(iter(h['sources'].values()))['unread_bytes'], 0)

    def test_live_line_byte_event_limits_fail_closed(self):
        for limit, value in [('MAX_LINE',10),('MAX_BYTES',12),('MAX_EVENTS',1)]:
            f = self.follower([record('1',content=[{'type':'text','text':'one'},{'type':'text','text':'two'}])])
            with mock.patch('replay.history.'+limit, value): h = f.poll()
            self.assertEqual(h['events'], [])
            self.assertTrue(next(iter(h['sources'].values()))['truncated'])
            self.assertEqual(f.poll()['revision'], h['revision'])

    def test_live_codex_context_survives_append_and_no_duplicate_usage(self):
        meta = self.codex('session_meta', {'id':'cx-session'}, -1)
        f = self.follower([meta]); f.poll()
        for i in (1,2):
            self.append([self.codex('event_msg',{'type':'token_count','info':{'total_token_usage':{'input_tokens':i}}}, i)])
            h = f.poll()
        usage = reconstruct(h)['usage']; self.assertEqual(len(usage),1)
        self.assertEqual(next(iter(usage.values()))['values']['input_tokens'],2)
        self.assertTrue(all(e['session_id']=='codex:cx-session' for e in h['events']))

    def test_live_late_second_source_reorders_revision_and_reconstructs_fresh(self):
        from replay.live import Follower
        a = self.write([record('late', timestamp='2026-10-04T02:00:00Z')])
        other = self.write([],self.root/'other.jsonl'); f=Follower([a,other]); before=f.poll()
        self.write([record('earlier')],other); after=f.poll()
        self.assertEqual(after['events'][0]['source_record_id'],'earlier')
        self.assertEqual(before['events'][0]['position'],1)
        state=empty()
        for e in after['events']: state=apply(state,e)
        self.assertEqual(state['messages'],reconstruct(after)['messages'])

    def test_range_every_frame_matches_direct_seek_and_carries_open_tool(self):
        from replay.segment import frames, data
        h = self.history([start(),record('middle'),finish(),record('tail')]); frozen=canonical(h)
        for state in frames(h,2,3): self.assertEqual(state,reconstruct(h,state['position']))
        self.assertEqual(data(h,2,3)['state'],reconstruct(h,3))
        self.assertEqual(next(iter(data(h,2,3,1)['state']['tools'].values()))['status'],'end_not_observed')
        self.assertEqual(canonical(h),frozen)

    def test_range_finish_inside_start_outside_keeps_file_version_evidence(self):
        from replay.segment import data
        h=self.history([start(content='synthetic'),finish()],Policy(True)); d=data(h,2,2)
        version=next(iter(d['state']['files'].values()))['versions'][0]
        self.assertEqual([r['position'] for r in version['evidence']],[1,2])
        self.assertEqual(d['evidence'][0]['evidence'],h['events'][1]['evidence'])

    def test_range_invalid_empty_reversed_and_outside_rejected(self):
        from replay.segment import data
        h=self.history([start(),finish()])
        for start_pos,end_pos,at in [(0,1,None),(2,1,None),(1,3,None),(1,2,3),(1,2,-1),(True,2,None)]:
            with self.assertRaises(ValueError): data(h,start_pos,end_pos,at)
        with self.assertRaises(ValueError): data(self.history([]))

    def test_range_returned_frames_are_detached(self):
        from replay.segment import frames
        h=self.history([start(),finish()]); result=list(frames(h,1,2))
        result[-1]['tools'].clear(); result[0]['observation']['sources'].clear()
        self.assertEqual(len(result[1]['tools']),1)
        self.assertTrue(h['sources'])

    def test_range_html_has_controls_safe_evidence_and_no_raw_script(self):
        from replay import movie
        h=self.history([start(),record('2',content=[{'type':'text','text':'</script><script>evil()</script>'}]),finish()],Policy(True))
        page=movie.html(h,2,3)
        self.assertIn('id="play"',page); self.assertIn('id="position"',page)
        self.assertIn("script-src &#x27;sha256-",page)
        self.assertNotIn('<script>evil()',page)
        self.assertIn('href="#evidence-1"',page)
        self.assertIn('id="evidence-3"',page)
        self.assertNotIn('fetch(',page)

    def test_movie_export_prefix_state_evidence_and_private_files(self):
        from replay import movie
        from xml.etree import ElementTree as ET
        h=self.history([start(),finish(),record('tail')]); target=self.root/'movie'
        result=movie.export(h,target,2,2)
        m=json.loads((target/'manifest.json').read_text())
        self.assertEqual(result['frames'],2); self.assertEqual(m['selection']['baseline'],1)
        self.assertEqual([r['position'] for r in m['frames']],[1,2])
        for row in m['frames']:
            xml=ET.fromstring((target/row['file']).read_text())
            d=json.loads(xml.find('{http://www.w3.org/2000/svg}metadata').text)
            self.assertEqual(d['state'],reconstruct(h,row['position']))
            self.assertEqual(row['evidence'][-1]['evidence'],h['events'][row['position']-1]['evidence'])
            self.assertIn('evidence.html#', (target/row['file']).read_text())
        self.assertEqual(len(load(target/'history.json')['events']),2)
        self.assertNotIn(h['events'][2]['id'],(target/'evidence.html').read_text())
        self.assertEqual(target.stat().st_mode&0o777,0o700)
        for file in target.iterdir(): self.assertEqual(file.stat().st_mode&0o777,0o600)

    def test_movie_time_compression_preserves_all_gaps_and_shared_transform(self):
        from replay import movie
        h=self.history([start(),{**finish(),'timestamp':'2026-10-04T01:10:00Z'}])
        m=movie.metadata(h,1,2,2)['time_transform']
        self.assertEqual(m['original_elapsed_seconds'],600)
        self.assertEqual(m['durations_seconds'][1],300)
        self.assertEqual(m['omitted_intervals'],[])
        self.assertEqual(m['mode'],'recorded_clock_unverified')

    def test_movie_unknown_cross_source_or_regressed_time_not_invented(self):
        from replay import movie
        for records in ([{**start(),'timestamp':'bad'},finish()],[{**start(),'timestamp':'2026-10-04T02:00:00Z'},finish()]):
            m=movie.metadata(self.history(records),1,2)['time_transform']
            self.assertIsNone(m['original_elapsed_seconds']); self.assertEqual(m['mode'],'event_steps_not_elapsed_time')
        a=self.write([start()]); b=self.write([finish()],self.root/'other.jsonl')
        self.assertIsNone(movie.metadata(collect([a,b]),1,2)['time_transform']['original_elapsed_seconds'])

    def test_movie_refuses_existing_paths_symlinks_and_invalid_limits(self):
        from replay import movie
        h=self.history([start(),finish()])
        for speed in (0,-1,float('nan'),float('inf')):
            with self.assertRaises(ValueError): movie.metadata(h,1,2,speed)
        with mock.patch('replay.movie.MAX_FRAMES',2):
            with self.assertRaises(ValueError): movie.html(h)
        target=self.root/'exists'; target.mkdir()
        with self.assertRaises(FileExistsError): movie.export(h,target)
        link=self.root/'link'; link.symlink_to(target,target_is_directory=True)
        with self.assertRaises(FileExistsError): movie.export(h,link)
        with mock.patch('replay.movie.MAX_BYTES',10):
            with self.assertRaises(ValueError): movie.html(h)

    def test_movie_secrets_and_commands_are_inert_in_all_outputs(self):
        from replay import movie
        marker=self.root/'never-created'
        h=self.history([start(name='Bash',command='touch '+str(marker)+'; password="two word secret" <script>evil()</script>'),finish()],Policy(True,paths='mask'))
        target=self.root/'movie'; movie.export(h,target)
        for file in target.iterdir():
            body=file.read_text(); self.assertNotIn('two word secret',body)
            if file.suffix in {'.svg','.html'}: self.assertNotIn('<script>evil()',body)
        self.assertFalse(marker.exists())

    def test_follow_cli_creates_immutable_revision_and_rejects_source_output(self):
        self.write([start(),finish()]); before=self.path.read_bytes(); target=self.root/'follow'
        r=self.cli('follow',self.path,'--polls',2,'--interval',0.01,'--output',target)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(len(list(target.glob('*.json'))),1)
        self.assertIn('時間軸',(target/'revision-00001.html').read_text())
        self.assertEqual(self.path.read_bytes(),before)
        self.assertEqual(self.cli('follow',self.path,'--polls',1,'--output',self.path).returncode,1)

    def test_range_movie_cli_and_bad_output_are_safe(self):
        h=self.history([start(),finish()]); hp=self.root/'history.json';hp.write_text(canonical(h))
        r=self.cli('replay',hp,'--start',2,'--end',2)
        self.assertEqual(r.returncode,0,r.stderr); self.assertEqual(json.loads(r.stdout)['state'],reconstruct(h,2))
        page=self.root/'replay.html'
        self.assertEqual(self.cli('replay',hp,'--start',2,'--end',2,'--format','html','--output',page).returncode,0)
        target=self.root/'movie'; r=self.cli('movie',hp,'--start',2,'--end',2,'--output',target)
        self.assertEqual(r.returncode,0,r.stderr); self.assertEqual(json.loads(r.stdout)['frames'],2)
        self.assertEqual(self.cli('replay',hp,'--output',self.path).returncode,1)
        self.assertEqual(self.cli('movie',hp,'--output',hp).returncode,1)
        self.assertEqual(self.cli('follow',self.path,'--polls',0).returncode,1)

    def test_live_generation_missing_session_does_not_join_an_unknown_execution(self):
        a=start();b=finish();del a['sessionId'];del b['sessionId']
        f=self.follower([a]);f.poll()
        self.path.rename(self.root/'old.jsonl');self.write([b]);h=f.poll()
        tools=reconstruct(h)['tools']
        self.assertEqual(len(tools),2)
        self.assertTrue(any(t['status']=='end_not_observed' for t in tools.values()))
        self.assertTrue(any(t['start'] is None for t in tools.values()))

    def test_legacy_stage3_history_loads_under_new_reducer(self):
        h=self.history([start(),finish()]);h['adapter_version']='saved-logs-2';h['reducer_version']='1'
        self.assertEqual(reconstruct(h)['reducer_version'],'2')
        self.assertEqual(next(iter(reconstruct(h)['tools'].values()))['status'],'succeeded')

    def test_live_only_changes_avoids_snapshot_copy_and_is_stable(self):
        f=self.follower([start()]);self.assertIsNotNone(f.poll(only_changes=True))
        with mock.patch('replay.live.deepcopy',side_effect=AssertionError('no snapshot copy on idle')):
            self.assertIsNone(f.poll(only_changes=True))
        self.append([finish()]);self.assertEqual(len(f.poll(only_changes=True)['events']),2)

    def test_baseline_movie_links_to_real_before_events_panel(self):
        from replay import movie
        h=self.history([start()]);target=self.root/'baseline-movie';movie.export(h,target)
        self.assertIn('evidence.html#before-events',(target/'frame-00000.svg').read_text())
        self.assertIn('id="before-events"',(target/'evidence.html').read_text())

    def test_streamed_movie_states_equal_retained_snapshots(self):
        from replay.segment import _states,frames
        h=self.history([start(),record('middle'),finish()])
        serialized=[canonical(s) for s in _states(h,2,3)]
        self.assertEqual(serialized,[canonical(s) for s in frames(h,2,3)])

    def test_live_generation_clocks_and_unidentified_usage_stay_separate_in_comparison(self):
        from replay.live import Follower
        r=self.codex('event_msg',{'type':'token_count','info':{'total_token_usage':{'input_tokens':10}}},1)
        self.write([r]);f=Follower([self.path],product='codex');f.poll()
        self.path.rename(self.root/'old.jsonl')
        later=self.codex('event_msg',{'type':'token_count','info':{'total_token_usage':{'input_tokens':20}}},2)
        later['timestamp']='2026-10-04T01:10:00Z';self.write([later]);h=f.poll()
        metrics=comparison.aggregate(self.bundle(h),'r')
        self.assertEqual(metrics['usage']['value']['input_tokens'],30)
        self.assertIsNone(metrics['elapsed_seconds']['value'])

    def test_live_rotated_duplicate_can_verify_current_generation_evidence(self):
        f=self.follower([record('duplicate')]);f.poll()
        self.path.rename(self.root/'old.jsonl');self.write([record('padding'),record('duplicate')])
        h=f.poll();pos=next(e['position'] for e in h['events'] if e['source_record_id']=='duplicate')
        proof=evidence_record(h,pos,self.path)
        self.assertEqual(proof['status'],'verified_redacted');self.assertEqual(proof['evidence']['line'],2)
        self.assertEqual(proof['evidence']['generation'],1)

    def test_saved_recollection_cannot_erase_live_generation_quality(self):
        f=self.follower([start()]);h=f.poll()
        with self.assertRaises(ValueError):collect([self.path],base=h)
        self.assertEqual(next(iter(h['sources'].values()))['collection'],'live_file')


if __name__ == '__main__':
    unittest.main()

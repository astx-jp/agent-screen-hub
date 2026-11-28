"""python3 -m replay: read-only collection, following, replay and evidence."""
import argparse
import json
import os
from pathlib import Path
import sys
import time
import math
from .history import collect, load, evidence_record, canonical, source_id, MAX_BYTES
from .privacy import Policy
from . import view, comparison, movie, segment
from .live import Follower


def save(path, body, protected=()):
    output = Path(path).resolve()
    if any(output == Path(p).resolve() for p in protected):
        raise ValueError('output would overwrite an input')
    # Exclusive creation also refuses existing files and symlinks; source logs are never overwritten.
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(body)
    except BaseException:
        output.unlink(missing_ok=True)
        raise


def check_bundle_output(bundle, path):
    sid = source_id(path)
    if (any(sid in h['sources'] for h in bundle['histories'].values()) or
        any(e['source_id'] == sid for e in bundle['manifest_evidence'])):
        raise ValueError('output would overwrite a source')


def main(argv=None):
    parser = argparse.ArgumentParser(description='Read-only agent histories, live following and comparison; never re-executes logs.')
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('collect', help='Explicitly selected saved transcript/hook JSONL files')
    p.add_argument('sources', nargs='+')
    p.add_argument('--output', required=True)
    p.add_argument('--product', choices=('auto', 'claude', 'codex'), default='auto')
    p.add_argument('--base', help='Merge with existing common history; write a new output')
    p.add_argument('--include-body', action='store_true', help='Opt in to redacted message bodies and tool inputs/outputs')
    p.add_argument('--paths', choices=('home', 'mask'), default='home')
    p.add_argument('--names', choices=('keep', 'mask'), default='keep')
    p = sub.add_parser('show')
    p.add_argument('history')
    p.add_argument('--at', type=int, help='Event position, inclusive; 0 is before all events')
    p.add_argument('--format', choices=('text', 'html'), default='text')
    p.add_argument('--output', help='New output file (required for HTML)')
    p = sub.add_parser('follow', help='Follow explicitly selected JSONL sources, read-only')
    p.add_argument('sources', nargs='+')
    p.add_argument('--product', choices=('auto', 'claude', 'codex'), default='auto')
    p.add_argument('--include-body', action='store_true')
    p.add_argument('--paths', choices=('home', 'mask'), default='home')
    p.add_argument('--names', choices=('keep', 'mask'), default='keep')
    p.add_argument('--interval', type=float, default=1)
    p.add_argument('--polls', type=int, help='Stop after N polls; otherwise Ctrl-C stops observation')
    p.add_argument('--output', help='New private directory for immutable JSON/HTML revisions')
    p = sub.add_parser('replay', help='Replay an inclusive event range with prefix state')
    p.add_argument('history')
    p.add_argument('--start', type=int, default=1)
    p.add_argument('--end', type=int)
    p.add_argument('--at', type=int)
    p.add_argument('--speed', type=float, default=1)
    p.add_argument('--format', choices=('text', 'html'), default='text')
    p.add_argument('--output')
    p = sub.add_parser('movie', help='Export selected history as SVG sequence and HTML player')
    p.add_argument('history')
    p.add_argument('--start', type=int, default=1)
    p.add_argument('--end', type=int)
    p.add_argument('--speed', type=float, default=1)
    p.add_argument('--output', required=True, help='New output directory')
    p = sub.add_parser('evidence')
    p.add_argument('history')
    choice = p.add_mutually_exclusive_group(required=True)
    choice.add_argument('--at', type=int)
    choice.add_argument('--event', help='Stable common event id')
    p.add_argument('--run', help='Run id when opening evidence in a comparison sidecar')
    p.add_argument('--source', required=True, help='Explicit original source path; no automatic raw-log links')
    p = sub.add_parser('manifest-evidence', help='Verify the explicitly supplied conditions manifest')
    p.add_argument('bundle')
    p.add_argument('--source', required=True)
    p = sub.add_parser('bundle', help='Bind explicit identifiers to work/run conditions from a JSON manifest')
    p.add_argument('histories', nargs='+')
    p.add_argument('--manifest', required=True)
    p.add_argument('--output', required=True)
    p = sub.add_parser('compare', help='List, detail or replay using the same quantity calculation')
    p.add_argument('bundle')
    p.add_argument('--run')
    p.add_argument('--at', type=int)
    p.add_argument('--format', choices=('text', 'html'), default='text')
    p.add_argument('--output')
    p = sub.add_parser('annotate', help='Save an interpretation to a new sidecar revision')
    p.add_argument('bundle')
    p.add_argument('--run', required=True)
    p.add_argument('--events', nargs='+', required=True)
    p.add_argument('--text', required=True)
    p.add_argument('--hypothesis')
    p.add_argument('--counterevidence')
    p.add_argument('--status', choices=('unverified', 'confirmed', 'refuted'), default='unverified')
    p.add_argument('--model')
    p.add_argument('--method-version')
    p.add_argument('--output', required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == 'collect':
            base = load(args.base) if args.base else None
            history = collect(args.sources, Policy(args.include_body, args.paths, args.names), base, args.product)
            protected = args.sources + ([args.base] if args.base else [])
            save(args.output, canonical(history)+'\n', protected)
            print(json.dumps({'events': len(history['events']), 'sources': len(history['sources']),
                              'invalid': sum(s['invalid'] for s in history['sources'].values()),
                              'unsupported': sum(s['unsupported'] for s in history['sources'].values()),
                              'revision': history['revision']}))
        elif args.command == 'follow':
            if not math.isfinite(args.interval) or args.interval < 0.01 or (args.polls is not None and args.polls < 1):
                raise ValueError('invalid polling options')
            follower = Follower(args.sources, Policy(args.include_body, args.paths, args.names), args.product)
            output = Path(args.output).resolve() if args.output else None
            if output:
                output.mkdir(mode=0o700)
            previous, count, serial = None, 0, 0
            try:
                while args.polls is None or count < args.polls:
                    history = follower.poll(only_changes=True)
                    if history is not None and history['revision'] != previous:
                        serial += 1
                        if output:
                            body, page = canonical(history)+'\n', view.html(history)
                            if max(len(body.encode()), len(page.encode())) > MAX_BYTES:
                                raise ValueError('snapshot exceeds output limit')
                            save(output/f'revision-{serial:05d}.json', body, args.sources)
                            save(output/f'revision-{serial:05d}.html', page, args.sources)
                            print(canonical({'snapshot': serial, 'events': len(history['events']), 'revision': history['revision']}), flush=True)
                        else:
                            print(view.text(history), end='', flush=True)
                        previous = history['revision']
                    count += 1
                    if args.polls is None or count < args.polls:
                        time.sleep(args.interval)
            except KeyboardInterrupt:
                pass
        elif args.command in {'replay', 'movie'}:
            history = load(args.history)
            if args.output and source_id(args.output) in history['sources']:
                raise ValueError('output is a source')
            if args.command == 'movie':
                print(canonical(movie.export(history, args.output, args.start, args.end, args.speed, [args.history])))
            else:
                data = segment.data(history, args.start, args.end, args.at)
                if args.format == 'html' and (not args.output or args.at is not None):
                    raise ValueError('HTML range requires output and uses its own position controls')
                body = movie.html(history, args.start, args.end, args.speed) if args.format == 'html' else canonical(data)+'\n'
                if args.output:
                    save(args.output, body, [args.history])
                else:
                    print(body, end='')
        elif args.command == 'show':
            history = load(args.history)
            if args.format == 'html' and not args.output:
                raise ValueError('HTML requires --output')
            body = (view.html if args.format == 'html' else view.text)(history, args.at)
            if args.output:
                if source_id(args.output) in history['sources']:
                    raise ValueError('output would overwrite a source')
                save(args.output, body, [args.history])
            else:
                print(body, end='')
        elif args.command == 'evidence':
            history = comparison.run_history(comparison.load_bundle(args.history), args.run) if args.run else load(args.history)
            position = args.at
            if args.event:
                position = next((e['position'] for e in history['events'] if e['id'] == args.event), None)
                if position is None:
                    raise ValueError('unknown event')
            print(canonical(evidence_record(history, position, args.source)))
        elif args.command == 'manifest-evidence':
            print(canonical(comparison.manifest_evidence(comparison.load_bundle(args.bundle), args.source)))
        elif args.command == 'bundle':
            bundle = comparison.create([load(path) for path in args.histories], args.manifest)
            check_bundle_output(bundle, args.output)
            save(args.output, canonical(bundle)+'\n', args.histories+[args.manifest])
            print(canonical({'runs': len(bundle['runs']), 'orphans': len(bundle['orphans']), 'revision': bundle['revision']}))
        elif args.command == 'compare':
            bundle = comparison.load_bundle(args.bundle)
            if args.format == 'html' and not args.output:
                raise ValueError('HTML requires output')
            body = (view.comparison_html if args.format == 'html' else view.comparison_text)(bundle, args.run, args.at)
            if args.output:
                check_bundle_output(bundle, args.output)
                save(args.output, body, [args.bundle])
            else:
                print(body, end='')
        elif args.command == 'annotate':
            bundle = comparison.load_bundle(args.bundle)
            updated = comparison.annotate(bundle, args.run, args.events, args.text, args.hypothesis,
                                          args.counterevidence, args.status, args.model, args.method_version)
            check_bundle_output(updated, args.output)
            save(args.output, canonical(updated)+'\n', [args.bundle])
            print(canonical({'annotations': len(updated['annotations']), 'revision': updated['revision']}))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError):
        # Never echo exception messages: they can contain source paths or JSON fragments.
        print('replay: operation failed (input, version, position, policy, or output unavailable)', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

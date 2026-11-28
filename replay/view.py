"""Static HTML and text evidence views; logs remain inert text."""
from datetime import datetime
from html import escape
import json
from copy import deepcopy
from .state import reconstruct


def text(history, position=None):
    state = reconstruct(history, position)
    lines = [f"revision {history['revision']} | position {state['position']}/{len(history['events'])}",
             'Observation: observed records only; clocks unverified; cost/verification/acceptance not observed.',
             json.dumps(state, ensure_ascii=False, sort_keys=True), 'Timeline:']
    for event in history['events']:
        origin = event['evidence'][0]
        lines.append(f"{event['position']:5} {event['occurred_at'] or 'time missing'} {event['kind']} "
                     f"{event['id']} | {origin['file']}:{origin['line']} offset={origin['offset']}")
    return '\n'.join(lines)+'\n'


def html(history, position=None):
    state = reconstruct(history, position)
    def pretty(value):
        return escape(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2))
    facts = []
    for group in ('sessions', 'tools', 'files'):
        for key, fact in state[group].items():
            refs = list(fact.get('evidence', []))
            for version in fact.get('versions', []):
                refs.extend(version.get('evidence', []))
            links = ' '.join(f'<a href="#evidence-{r["position"]}">根拠 #{r["position"]}</a>' for r in refs)
            label = fact.get('path') or fact.get('id') or fact.get('actor_id') or key
            status = fact.get('status') or fact.get('phase') or f'記録された版 {len(fact.get("versions", []))} 件'
            facts.append(f'<li>{escape(group)} / {escape(str(label))}: {escape(str(status))} {links}</li>')
    events = []
    last = {}
    for event in history['events']:
        pos = event['position']
        sid = event['source_id']
        occurred = event['occurred_at']
        gap = ''
        if occurred and last.get(sid):
            seconds = (datetime.fromisoformat(occurred)-datetime.fromisoformat(last[sid])).total_seconds()
            if seconds > 0:
                gap = f'記録時刻の差 {seconds:g} 秒（時計未検証、待機・欠落の原因は不明）'
        if occurred:
            last[sid] = occurred
        events.append(f'<li id="event-{pos}"><a href="#evidence-{pos}">#{pos} {escape(event["kind"])}</a> '
                      f'{escape(occurred or "時刻未取得")} <small>{escape(gap)}</small>'
                      f'<details id="evidence-{pos}"><summary>根拠と秘匿済みイベント</summary>'
                      f'<pre>{pretty(event)}</pre><a href="#state">状態へ戻る</a></details></li>')
    return ('<!doctype html><html lang="ja"><meta charset="utf-8">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">'
            '<meta name="viewport" content="width=device-width, initial-scale=1"><title>実行履歴と根拠</title>'
            '<style>body{max-width:1100px;margin:2rem auto;padding:0 1rem;font:16px/1.6 system-ui}'
            'pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f3f5f7;padding:1rem}'
            'li{padding:.5rem;border-bottom:1px solid #ccc}small{display:block}a{color:#1453a0}</style>'
            '<h1>実行履歴と根拠</h1><p>観測済み記録の読み取り専用表示。記録の空白から待機や原因を断定しません。'
            '本文の収集範囲・変換失敗・終了欠落を下に表示します。費用・検証・採否は未取得です。</p>'
            f'<p>履歴改訂 {escape(history["revision"])} / 位置 {state["position"]}/{len(history["events"])}</p>'
            '<p>任意時点への移動: CLI の show --at N を使用（0 は開始前）。各イベントから根拠を開けます。'
            '原記録の再照合は evidence --source FILE --at N。秘匿済みの選択項目のみを表示します。</p>'
            f'<h2 id="state">この位置の状態と観測品質</h2><ul>{"".join(facts)}</ul><pre>{pretty(state)}</pre>'
            '<p>状態内の position は下の同番号の根拠に対応します。ツール成功は検証合格・成果採用を意味しません。</p>'
            '<h2>時間軸</h2><ol>'+''.join(events)+'</ol></html>')


def comparison_data(bundle, run_id=None, position=None):
    from .comparison import aggregate, aggregate_all, differences, run_history
    if position is not None and run_id is None:
        raise ValueError('position requires a run')
    selected = [run_id] if run_id else list(bundle['runs'])
    data = {'revision': bundle['revision'], 'comparison': differences(bundle), 'orphans': bundle['orphans'], 'runs': {}}
    data['totals'] = aggregate_all(bundle, selected, position)
    for rid in selected:
        run = bundle['runs'][rid]
        data['runs'][rid] = {'work_id': run['work_id'], 'conditions': run['conditions'],
                            'outcome': run['outcome'], 'metrics': aggregate(bundle, rid, position),
                            'annotations': [a for a in bundle['annotations'] if a['run_id'] == rid]}
        if run_id:
            h = run_history(bundle, rid, position)
            data['runs'][rid]['state'] = reconstruct(h)
    return deepcopy(data)


def comparison_text(bundle, run_id=None, position=None):
    return json.dumps(comparison_data(bundle, run_id, position), ensure_ascii=False, sort_keys=True, indent=2)+'\n'


def comparison_html(bundle, run_id=None, position=None):
    from .comparison import run_history
    data = comparison_data(bundle, run_id, position)
    def pretty(value):
        return escape(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2))
    def links(value):
        refs = []
        def walk(v):
            if isinstance(v, dict):
                if 'event_id' in v:
                    refs.append(v['event_id'])
                for child in v.values():
                    walk(child)
            elif isinstance(v, list):
                for child in v:
                    walk(child)
        walk(value)
        return ' '.join(f'<a href="#common-{escape(eid, quote=True)}">根拠 {escape(eid)}</a>' for eid in dict.fromkeys(refs))
    rows = []
    for rid, run in data['runs'].items():
        rows.append(f'<section id="run-{escape(rid, quote=True)}"><h2>実行 {escape(rid)}</h2>'
                    f'<p>結果: {escape(str(run["outcome"]["value"]))}（宣言と観測は別）</p>'
                    f'<h3>同じ観測範囲の数量</h3>{links(run["metrics"])}<pre>{pretty(run["metrics"])}</pre>'
                    f'<h3>条件と注釈</h3>{links(run)}<pre>{pretty(run)}</pre></section>')
    evidence = {}
    for rid in data['runs']:
        for e in run_history(bundle, rid)['events']:
            evidence[e['id']] = e
    panels = ''.join(f'<details id="common-{escape(eid, quote=True)}"><summary>根拠 {escape(eid)}</summary><pre>{pretty(e)}</pre></details>'
                     for eid, e in evidence.items())
    return ('<!doctype html><html lang="ja"><meta charset="utf-8">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">'
            '<meta name="viewport" content="width=device-width, initial-scale=1"><title>実行の比較と根拠</title>'
            '<style>body{max-width:1100px;margin:2rem auto;padding:0 1rem;font:16px/1.6 system-ui}'
            'pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f3f5f7;padding:1rem}</style>'
            '<h1>実行の比較と根拠</h1><p>読み取り専用。費用は実請求・推計・観測小計を別々に表示。'
            '未知の費用は0円ではありません。経過時間と処理時間を区別し、時計は未検証です。</p>'
            f'<h2>条件差: {escape(data["comparison"]["mode"])}</h2><p>{escape(data["comparison"]["limits"])}</p>'
            f'{links(data["comparison"])}<pre>{pretty(data["comparison"])}</pre>'
            f'<h2>選択した実行の集計</h2>{links(data["totals"])}<pre>{pretty(data["totals"])}</pre>'+''.join(rows)+
            f'<h2>孤立した記録</h2><pre>{pretty(data["orphans"])}</pre><h2>元ログへの根拠</h2>'+panels+'</html>')

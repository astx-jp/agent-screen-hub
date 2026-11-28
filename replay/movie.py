"""Evidence-linked SVG storyboards and a local, pauseable HTML player."""
from copy import deepcopy
from datetime import datetime
import base64
import hashlib
from html import escape
import math
from pathlib import Path
from .history import canonical, MAX_BYTES
from .segment import bounds, _states
from . import view, REDUCER_VERSION

MAX_FRAMES = 1000
PLAYER = """const cards=Array.from(document.querySelectorAll('.frame'));
const choose=document.getElementById('position'), rate=document.getElementById('speed');
let index=0,timer=null,remaining=0;
function stop(){clearTimeout(timer);timer=null;document.getElementById('play').textContent='再生';}
function show(n){index=Math.max(0,Math.min(cards.length-1,n));cards.forEach((c,i)=>c.hidden=i!==index);choose.value=index;}
function schedule(){const wait=Math.min(remaining,2147483647);remaining-=wait;
 timer=setTimeout(()=>{if(remaining>0)schedule();else{show(index+1);tick();}},wait);}
function tick(){if(index>=cards.length-1){stop();return;}
 remaining=Number(cards[index].dataset.seconds)*1000/Number(rate.value);schedule();}
choose.onchange=()=>{stop();show(Number(choose.value));};
function start(){if(index===cards.length-1)show(0);tick();document.getElementById('play').textContent='停止';}
rate.onchange=()=>{if(timer!==null){stop();start();}};
document.getElementById('prev').onclick=()=>{stop();show(index-1);};
document.getElementById('next').onclick=()=>{stop();show(index+1);};
document.getElementById('play').onclick=()=>{if(timer!==null)stop();else start();};
show(0);"""


def player(cards, positions, metadata, external_images=False):
    script_hash = base64.b64encode(hashlib.sha256(PLAYER.encode()).digest()).decode()
    options = ''.join(f'<option value="{i}">位置 {pos}</option>' for i, pos in enumerate(positions))
    policy = f"default-src 'none'; script-src 'sha256-{script_hash}'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
    if external_images:
        policy += "; img-src 'self'"
    return ('<!doctype html><html lang="ja"><meta charset="utf-8">'
            f'<meta http-equiv="Content-Security-Policy" content="{escape(policy, quote=True)}">'
            '<meta name="viewport" content="width=device-width, initial-scale=1"><title>区間リプレイ</title>'
            '<style>body{font:16px/1.6 system-ui;margin:2rem;max-width:1200px}pre{white-space:pre-wrap;overflow-wrap:anywhere}'
            '[hidden]{display:none}img{max-width:100%}button,select{font:inherit;margin:.3rem}</style>'
            '<h1 id="state">区間リプレイ（記録の表示のみ）</h1><p>成功は成果採用・検証合格を意味しません。時計未検証。'
            '全レーンに同じ時間変換を適用。無記録区間の原因は不明です。</p>'
            '<button id="prev">前のイベント</button><button id="play">再生</button><button id="next">次のイベント</button>'
            f'<label>移動 <select id="position">{options}</select></label>'
            '<label>再生速度 <select id="speed"><option>0.5</option><option selected>1</option><option>2</option><option>4</option></select></label>'
            f'<details><summary>対象・圧縮・非表示項目・注釈の出所</summary><pre>{escape(canonical(metadata))}</pre></details>'
            + ''.join(cards)+f'<script>{PLAYER}</script></html>')


def timing(history, start, end, speed):
    if type(speed) not in (int, float) or not math.isfinite(speed) or speed <= 0:
        raise ValueError('invalid speed')
    events = history['events'][start-1:end]
    times = [e['occurred_at'] for e in events]
    valid = all(times) and len({(e['source_id'], e.get('source_generation', 0)) for e in events}) == 1 and times == sorted(times)
    durations = [0.5]*(len(events)+1)
    if valid:
        for i in range(1, len(events)):
            durations[i] = (datetime.fromisoformat(times[i])-datetime.fromisoformat(times[i-1])).total_seconds()/speed
    if not all(math.isfinite(d) for d in durations):
        raise ValueError('time transform exceeds representable range')
    return {'mode': 'recorded_clock_unverified' if valid else 'event_steps_not_elapsed_time',
            'speed': speed if valid else None, 'baseline_hold_seconds': 0.5, 'end_hold_seconds': 0.5,
            'original_elapsed_seconds': (datetime.fromisoformat(times[-1])-datetime.fromisoformat(times[0])).total_seconds() if valid else None,
            'omitted_intervals': [], 'durations_seconds': durations,
            'recorded_times': [{'position': e['position'], 'source_id': e['source_id'], 'source_generation': e.get('source_generation', 0), 'occurred_at': e['occurred_at']} for e in events]}


def metadata(history, start, end, speed=1):
    start, end = bounds(history, start, end)
    if end-start+2 > MAX_FRAMES:
        raise ValueError('too many frames; choose a smaller range')
    return {'format_version': 1, 'revision': history['revision'], 'reducer_version': REDUCER_VERSION, 'history_reducer_version': history['reducer_version'],
            'selection': {'start': start, 'end': end, 'baseline': start-1, 'inclusive': True},
            'basis': 'recorded_history', 'supplemental_explanations': [], 'virtual_examples': [],
            'annotation_provenance': 'none', 'policy': deepcopy(history['policy']),
            'state_scope': 'full_prefix', 'time_transform': timing(history, start, end, speed),
            'hidden_items': ['events_after_end', 'body_outside_collection_policy'],
            'included_context': 'all_events_before_start_for_prefix_state_and_evidence',
            'observation': deepcopy(history['sources'])}


def html(history, start=1, end=None, speed=1):
    start, end = bounds(history, start, end)
    meta = metadata(history, start, end, speed)
    cards, positions = [], []
    size = 0
    for i, state in enumerate(_states(history, start, end)):
        pos = state['position']; positions.append(pos)
        refs = ' '.join(f'<a href="#evidence-{n}">根拠 #{n}</a>' for n in range(1, pos+1))
        card = (f'<section class="frame" data-seconds="{meta["time_transform"]["durations_seconds"][i]}"'
                f' id="frame-{pos}"'+(' hidden' if i else '')+f'><h2>位置 {pos}</h2>{refs}'
                f'<pre>{escape(canonical(state))}</pre></section>')
        size += len(card.encode())
        if size > MAX_BYTES:
            raise ValueError('replay exceeds export limit')
        cards.append(card)
    prefix = {**history, 'events': history['events'][:end]}
    evidence = view.html(prefix, end).split('<h2>時間軸</h2>', 1)[1].removesuffix('</html>')
    result = player(cards, positions, meta).removesuffix('</html>')+'<h2>時間軸と根拠</h2>'+evidence+'</html>'
    if len(result.encode()) > MAX_BYTES:
        raise ValueError('replay exceeds export limit')
    return result


def svg(state, meta, lanes, session_lanes):
    pos = state['position']
    texts = [f'<text x="24" y="32">記録の区間リプレイ / 位置 {pos} / {meta["basis"]}</text>',
             '<text x="24" y="60">時計未検証・終了欠落は成功ではありません</text>',
             f'<a href="evidence.html#state"><text x="24" y="88">履歴 {escape(meta["revision"])}</text></a>']
    for i, (key, label) in enumerate(session_lanes):
        phase = state['sessions'].get(key, {}).get('phase', 'not_observed_at_this_position')
        texts.append(f'<text x="24" y="{124+i*56}">{escape(label[:50])}</text>')
        texts.append(f'<text x="24" y="{146+i*56}">状態: {escape(phase)}</text>')
    shift = len(session_lanes)*56
    for i, (key, label) in enumerate(lanes):
        tool = state['tools'].get(key)
        status = tool['status'] if tool else 'not_observed_at_this_position'
        texts.append(f'<text x="24" y="{124+shift+i*56}">{escape(label[:50])}</text>')
        texts.append(f'<text x="24" y="{146+shift+i*56}">状態: {escape(status)}</text>')
        if tool:
            for j, ref in enumerate(tool['evidence'][:2]):
                texts.append(f'<a href="evidence.html#evidence-{ref["position"]}"><text x="{650+j*160}" y="{146+shift+i*56}">根拠 #{ref["position"]}</text></a>')
    anchor = f'event-{pos}' if pos else 'before-events'
    texts.append(f'<a href="evidence.html#{anchor}"><text x="24" y="{150+shift+len(lanes)*56}">該当時点と全根拠へ戻る #{pos}</text></a>')
    details = {'export': meta, 'position': pos, 'state': state,
               'hidden_items_in_visual': ['messages_body', 'files', 'usage', 'tool_evidence_after_first_two', 'labels_after_50_characters'],
               'evidence_target': f'evidence.html#{anchor}'}
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="{190+shift+len(lanes)*56}" viewBox="0 0 1200 {190+shift+len(lanes)*56}">'
            '<rect width="100%" height="100%" fill="white"/>'
            f'<metadata>{escape(canonical(details))}</metadata><g fill="#17202a" font-family="sans-serif" font-size="16">'
            +''.join(texts)+'</g></svg>')


def export(history, output, start=1, end=None, speed=1, protected=()):
    """Create a private new directory. Never runs a converter or overwrites a source."""
    from .__main__ import save
    start, end = bounds(history, start, end)
    meta = metadata(history, start, end, speed)
    target = Path(output).resolve()
    if any(target == Path(p).resolve() for p in protected):
        raise ValueError('output is an input')
    target.mkdir(mode=0o700)  # Existing directories/symlinks are refused.
    size = 0
    def write(name, body):
        nonlocal size
        size += len(body.encode())
        if size > MAX_BYTES:
            raise ValueError('export exceeds size limit')
        save(target/name, body, protected)
    # A selected prefix is explicit; the original revision identifies its parent history.
    prefix = {**history, 'events': history['events'][:end]}
    write('history.json', canonical(prefix)+'\n')
    from .state import reconstruct
    baseline_panel = '<h2 id="before-events">開始前 #0</h2><pre>'+escape(canonical(reconstruct(prefix, 0)))+'</pre>'
    write('evidence.html', view.html(prefix, end).removesuffix('</html>')+baseline_panel+'</html>')
    final = reconstruct(history, end)
    lanes = [(key, str(t['actor_id'])+' / '+str(t['id'])) for key, t in final['tools'].items()]
    session_lanes = [(key, str(t['actor_id'])+' / '+str(t['session_id'])) for key, t in final['sessions'].items()]
    rows, cards, positions = [], [], []
    meta['hidden_items_in_visual'] = ['messages_body', 'files', 'usage', 'tool_evidence_after_first_two', 'labels_after_50_characters']
    for i, state in enumerate(_states(history, start, end)):
        pos = state['position']; positions.append(pos)
        filename = f'frame-{i:05d}.svg'
        write(filename, svg(state, meta, lanes, session_lanes))
        refs = [{'event_id': e['id'], 'position': e['position'], 'evidence': deepcopy(e['evidence'])} for e in history['events'][max(0,pos-1):pos]]
        rows.append({'file': filename, 'position': pos, 'revision': history['revision'], 'evidence': refs,
                     'duration_seconds': meta['time_transform']['durations_seconds'][i],
                     'state_evidence': {'history': 'history.json', 'prefix_end': pos}})
        anchor = f'event-{pos}' if pos else 'before-events'
        cards.append(f'<section class="frame" data-seconds="{rows[-1]["duration_seconds"]}"'+(' hidden' if i else '')+
                     f'><h2>位置 {pos}</h2><img src="{filename}" alt="位置 {pos} の観測状態">'
                     f'<p><a href="{filename}">SVG内の根拠リンクを開く</a> / '
                     f'<a href="evidence.html#{anchor}">元履歴の該当時点</a></p></section>')
    write('manifest.json', canonical({**meta, 'frames': rows})+'\n')
    write('index.html', player(cards, positions, meta, True))
    return {'frames': len(rows), 'bytes': size, 'revision': history['revision'], 'format': 'svg_sequence_html'}

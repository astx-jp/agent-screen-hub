#!/usr/bin/env python3
"""PreToolUse(Bash) guard: bridged なセッションが共有 remote-control ホスト
(RC_NAME / claude-remote-control daemon / そのpid) を kill/再起動して
自分の /rc を切るのを防ぐ。

判定:
  - bridged: このフックの祖先 claude プロセスの argv に "--remote-control" または
    "remote-control --name"（＝rc作業窓 or 常駐ホスト自身）が含まれる。
  - targets_host: コマンドが RC_NAME ホスト / claude-remote-host /
    launchctl での claude-remote-control|rc-spawner 操作 / 現行ホストpid の kill を狙う。
両方成立でのみ deny。非 bridged（素のローカル窓）は素通し＝正規の復旧経路を残す。
rc kill <child> や pkill -f "remote-control --name <child≠RC_NAME>" は誤爆しない。

限界: /remote-control をセッション内から対話的に有効化した素の claude は argv に
フラグが出ないため bridged 判定を漏らす（rc 起動窓なら確実に効く）。

RC_NAME(ホスト表示名)と launchd label 接頭辞はユーザー固有値なので、
sc.conf（旧 wk.conf にフォールバック）の RC_NAME と $USER から自動導出する(bin/_lib.sh の
LABEL_PREFIX 導出規則と同じ: com.$(USERの英数字以外を'-'に置換))。
"""
import sys, os, json, re, subprocess


def _load_rc_name():
    """ホストと同じ設定優先順位で RC_NAME を解決する。"""
    conf_dir = os.environ.get("WK_CONF_DIR", os.path.expanduser("~/.config/wk"))
    new_path = os.environ.get("SC_CONF_FILE") or (os.path.join(conf_dir, "sc.conf") if os.environ.get("WK_CONF_DIR") else os.path.expanduser("~/.config/sc/sc.conf"))
    conf_path = new_path if os.path.isfile(new_path) else os.path.join(conf_dir, "wk.conf")
    # Trust host-current only if the PID still runs this named host.
    try:
        with open(os.path.expanduser("~/.local/share/claude-remote-control/host-current")) as f:
            state = dict(line.rstrip("\n").split("=", 1) for line in f if "=" in line)
        pid, host = state.get("pid", ""), state.get("host", "")
        if pid.isdigit() and host and "\n" not in host:
            cmd = subprocess.run(["ps", "-o", "command=", "-p", pid],
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=3).stdout
            if re.search(r'(?:^|\s)remote-control\s+--name\s+' + re.escape(host) + r'\s+--debug-file(?:\s|$)', cmd) or re.search(r'(?:^|\s)remote-control\s+--name\s+' + re.escape(host) + r'\s*$', cmd):
                return host
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    if os.environ.get("CLAUDE_RC_NAME"):
        return os.environ["CLAUDE_RC_NAME"]
    if os.path.isfile(conf_path):
        try:
            result = subprocess.run(
                ["/bin/bash", "-c", '. "$1" >/dev/null 2>&1; printf "%s" "${RC_NAME:-}"', "bash", conf_path],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=3,
            )
            if result.stdout:
                return result.stdout
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        return subprocess.run(["hostname", "-s"], capture_output=True, text=True,
                              timeout=3).stdout.strip() or "localhost"
    except Exception:
        return "localhost"


def _label_prefix():
    user = os.environ.get("USER") or os.environ.get("LOGNAME") or "user"
    return "com." + re.sub(r"[^a-zA-Z0-9\n]", "-", user)


RC_NAME = _load_rc_name()
LABEL_PREFIX = _label_prefix()


def _ps(field, pid):
    try:
        return subprocess.run(["ps", "-o", f"{field}=", "-p", str(pid)],
                              capture_output=True, text=True, timeout=3).stdout.strip()
    except Exception:
        return ""


def is_bridged():
    pid = os.getppid()
    for _ in range(30):
        if not pid or pid <= 1:
            break
        cmd = _ps("command", pid)
        if "--remote-control" in cmd or "remote-control --name" in cmd:
            return True
        nxt = _ps("ppid", pid)
        pid = int(nxt) if nxt.isdigit() else 0
    return False


def host_pids():
    pids = []
    try:
        out = subprocess.run(["pgrep", "-f", f"remote-control --name {RC_NAME}"],
                             capture_output=True, text=True, timeout=3).stdout.split()
        pids += [p for p in out if p.isdigit()]
    except Exception:
        pass
    if not pids:  # pgrep が空を返す環境向けフォールバック
        try:
            out = subprocess.run(["ps", "-axww", "-o", "pid=,command="],
                                 capture_output=True, text=True, timeout=4).stdout.splitlines()
            for line in out:
                if f"remote-control --name {RC_NAME}" in line or "claude-remote-host" in line:
                    m = re.match(r"\s*(\d+)", line)
                    if m:
                        pids.append(m.group(1))
        except Exception:
            pass
    return pids


HOST_TOKENS = (
    "claude-remote-host",                        # 常駐ホスト起動スクリプト
    RC_NAME.lower(),                              # remote-control --name <RC_NAME>
    f"{LABEL_PREFIX}.claude-remote-control",       # LaunchDaemon/LaunchAgent識別子
    f"{LABEL_PREFIX}.rc-spawner",                  # rc-spawner LaunchAgent
    "claude-remote-control",                      # 上記の短縮/パス断片
    "rc-spawner",
)


def _split_segments(cmd):
    """`;` `&&` `||` `|` 改行 でコマンドを分割する（クォート内は区切らない）。
    完全なシェル文法ではないが、この guard の目的には十分な精度。"""
    segments = []
    buf = []
    quote = None
    i = 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if quote:
            buf.append(ch)
            if ch == quote and cmd[i - 1:i] != "\\":
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch in ("\n", "|", ";") or (ch == "&" and cmd[i:i + 2] == "&&") or (
                ch == "|" and cmd[i:i + 2] == "||"):
            if ch in ("&", "|") and cmd[i:i + 2] in ("&&", "||"):
                i += 2
            else:
                i += 1
            segments.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
        i += 1
    segments.append("".join(buf))
    return [s.strip() for s in segments if s.strip()]


def _tokenize(segment):
    try:
        import shlex
        return shlex.split(segment, posix=True)
    except Exception:
        return segment.split()


def _segment_targets_host(segment):
    """1コマンド分（パイプ/`;`/`&&`等で区切った1片）だけを見て判定する。
    「実際に実行される動詞・その直接の引数」だけを見るので、grep/findの検索
    パターン文字列や無関係な引数に host_tokens/kill 等の文字列が偶然含まれて
    いても誤爆しない。"""
    tokens = _tokenize(segment)
    if not tokens:
        return False
    # sudo 等の前置コマンドを読み飛ばす
    idx = 0
    while idx < len(tokens) and tokens[idx] in ("sudo", "command", "exec"):
        idx += 1
    if idx >= len(tokens):
        return False
    verb = tokens[idx].rsplit("/", 1)[-1].lower()

    if verb in ("kill", "pkill", "killall"):
        args = tokens[idx + 1:]
        args_low = [a.lower() for a in args]
        if any(any(t in a for t in HOST_TOKENS) for a in args_low):
            return True
        # 現行ホスト pid を直接指定している場合
        for a in args:
            a_clean = a.lstrip("-")
            if a_clean.isdigit() and a_clean in host_pids():
                return True
        return False

    if verb == "launchctl":
        args = tokens[idx + 1:]
        if not args:
            return False
        subcmd = args[0].lower()
        if subcmd not in ("kickstart", "bootout", "stop", "remove", "unload"):
            return False
        rest_low = " ".join(args[1:]).lower()
        return any(t in rest_low for t in HOST_TOKENS)

    return False


def targets_host(cmd):
    """破壊的動詞(kill/pkill/killall、または launchctl の
    kickstart/bootout/stop/remove/unload)が、実際に共有ホストを対象にしている
    時だけ True。コマンド全体を1つの文字列として正規表現マッチするのではなく、
    `;`/`&&`/`|`/改行で区切った各コマンド片ごとにトークン化し、「その片の動詞と
    直接の引数」だけを見る。これにより、無関係な行にあるホスト名っぽいパス断片
    や、grep/findの検索パターン文字列に "kill"/"rc-spawner" 等が偶然含まれる
    ケースを誤検知しない。"""
    try:
        for segment in _split_segments(cmd):
            if _segment_targets_host(segment):
                return True
        return False
    except Exception:
        # パース処理自体が想定外に失敗した場合は、安全側に倒して
        # 旧来のナイーブな全文正規表現チェックにフォールバックする。
        low = cmd.lower()
        destructive = bool(re.search(r"\b(kill|pkill|killall)\b", low)) or (
            "launchctl" in low and re.search(r"kickstart|bootout|kill|stop|remove|unload", low))
        if not destructive:
            return False
        if any(t in low for t in HOST_TOKENS):
            return True
        if re.search(r"\b(kill|pkill)\b", low):
            for p in host_pids():
                if re.search(r"(?<!\d)" + re.escape(p) + r"(?!\d)", cmd):
                    return True
        return False


def main():
    try:
        data = json.load(sys.stdin)
    except Exception:
        sys.exit(0)
    if data.get("tool_name") != "Bash":
        sys.exit(0)
    cmd = (data.get("tool_input") or {}).get("command", "")
    if not cmd or not targets_host(cmd):
        sys.exit(0)
    if not is_bridged():
        sys.exit(0)  # 素のローカル窓 = 正規の復旧経路。通す。
    reason = (f"🚫 bridged セッションから remote-control ホスト({RC_NAME}/claude-remote-control)を "
              "kill/再起動すると自分の /rc が切れます。ホスト再起動は素のローカルターミナル(非 bridged)"
              "から実行してください。詳細: memory remote-control-daemon-401-stale-token")
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}))
    sys.exit(0)


main()

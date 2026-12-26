# Agent Screen Hub command reference

For agents running `sc` and people configuring or operating it from the shell.

[User guide](guide.md) · [Overview](../README.md) · [日本語](commands.ja.md)

## Installation

The current target is **macOS**, with GNU screen, Python 3.11 or later, and the CLIs you intend to use installed
and authenticated. The supported agent names are `claude`, `codex`, `agy` (Antigravity CLI), and `gemini` (Gemini CLI).

Choose `agy` for a personal Google login with free access or a Google AI Pro or Ultra plan.
Choose `gemini` for a paid Gemini API key. Gemini CLI also supports organizational Code Assist licenses and Vertex AI.
See the [Gemini CLI README](https://github.com/google-gemini/gemini-cli).

### From source

Git is also required. Clone the public repository and run each installer mode separately:

```sh
git clone https://github.com/astx-jp/agent-screen-hub.git
cd agent-screen-hub
./install.sh
./install.sh --link
export PATH="$HOME/.local/bin:$PATH"
```

Add the same `export PATH` line to your shell startup file (`~/.zshrc` for interactive zsh) for future terminals.
Ensure the Claude Code session that calls `sc` also has this PATH. Keep the clone in place: the links point into it.

- `./install.sh` copies missing configuration examples to `~/.config/sc/`,
  and generates review copies of launchd plists in `~/.config/sc/launchagents/`. It does not register a background job.
  Existing configuration is preserved.
- `./install.sh --link` links the shipped commands into `~/.local/bin/`. Existing entries are backed up as `.orig`;
  if that backup already exists, the installer refuses to replace the entry. Check its output.
- No project registration is needed for `sc run --dir .`. `~/.config/sc/projects.conf` is for named project shortcuts.
  If Claude is installed outside `~/.local/bin/claude`, set `export WK_CLAUDE_BIN="/absolute/path/to/claude"`
  in `~/.config/sc/sc.conf`.

Not needed when you wait for `sc run` to finish in the terminal, **required for `sc run --detach`**.
From the cloned repository, enable the spawner:

```sh
./install.sh --load-agent
```

`--load-agent` writes the spawner plist to `~/Library/LaunchAgents/` and registers it with launchd for your logged-in
user, without sudo. The spawner handles detached job requests; it does not enable Claude Remote Control.
An already running job is left alone.

An existing spawner keeps running the code it started with. After updating sc (`git pull` or `brew upgrade`),
restart it while no detached job or session launch is in progress; `--load-agent` does not restart a running job.
Find the label, then restart that job:

```sh
launchctl list | grep spawner
launchctl kickstart -k "gui/$(id -u)/<label>"
```

The label is normally `com.<user>.sc-spawner`. Named sessions that are already running are separate processes and
continue. `FAIL bad-name` for a detached run means that the running spawner still needs this restart.
For the system LaunchDaemon, use `sudo launchctl kickstart -k "system/<label>"`.

#### CLI paths for background jobs

The spawner uses a fixed PATH (`~/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin`),
so CLIs installed through nvm or similar tools may be available in your terminal but unavailable to `--detach`.
Set absolute paths in `~/.config/sc/sc.conf`, for example:

```sh
export WK_CLAUDE_BIN="/absolute/path/to/claude"
export WK_CODEX_BIN="/absolute/path/to/codex"
export WK_AGY_BIN="/absolute/path/to/agy"
export WK_GEMINI_BIN="/absolute/path/to/gemini"
```

Set the paths for the CLIs you use. All four variables also select the executables for direct runs.

For an npm CLI whose script uses `#!/usr/bin/env node`, the Node runtime must also be available to the spawner.
If Node is outside its PATH, create an executable wrapper and point `WK_GEMINI_BIN` at it (adjust both paths):

```sh
#!/bin/sh
exec /absolute/path/to/node /absolute/path/to/gemini "$@"
```

Save the wrapper, make it executable with `chmod +x`, and set `WK_GEMINI_BIN` to its absolute path.

### Homebrew

Once the `astx-jp/homebrew-tap` repository is published, add and trust the tap before installing its formula.

```sh
brew tap astx-jp/tap
brew trust astx-jp/tap
brew install agent-screen-hub
sc setup
```

`sc setup` renders plists in `~/.config/sc/launchagents` for review. Only `sc setup --load-agent` places
the spawner in `~/Library/LaunchAgents` and registers it. See [the release guide](release-packaging.md).

### Python for named Codex sessions

Named Codex sessions require `websockets >= 12`. Create a virtual environment with Python 3.11 or later.
For the Homebrew installation, use `"$(brew --prefix python@3.13)/bin/python3.13"` in place of `python3` below.

```sh
python3 -m venv "$HOME/.local/share/sc/venv"
"$HOME/.local/share/sc/venv/bin/python" -m pip install 'websockets>=12'
```

Set `export WK_PYTHON3="$HOME/.local/share/sc/venv/bin/python"` in the configuration file you use
(`~/.config/sc/sc.conf` by default). Both `sc` and the `sc-req` client use this setting.

## Run a task with sc run and sc result

Run from the project directory. This example asks Codex for a review without edits:

```sh
sc run codex --dir . - <<'TASK'
Review this project's error handling. Report concrete problems and their file locations. Do not edit files.
TASK
```

`sc run` accepts a prompt through standard input (`-`) or `--prompt-file FILE` and prints one JSON object.
The result includes `id`, `agent`, `status`, `result`, `structured`, and `session_id`.
The `result` field contains the final text. Check `status` and the command's exit code before using it.

Use `--timeout SECONDS` to bound the run (default: 1,800 seconds), or `--model NAME` to pass a model to the chosen CLI.
For structured output, `--schema FILE` accepts a JSON Schema file. Gemini receives the schema as a prompt instruction;
`sc run` parses its response as JSON but does not validate it against the schema.

### Account selection and exit codes

Completed runs can report `ok`, `error`, `timeout`, `limit`, `interrupted`, or `verify_failed`.
`sc run` uses the same account as the caller by inheriting `CLAUDE_CONFIG_DIR` and `CODEX_HOME`. With `--detach`,
it uses the default account. It has no account-selection option and does not use the account setting in `projects.conf`.

`sc run` exits with 0 on success, 1 on failure or interruption, 3 on an admission limit, or 124 on timeout.

With `--verify CMD`, sc runs the command in `--dir` after the agent succeeds. Verification requires macOS sandbox-exec and uses a read-only checkout, private HOME and TMPDIR, and a minimal environment. An ordinary nonzero exit sends the output tail to the same conversation for a fix. Verification stops without asking for a fix after a sandbox startup failure, a timeout, exit code 126 or 127 (command not executable or not found), or exit code 137 or 143 (process killed). Exit codes 126 and 127 mean that a tool is missing from the verification environment or that the change calls a command that does not exist. sc cannot tell which, so it reports both possibilities in `verify[].problem`. Codex and Gemini run read-only without `--auto`, so verification also stops there; add `--auto` to allow fixes. Claude and agy are asked for a fix either way, but without `--auto` they can edit only what your own settings allow. `--fix-rounds` accepts 0 through 2 (default 2). Each agent turn and verification has its own timeout. Check `verify[]` for exit codes, timeout flags, decisions and logs. Unsuccessful verification gives `status=verify_failed`. Detached verification requires a spawner that has been restarted since sc was updated to a version with `--verify`. `turn_usage[]` holds the usage of each agent turn and `usage_total` their sum. `verify_scratch` appears only when the temporary folder used for verification could not be removed. It holds the folder's path, and you can delete the folder once nothing is using it.

The verification command cannot do the following. Most of these failures look like ordinary nonzero exits and can lead to a fix request, so choose a command that works within these limits.

- Write outside HOME and TMPDIR. Both start empty for each attempt.
- Read files outside `--dir`, other than system folders, `/opt/homebrew`, `/usr/local` and the repository's `.git`. Git's own files in it, including those of the original repository behind an `--auto` worktree, can be read but not changed. Worktrees and other files inside a bare repository's folder stay unreadable, though the names directly in that folder can be listed.
- Use git on the repository when `--dir` is a subfolder of it, or when a worktree is stored inside one of Git's own folders, such as `worktrees/`. `verify[].git_unavailable` then gives the reason. If the command exits with 0 although a `git` that it found through PATH failed, verification does not pass and stops with `verify_failed`. Failures in a repository that the command itself created in TMPDIR do not count. sc decides this by the repository that git was told to use, including through `-C`, `--git-dir` and `GIT_DIR`. A failed `clone`, `fetch`, `pull`, `push`, `ls-remote`, `remote` or `submodule` with exit code 128 or higher always counts, because it can read another repository. `git pull` can exit with 1 when it cannot read a repository, and that failure does not count. A git called by its absolute path is not checked.
- Use the network, including listening on localhost.
- Run setuid programs such as `ps`.
- Find tools outside the fixed PATH `/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin`. Tools installed through nvm and similar managers are not found.
- With `--auto`, use untracked files such as `node_modules`, because they are not copied to the worktree.

**Comparing agent-wk suites (trial)**. Use a trusted runner outside the candidate tree. Check the extracted base and its full commit ID, then run `tests/verify.sh --root DIR --record FILE --base REV` once. Choose a new file outside the candidate. A successful recording can include existing failures. Compare with `tests/verify.sh --root DIR --baseline FILE --base REV --report NEW_FILE` or add `--verify tests/verify.sh --verify-baseline FILE --verify-base REV --fix-rounds 0` to sc run. That exact command name selects the runner's pinned driver.

Like `tests/run-all.sh`, the comparison covers `test_wk_*.sh` and `test_*.py`. Exit codes are 0 for a passing comparison, 1 for repair candidates and 2 for a hold. Missing baselines or tests, new skips, inconsistent retries and incompatible environments cause a hold. The suite requires working ps inside the sandbox and the Command Line Tools. The report and `verify[]` always list the test files that differ from the baseline in `changed_tests`, even when the comparison passes. Review those files, because a weakened test also passes.

When the candidate contains `tests/test_wk_verify.py` or `tests/test_wk_run.py`, a change to any of these files always causes a hold, even if every test passes: `bin/sc`, `bin/sc-run.py`, `bin/sc-spawner.sh`, `bin/sc_verify.py`, `bin/sc-admission.py`, `bin/wk-common.sh`, `tests/verify.sh`. Changing either of those two test files stops the comparison before any test runs.

There is no automatic unsandboxed retry. To permit repairs, use `--auto`, a positive fix limit and one `--verify-fix ID` per authorized test. Only unchanged tests that passed at base and then failed identically three times qualify.

`sc result` exits with 0 only when every requested result is `ok`; otherwise it exits with 1, including while jobs run.

### Notifications for waits and completed runs

Notifications are off by default. To turn them on, set `WK_NOTIFY_EVENTS=1` in `~/.config/sc/sc.conf`.
If you have no `sc.conf` and only the legacy `~/.config/wk/wk.conf`, you can set it there instead.

- **Wait notifications** cover named Claude sessions only, such as those started with `sc new`. You are notified when
  the session stops for a choice, a permission request, or requested input. Codex, agy, and Gemini sessions do not
  send wait notifications. Check them with `sc status`.
- **Completion notifications** are sent when `sc run` finishes, for every agent and with or without `--detach`.
  They include the `sc result` command that retrieves the result.

You are notified once while the same state continues, and again when the session enters a wait again.

Notifications appear as macOS notifications. If your copy of `config/sc.conf.example` has `NOTIFY` and Slack
settings, `NOTIFY` selects `slack`, `macos`, or `both`.

To turn notifications off, set `WK_NOTIFY_EVENTS=0`. If you only delete the line, a running spawner or session can keep
the earlier value and continue to notify. Failed deliveries are recorded in `~/.local/share/wk-spawn/notify.log`,
or in `WK_SPAWN_BASE` if set.

### Check a direct run

From the project directory, this check uses Codex and waits up to two minutes. For Claude Code, use `sc run claude`.

```sh
sc run codex --dir . --timeout 120 - <<'TASK'
Reply with "sc is ready". Do not edit any files.
TASK
```

A successful run returns `status: "ok"` and the answer in `result`. This check runs without a spawner.

### Collect parallel reviews

Create `tasks/code-review.txt` and `tasks/docs-review.txt` with the review instructions first.
Each command below returns a run ID immediately; the spawner executes the jobs independently.
A running spawner with support for `sc run` is required for `--detach`.

```sh
codex_id=$(sc run codex --dir . --prompt-file tasks/code-review.txt --detach |
  python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])')
agy_id=$(sc run agy --dir . --prompt-file tasks/docs-review.txt --detach |
  python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])')
sc result "$codex_id" "$agy_id" --wait 300
```

`sc result` prints a JSON array. An unfinished job has `status: "running"`; call it again to collect the result later.
Submission (`queued`) and a successful spawner launch do not mean the task has finished.
The caller decides how to combine the answers; each conversation stays with its vendor.

### Review weekly requests with sc stats

```sh
sc stats
sc stats --week 2026-12-23
sc stats --week 2026-12-23 --weeks 5 --json
```

The default shows five weeks through the current week, oldest first. The second example shows
the week starting December 21. The third shows five weeks ending with that week. Use a valid
YYYY-MM-DD for `--week` and 1–52 for `--weeks`. Future weeks are rejected. Weeks start at
Monday 00:00 JST (UTC+09:00) and exclude the following Monday. The current week runs through startup time.

The command reads `runs` under `WK_SPAWN_BASE` (default `~/.local/share/wk-spawn` when empty or unset)
without writing to the store. Each run ID counts once. The modification time of `request.json`
estimates the request week. Copies and edits can shift it. Late results update the original
week on the next scan. An empty week means this store has no matching requests.

- The denominator for the OK rate is **all requests**. With 20 requests, 18 results and 13 OK,
  the rate is 65.0%. Missing results can mean pending work or a launch failure. They make the
  rate provisional. Invalid results count separately. Median seconds cover timed OK runs only,
  including verification and repairs.
- Requests with verification fall into first pass, pass after repair, failed (including the
  reported subset ending in `hold`), or other/unresolved. An unverified OK contributes no pass.
  A pass covers only the specified check.
- Token counts include recorded usage from non-OK runs. Verified runs use only `usage_total`.
  Each column shows runs with a value over requests, including runs with incomplete coverage.
  Per-model usage recorded by Gemini CLI is not aggregated and shows a dash.
  A dash means no measurement, distinct from a measured zero. CLIs account for cache differently.
  These figures do not measure charges or quota consumption.

In `--json` (v1), each week's `total`, `agents`, and `groups` (agent × auto × verify) summarize
the same requests. Do not add them together. Unknown group flags and undefined rates, medians
and sums are `null`. The `ok_rate` range is 0–1 and `ok_duration_s.median` is in seconds.
Each column under `tokens` has a `sum` and sample count `n`. The `paired_n` count covers runs
with both input and output.
Check `diagnostics.store` for store-wide counts such as `no_store` and `orphan_result`,
and `diagnostics.period` for issues within the selected weeks. The reader skips symlinks
and special files and limits each JSON file to 16 MiB. Corrupt or skipped records trigger a
warning on stderr and `partial=true` alongside the available data. A successful report exits
0 even if tasks failed. Exit 1 means aggregation failed and 2 means invalid arguments.

## Multiple accounts

If your usual Claude Code login uses `~/.claude`, you can keep it there and use a separate directory for your
own work account. `--config-dir` and the fourth field of `projects.conf` also select the Codex
configuration. The directory selects that account's settings and session history. The project directory
still determines which files you work on. See the [usage notes](../README.md#usage-notes) before connecting at work.

1. In your terminal, create the work configuration directory and sign in with the official Claude CLI.
   Select your work account in the browser, then check the account shown by `auth status`.

   ```sh
   WORK_CLAUDE_CONFIG_DIR="$HOME/.claude-work"
   mkdir -p "$WORK_CLAUDE_CONFIG_DIR"
   CLAUDE_CONFIG_DIR="$WORK_CLAUDE_CONFIG_DIR" claude auth login --claudeai
   CLAUDE_CONFIG_DIR="$WORK_CLAUDE_CONFIG_DIR" claude auth status
   ```

2. From the work project, start a named Claude session with that configuration. The final `.` selects the project.

   ```sh
   sc new db-check-1 --config-dir "$WORK_CLAUDE_CONFIG_DIR" .
   ```

3. To reuse the configuration by name, add a line to `~/.config/sc/projects.conf`. Replace both absolute paths with
   yours. The fourth field selects the Claude configuration directory. When it is set, the optional fifth field
   checks each directory name in the launch path against comma-separated shell patterns. At least one name must
   match. In this example, one directory must be named `work-db`.

   ```text
   work-db|/path/to/work-db|claude|/path/to/.claude-work|work-db
   ```

   Run `sc new work-db` to use that entry. For your usual account, launch with a name that has no configuration
   directory mapped and omit `--config-dir`.

For Codex, sign in separately with `CODEX_HOME` set to the desired directory, then use
`sc new NAME --agent codex --config-dir DIRECTORY PROJECT`. The same directory is used when resuming the session.

Gemini CLI and `agy` reject an explicit `--config-dir`. When the fourth field of `projects.conf` specifies a
configuration directory, they warn, ignore it, and use the default account. On restart or resume, they warn about
the setting and use the account used at launch. Gemini CLI keeps a saved API key in a fixed Keychain item, so a
separate directory does not switch accounts. `agy` has no documented way to change where it stores credentials.

For Claude and Codex, if a nonempty `projects.conf` configuration directory differs from the launch record when
restarting or resuming, sc warns and uses the recorded account.

## Cloud sessions

Cloud sessions use the default Claude CLI login. `sc cloud` has no `--config-dir` option.

From a repository whose `origin` is on GitHub, push the branch you want Claude Code to test. The cloud VM starts
from the pushed code. Uncommitted changes on your Mac stay local.

```sh
sc cloud new test-1 'Run the tests and report any failing cases.'
sc cloud ls
sc cloud send test-1 'Rerun each failing case on its own.'
```

`sc cloud ls` lists the names and URLs recorded on this Mac. Use the name for follow-up messages. To continue
locally, run `sc cloud pull test-1`. It creates a dedicated Git worktree beside the original repository and starts
a named local Claude session there to resume the conversation. To bring back code changes as well, ask the cloud
session to push its working branch before pulling.
The transfer is one-way. Work you do in the local session does not sync back to the cloud session.

## Continue a named session

For this Codex example, first [set up Python for named sessions](#python-for-named-codex-sessions).
Then create a named session and send follow-up instructions.

```sh
sc new review-1 --agent codex .
sc cmd review-1 "Review the error handling. Do not edit files." --wait 30
sc status review-1 --json
sc capture review-1
sc attach review-1
sc kill review-1
sc restart review-1
```

The explicit numbered name `review-1` is used as written. A base name such as `review` is automatically numbered.
Claude Code, Antigravity, and Gemini sessions use GNU screen; Codex sessions use its native app-server daemon.
`sc restart` resumes the conversation bound to that name within the same agent. A session started with `--auto`
stays unattended only when sc can verify that it is still in its dedicated `--auto` worktree. Otherwise it
restarts with normal permissions and prints a warning. A Codex session keeps the access you chose with
`--sandbox`. If an older record does not show whether `--auto` or `--sandbox` granted full access, sc also
restarts it with normal permissions and a warning. If Codex does not apply the requested access, for example
because `sc attach` or a phone still has the conversation open, the restart fails and the record is unchanged.
Close the other client and retry. `sc cmd` likewise refuses to send while the conversation has more access than
the record.
For a running screen session, `sc rename OLD NEW` moves its screen name and local records and sends
Claude Code `/rename NEW`. The running process keeps its original environment. Restart the session under
`NEW` to update its status reporting.

`sc kill`, `sc killall`, and `sc suspend` never answer a permission prompt or a question in a Claude Code session.
They send `/exit` only when the screen shows that keys go to the composer and that it holds no draft. Otherwise they
leave the prompt unanswered and the draft unsent, wait up to 12 seconds, and stop the process. A command that was waiting for permission does not run, and `sc restart`
or `sc resume` continues the conversation from there. `sc archive --apply` skips a session that is waiting for a
choice.

In a Claude Code session, the only prompt that `sc new` and `sc cmd` answer with Yes for you is the folder trust prompt
("Trust this folder?", or "Is this a project you created or one you trust?" in earlier versions). They answer only when
the prompt itself is on screen, not when a conversation quotes it.

In a Claude Code session, `sc cmd` presses Enter only while no selection dialog is on screen, and presses it again or
erases its text only when the screen shows that the text is still in the composer. If a dialog opens before Enter,
`sc cmd` erases its own text, leaves the dialog alone, and exits with an error. If it cannot tell what is on screen, it
sends no keys, exits with an error, and may leave the text in the composer. Check the screen with `sc attach`.

`sc select NAME NUMBER` answers the one dialog that is open: it moves the cursor with the arrow keys and presses Enter
once, after the screen shows the cursor on that option. If the dialog changes to another one on the way, for example
because somebody answered it in another client, it sends no more keys and exits with an error. If another dialog opens
after the answer, it says so and does not answer it.
While the composer holds unsent text, keys go to that text and not to the dialog, so `sc select`, `sc clear-draft`, and
`sc cmd` send nothing and exit with an error. Send or erase the text with `sc attach` first. If a dialog opens over the
text that `sc cmd` has just entered, `sc cmd` does not press Enter, and erases the text only when the composer still holds
exactly that text. A collapsed display such as `[Pasted text #1 +59 lines]` counts as its own only when the visible text
and the number of lines account for the whole message.

`sc status` observes session state. An idle state or an elapsed `sc cmd --wait` is not proof that a task succeeded;
check the response and deliverable. Use `sc run` / `sc result` when you need a completion result in JSON.

For a named Claude Code session, use `sc url NAME` to get its Remote Control link when available.
Return the link and session name to the person who requested the work.

## Schedule from your existing app

Use **Claude Desktop scheduled tasks** or **Codex app Automations** to call `sc run`.
The apps manage the schedule. Agent Screen Hub has no built-in scheduler.

For example, create a task in the app with the project as its working directory and an instruction like this:

> Run `sc run codex --dir . --prompt-file tasks/code-review.txt --timeout 300`.
> Read the JSON result, check its status, and summarize the findings with file locations. Do not edit files.

The app must be able to run `sc` and the vendor CLI and access the project, credentials, and local job records.

## Optional Remote Control features

### Archive finished sessions

To archive a session manually, open [Claude Code on the web](https://claude.ai/code) and choose **⋯ → Archive**
beside the session in the sidebar. To preview local candidates, run `sc rc-archive`. This reads local records only.

Automatic archiving is off by default. To enable it, run `export WK_RC_ARCHIVE=1` in the shell that runs `sc`.
With this setting, `sc kill` and `sc archive --apply` also archive eligible Remote Control sessions.
If archiving fails, both commands still finish with the same result. `sc kill` waits up to 25 seconds for it.
It also enables two commands that use your Claude Code OAuth access token from the macOS Keychain to call
the Claude service API directly.

- `sc rc-archive --check-remote` checks the candidates' remote status without changing it.
- `sc rc-archive --apply` archives eligible sessions.

For scheduled archiving, register the stale-sweep LaunchAgent separately. It runs `sc stale --probe --apply`
when loaded and every 15 minutes. With `WK_RC_ARCHIVE=1` it also runs `sc rc-archive --apply`.

1. Find the generated `com.<user>.sc-stale-sweep.plist` in `~/.config/sc/launchagents/`.
2. Create `~/Library/LaunchAgents/` and the log directory `~/.local/state/wk-stale-sweep/` with `mkdir -p`.
   If the plist is missing from `~/Library/LaunchAgents/`, copy it there under the same name. Edit the installed
   file. In its `EnvironmentVariables` dictionary, set `<key>WK_RC_ARCHIVE</key>` to `<string>1</string>`.
3. In a terminal on the logged-in Mac, set `plist` to the full path of the installed file. If the job is already
   registered, run `launchctl bootout "gui/$(id -u)" "$plist"`. Then run `launchctl bootstrap "gui/$(id -u)" "$plist"`.

## MCP server

`sc-mcp` gives MCP clients access to Agent Screen Hub sessions. It starts only when a client launches it or
you explicitly run or register it. Install `uv` and make it available on the launching process's `PATH`.
`sc-mcp` uses it to install its dependencies on first run. The source installer links `sc-mcp` with `--link`,
and Homebrew releases that include the server provide it on `PATH`.

| Tool | Operation | Changes session state |
| --- | --- | --- |
| `wk_guide` | Read the usage rules sent in the server's connection instructions | No |
| `wk_status` | `sc status --json` (`brief=false` includes all fields) | No |
| `wk_ls` | `sc ls` | No |
| `wk_capture` | `sc capture` (screen text) | No |
| `wk_cmd` | `sc cmd` (send text or a slash command) | Yes |
| `wk_select` | `sc select` (choose a numbered option) | Yes |
| `wk_new` | `sc-req` (start a named session with an optional initial `prompt`) | Yes |
| `wk_kill` | `sc kill` (graceful exit, with recovery via `sc restart`) | Yes |

### On the same Mac

For a client that supports stdio, configure the absolute path to `sc-mcp` as the command and `stdio` as its
only argument. Use this mode for a trusted local client. It requires no token and opens no network port.

For a client that uses Streamable HTTP, run the server and connect to `http://127.0.0.1:8765/mcp`.

```sh
sc-mcp init-token
sc-mcp serve
```

The token file defaults to `~/.config/sc/mcp-token`, or `mcp-token` in `WK_CONF_DIR` if set. Set
`WK_MCP_TOKEN_FILE` to use a different absolute path. `init-token` creates the file with mode `600`, preserves
an existing file, and leaves the value out of its output. Configure the client to send `Authorization: Bearer <token>`.

### Within your tailnet

Keep `sc-mcp` listening on loopback. Set `WK_MCP_ALLOWED_HOSTS` for the server to the HTTPS hostname
assigned to your Mac, using just the hostname. Run `tailscale serve 8765` on the Mac and connect to the HTTPS
address shown by Tailscale with `/mcp` appended. The MCP client still sends the Bearer token. [Tailscale Serve setup](https://tailscale.com/docs/features/tailscale-serve)

### Cloud clients outside your tailnet

For a trusted client such as Muse that needs a public endpoint and supports Bearer headers, use Tailscale Funnel
to forward HTTPS to the same loopback port. Set `WK_MCP_ALLOWED_HOSTS` for the server to the Funnel hostname.
Run `tailscale funnel 8765` and use the resulting HTTPS URL with `/mcp` appended. Anyone on the internet can
reach this endpoint. Use Funnel only while you need public access. [Tailscale Funnel setup](https://tailscale.com/docs/features/tailscale-funnel)

Store the token as a client secret. A token holder can read sessions and direct agents to act on your Mac under
your account. Session operations are logged to `~/.local/state/wk-mcp/audit.log` (mode `600` on creation).
The log includes metadata such as session names and directories, and records sent messages and prompts by
length. Rejected authentication attempts are counted and logged at most once every 60 seconds.

### Optional background HTTP server

Run `sc-mcp init-token`, then render the templates into a temporary directory with `./install.sh --render-only DIR`
from the source checkout. With Homebrew, run `bash "$hub_dir/install.sh" --render-only DIR` with
`hub_dir="$(brew --prefix agent-screen-hub)/libexec"` and `WK_INSTALL_BIN_DIR="$hub_dir/bin"` set for that command.

Review the generated `com.<user>.sc-mcp.plist`. Set `EnvironmentVariables.WK_MCP_TOKEN_FILE` to the absolute
token path if you use a custom location. Set `EnvironmentVariables.WK_MCP_ALLOWED_HOSTS` if you use an HTTPS
proxy. Make sure the plist's `PATH` includes `uv`. Copy the reviewed plist into `~/Library/LaunchAgents`,
then run `launchctl bootstrap "gui/$(id -u)" "$plist"` with `plist` set to the destination's absolute path.
If you already run this MCP service as a LaunchAgent, continue using that service. Run only one job per port.

Rejected inputs, failed commands, and timeouts are returned as MCP errors (`isError`). Calls to `wk_cmd`,
`wk_select`, and `wk_kill` for the same session run serially.

## Limits and local data

When `CODEX_SANDBOX` is present, `sc new`, `sc run`, and `sc-req` check whether the local state directory is writable.
If denied, run outside the caller's sandbox or configure `sandbox_workspace_write.writable_roots` in Codex.
This check does not verify screen or socket access.
`sc new --agent codex --auto` sets the sandbox for the new Codex session only.

- macOS only today. Linux is planned.
- Install and authenticate each vendor CLI separately. Agent Screen Hub requires no additional account.
- Headless Gemini execution (`sc run gemini`) requires configuring Gemini CLI authentication, for example through
  an environment variable such as `GEMINI_API_KEY` or `~/.gemini/settings.json`.
- Interactive Gemini sessions (`sc new <name> --agent gemini`) also need the authentication method selected; with
  only an environment variable, Gemini CLI stops on its method-selection screen and `sc new` times out. For an API
  key, set `{"security": {"auth": {"selectedType": "gemini-api-key"}}}` in `~/.gemini/settings.json`.
- Permissions differ by CLI. `sc new --agent codex` defaults to workspace-write; `--auto` uses danger-full-access.
  `sc run codex` defaults to read-only; `--auto` uses workspace-write. `sc run gemini` defaults to plan mode and
  `--auto` uses yolo mode. `sc new --agent gemini` leaves the default approval mode to Gemini; `--auto` uses yolo.
  For Claude and Antigravity, `--auto` skips permission prompts.
- `--auto` creates a new detached worktree beside the specified Git repository at its HEAD, and launches there. Uncommitted and untracked files are not copied. If creation fails, the agent is not launched. The worktree remains for the resulting work, and `sc run` includes its path as `worktree` in the result. When `sc run` ends, it removes the worktree if there are no uncommitted changes, no untracked files (including ignored ones), no new commits and no checked-out branch; `worktree` is then `null`. The worktree of an interactive session is not removed once the agent has started. A new `--auto` launch cannot resume an existing session or use `--add-dir`. This separates the working directory; it is not a sandbox restricting access to other paths. For a submodule, the worktree is created beside the outermost superproject. If the launch fails before the agent starts, sc removes the unused worktree, but keeps it if it contains changed, untracked or ignored files, new commits or a checked-out branch. In both cases sc keeps the worktree if any file is marked `skip-worktree` or `assume-unchanged` (including by sparse checkout), because Git does not report changes to such files. The same applies if the folder of an uninitialized submodule is not empty. sc also keeps it, and `worktree` stays in the result, if another `sc run` (queued, running or finished) or a queued or starting `sc new` was given a directory in it, or a session recorded by sc has its working directory or an `--add-dir` directory there, even if that session has ended. A session that `sc new` started but could not register counts too; if those records cannot be listed or read, or one names no directory, sc keeps the worktree. It is not removed later when that job finishes. sc also keeps it if the worktree's reflog was erased, because commits left behind can no longer be found. `sc new` stops a checkout, including its hooks, after 300 seconds; set `WK_AUTO_CHECKOUT_TIMEOUT_SEC` to change this.
- Worktrees of interactive sessions, and `sc run` worktrees that contain work, are not removed when the work ends. Save the result, end the session, and then remove the worktree:

  ```sh
  git -C /path/to/repo worktree list
  git -C /path/to/repo-wk-auto-ID status
  git -C /path/to/repo-wk-auto-ID switch -c my-result
  git -C /path/to/repo-wk-auto-ID add FILE
  git -C /path/to/repo-wk-auto-ID commit
  git -C /path/to/repo worktree remove /path/to/repo-wk-auto-ID
  ```

  The branch and its commits remain in the original repository. Without a branch, commits made in the detached
  worktree can be lost. `git worktree remove` refuses modified or untracked files, but deletes ignored files.
  Add `--force` only to discard the remaining changes.
- Detached jobs require a compatible, running spawner. An older spawner can reject run requests;
  restart it after updating sc.
- Prompts, raw output, errors, and results are stored under `~/.local/share/wk-spawn/runs/`.
  Local storage does not prevent the vendor CLI from sending task data to its service.

## What Agent Screen Hub adds to Claude Code

Claude Code already supports [parallel delegation through subagents](https://code.claude.com/docs/en/sub-agents).
It can also call external CLIs through the shell, and the
[Codex plugin](https://github.com/openai/codex-plugin-cc) already supports reviews and delegation from Claude Code.

| Work | Claude Code alone | With Agent Screen Hub |
| --- | --- | --- |
| Use your own personal and work accounts | Select a Claude configuration directory at launch | [Save the account choice with a project name](#multiple-accounts) |
| Continue a cloud task on your Mac | Start a cloud session and resume it locally with Claude Code | [Send follow-ups by name and pull the session into a dedicated worktree](#cloud-sessions) |
| Run Claude tasks in parallel | Split the work inside the original session with subagents or Agent Teams | [Start an independent named session for each task. It stays running after the original session closes, and you can open it by name from the Claude apps](#continue-a-named-session) |
| Jobs for another vendor's CLI | Call that CLI and handle its output | `sc run` with a common JSON result for each supported CLI |
| Collect external CLI jobs later | Arrange job tracking and result storage | Run IDs and `sc result` for detached jobs |

For example, your existing Claude Code conversation can request independent code and documentation reviews,
read both results, and use them to revise its answer. You keep the conversation in the app you already use.
Any agent with permission to execute the local `sc` command can use the same interface, including Codex.
The app's shell access and sandbox permissions still apply.

## License

[MIT](../LICENSE). Copyright (c) 2026 astx-jp.

# Agent Screen Hub user guide

While working in Claude Code or Codex on your Mac, you can ask another agent to review your changes.
The agent in your original conversation runs `sc` and brings the findings back to you.

[Overview](../README.md) · [日本語](guide.ja.md) · [Command reference](commands.md)

## Preparation

### Install the tool and sign in to the CLIs

You need macOS, GNU screen, and Python 3.11 or later. On your Mac, install the CLI for the agent you talk to and each
agent you plan to ask for help. Sign in to each with your own account. You can delegate to Claude Code, Codex,
Antigravity CLI (agy), or Gemini CLI. For Claude Code, run `claude auth login` in a terminal. For Codex, run
`codex login`.

Once the Homebrew tap is published, you can install Agent Screen Hub from a terminal on your Mac.

```sh
brew tap astx-jp/tap
brew trust astx-jp/tap
brew install agent-screen-hub
sc setup
```

You can also install from a source checkout. This requires Git.
For named Codex sessions, add `websockets >= 12` to your Python environment
with either installation method. [Source installation](commands.md#from-source) ·
[Python setup for Codex](commands.md#python-for-named-codex-sessions)

You can now ask for a single reply and wait for it. To send jobs to the background and collect the answers later,
register the background process (the spawner). Use `sc setup --load-agent` for Homebrew or `./install.sh --load-agent`
from the cloned repository for a source installation.

#### CLI paths for background jobs

If a CLI works in your terminal but a background job cannot find it, check that the spawner can find both the CLI and
the Node executable it needs. For example, if you installed Gemini through nvm, replace `/absolute/path/to/node`
in the wrapper with your Node path and point `WK_GEMINI_BIN` at that wrapper.
[Background configuration examples](commands.md#cli-paths-for-background-jobs)

### Prepare another account

**Named Claude Code and Codex sessions** support separate personal and work accounts. Account switching is unavailable
for Gemini CLI and agy. Each account has its own settings and conversation history. The project you choose determines
which files the agent can read or write.

Keep your usual login and create a configuration directory for work. For Claude Code, run the following in a terminal,
choose your own work account in the browser, and check the account shown by the last command.

```sh
mkdir -p "$HOME/.claude-work"
CLAUDE_CONFIG_DIR="$HOME/.claude-work" claude auth login --claudeai
CLAUDE_CONFIG_DIR="$HOME/.claude-work" claude auth status
```

For Codex, use a separate login directory in the same way.

```sh
mkdir -p "$HOME/.codex-work"
CODEX_HOME="$HOME/.codex-work" codex login
CODEX_HOME="$HOME/.codex-work" codex login status
```

Tell your agent which configuration directory and project to use. You can register a name for a combination you use often.
[Account setup and launch directory restrictions](commands.md#multiple-accounts)

### Teach your agent to use sc

**Claude Code** has an optional plugin with two skills. The `sc` skill covers everyday operations, and `sc-recovery`
helps diagnose session ID and lock problems. Install the `sc` executable separately. If you have a source checkout,
start Claude Code in your project and point it at the bundled plugin (replace the example path).

```sh
claude --plugin-dir /path/to/agent-screen-hub/plugins/agent-screen-hub
```

Once the marketplace is published, you can install the same plugin from a Claude Code conversation
(version 2.1.275 or later). The plugin supplies the skills. `sc new` supplies session hooks at startup.

```text
/plugin install agent-screen-hub --marketplace astx-jp/agent-screen-hub
```

**For Codex or another agent with shell access on your Mac**, paste the command reference link into the conversation
along with the following request. The agent needs access to `sc` and the project. [Command reference](commands.md)

> Please read this reference. When I ask you to delegate work in this project, use sc on my Mac.

## Quick start

Open your project in Claude Code or Codex and send this message in your usual conversation.
To have Claude Code review the change, substitute “Claude Code” for “Codex” in the request.

> Use sc to ask Codex to review my current diff. Leave the files unchanged. If any behavior needs a test,
> tell me which file it affects and why, here in this conversation.

The review comes back to the same conversation. You can also ask the agent to distinguish a review with no findings
from one that failed to run.

## What to ask for

### Look up a count with your work account

> Use the Claude Code session registered as work-db for my work account. Count the projects it can see.
> Save just the count in db-check.md in the folder approved for sharing, and tell me where you saved it.

For a follow-up, ask “In the same work-db conversation, check what period the count covers.” Use a named session
to select an account. A one-off `sc run` normally inherits the caller's account. A detached run uses the default
account. [Accounts and run modes](commands.md#account-selection-and-exit-codes)

### Test in the cloud and investigate on your Mac

> Run the tests for this branch, already pushed to GitHub, in a Claude Code cloud VM.
> Rerun each failing case on its own in the same session and tell me what happened.

The cloud VM uses the default Claude CLI login and the pushed code. Uncommitted changes on your Mac stay local.
To bring back both the conversation and the code, ask “Have the cloud session push its working branch, then bring
the conversation into a dedicated worktree on my Mac.” Continue in that worktree. The transfer is one-way.

### Ask for two reviews in parallel

> Ask Codex to review the code's error handling and Antigravity to check the README instructions. Leave the files
> unchanged. When both reviews finish, summarize each agent's findings here.

For this example, sign in to both CLIs and register the spawner first. Each agent works in its own conversation
while you continue in yours.

### Schedule a review in your usual app

Create a scheduled task in Claude Desktop or an Automation in the Codex app. Set the time, choose the project,
and enter the request below. The app manages the schedule and needs access to the CLIs, credentials, project,
and local job records.

> Use sc to have Codex review the current diff. Summarize the findings with file names and leave the files unchanged.
> If the review takes more than five minutes, tell me it timed out.

## Get the result

Ask for a summary in the original conversation. If you need a file, ask the agent to check its contents and report
where it was saved. To collect background work later, ask “Show me the results of the two reviews I requested.”
A job can be accepted or a session can return to its input prompt before anyone has checked the deliverable.

## Join a delegated conversation from the app

To ask follow-up questions directly while Claude Code investigates, request a named conversation at the outset.

> Open a Claude Code conversation named review-1 and ask it to investigate the failing test.
> Send me the conversation name and Remote Control link so I can ask questions there.

Keep your Mac awake and Claude Code running. In the Claude app, sign in to the same account and open the link,
or select the reported name from the conversation list. A question you enter there goes directly to the agent doing
the investigation. The named session can keep running after you close the original conversation.

To send the initial request from your phone, start `claude remote-control` in the project on your Mac. Follow the
displayed link or scan the QR code to open the session in the Claude app, then send the request above.
Keep the Mac awake while connected. [Remote Control connection instructions](https://code.claude.com/docs/en/remote-control)

## Usage notes

- **Use your own accounts.** Sign in to each CLI yourself on your own Mac. Agent Screen Hub is open source and has
  no separate account, server, or service that relays requests for other people. Each CLI provider supplies its
  models and authentication. Its contracts, usage limits, and data handling apply.
- **Check before using a work account.** Confirm that the account, services you access, and where you store or share
  results comply with your organization's policies, contracts, and applicable service terms. Agent Screen Hub
  cannot guarantee compliance.
  [Consumer Terms](https://www.anthropic.com/legal/consumer-terms) · [Usage Policy](https://www.anthropic.com/legal/aup)
  · [Claude Code legal and compliance](https://code.claude.com/docs/en/legal-and-compliance)
- **Your Mac keeps job records.** Session names and their conversation bindings are recorded locally. Prompts, raw
  output, errors, and results are stored in `~/.local/share/wk-spawn/runs/`. Each CLI may send task data to its
  provider's service. [Permissions and local data](commands.md#limits-and-local-data)
- **Automatic archiving is optional.** Remote Control auto-archiving is off by default. When enabled, it calls the
  service API directly with your Claude Code OAuth token from the macOS Keychain.
  [Manual archiving and automation settings](commands.md#optional-remote-control-features)

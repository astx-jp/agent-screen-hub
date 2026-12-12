# Agent Screen Hub

[日本語](README.ja.md) · [User guide](docs/guide.md) · [Command reference](docs/commands.md)
· [GitHub](https://github.com/astx-jp/agent-screen-hub)

From Claude Code or Codex on your Mac, you can ask another agent to work on your project or use a different account
of your own. The agent you ask runs `sc` and brings the result back to your conversation.

## Getting started

Install Agent Screen Hub and the CLIs you plan to use on your Mac, then sign in to each CLI. Claude Code has an
optional skills plugin. For Codex or another agent, share the command reference.
[Installation and login](docs/guide.md#preparation) · [Teach your agent to use sc](docs/guide.md#teach-your-agent-to-use-sc)
· [CLI paths for background jobs](docs/guide.md#cli-paths-for-background-jobs)

MCP clients can connect to Agent Screen Hub using the [optional `sc-mcp` server](docs/commands.md#mcp-server).

Open the project in your usual conversation and ask for a review.

> Use sc to ask Codex to review my current diff. Leave the files unchanged and tell me here which behaviors
> need tests and why.

## Look up a count with your work account

> In the work-db conversation registered for my work account, count the projects the account can see.
> Save just the count in db-check.md in the folder approved for sharing and tell me where you saved it.

Named Claude Code and Codex sessions can use separate personal and work accounts. Account switching is unavailable
for Gemini CLI and agy. [Prepare another account](docs/guide.md#prepare-another-account)

## Ask for tests in the cloud

> Run the tests for this branch, already pushed to GitHub, in a Claude Code cloud VM.
> Rerun each failing case on its own and tell me what happened.

You can keep editing on your Mac. To investigate a failure locally, bring the cloud conversation into a dedicated Git
worktree. [Continue a cloud task on your Mac](docs/guide.md#test-in-the-cloud-and-investigate-on-your-mac)

## Get a result or continue the conversation

For a result, ask for a summary in your original conversation. To ask follow-up questions directly, say
“Open a named Claude Code conversation and send me its connection link.” You can then join it from the Claude app.
[Get the result](docs/guide.md#get-the-result) · [Join from the app](docs/guide.md#join-a-delegated-conversation-from-the-app)

## Usage notes

Use Agent Screen Hub on your own Mac with your own accounts. Before using a work account, check that the account,
services you access, and where you save or share the results comply with organizational policies, contracts,
and applicable service terms.

Prompts, output, errors, and results are saved on your Mac. Each CLI may send task data to its provider.
Remote Control auto-archiving is off by default. When enabled, it calls the service API directly with your OAuth
token from the macOS Keychain. [Data, credentials, and usage notes](docs/guide.md#usage-notes) · [MIT license](LICENSE)

# macOS distribution and releases

The public source repository is `astx-jp/agent-screen-hub` and the tap is `astx-jp/homebrew-tap`. Create and push them only after the release owner approves. The project is MIT licensed, Copyright astx-jp. The formula in `packaging/homebrew/agent-screen-hub.rb` points at the latest released tag and its tarball SHA-256; update both for each new release.

## Release

1. Check the source tree, license, tests and plugin validation. Choose a version, set `plugins/agent-screen-hub/.claude-plugin/plugin.json` to that version, and create a tag such as `v1.0.0` on the intended release commit; push the tag after approval.
2. Obtain the tag archive at `https://github.com/astx-jp/agent-screen-hub/archive/refs/tags/v1.0.0.tar.gz`. Download it to a temporary location and run `shasum -a 256` on the actual downloaded archive. Verify the tag and its contents before using the digest.
3. Copy `packaging/homebrew/agent-screen-hub.rb` to `Formula/agent-screen-hub.rb` in the tap. Replace the URL tag and `sha256` with the exact released version and digest. Run `ruby -c` and review the diff; test the tap install on a disposable macOS environment before publishing the tap update.
4. Push the reviewed tap update after approval. Do not change an already-published tag or archive; issue a new release if its contents need correction.

## Installation and setup

After the repositories and formula are published:

```sh
brew tap astx-jp/tap
brew trust astx-jp/tap
brew install agent-screen-hub
sc setup
# Optional, explicitly register the spawner:
sc setup --load-agent
```

`sc setup` creates missing config examples and renders plists under `~/.config/sc/launchagents` for review, outside the directory that launchd reads at login. `--load-agent` also generates the spawner plist in `~/Library/LaunchAgents` and registers the spawner if no legacy conflict or already running instance is found. A LaunchAgent placed there can also run at a future login. Existing configuration, plists and saved `.new` candidates are preserved; old conflicting jobs cause the new plist to be held for manual review. No job is stopped or removed. Review any existing plist before registering it. The formula uses the stable Homebrew `opt` path in generated plists; after upgrading, inspect any proposed plist changes before applying them.

The formula installs GNU screen and Python 3.13. The selected coding agent CLI and its authentication are separate prerequisites. Codex's native adapter also needs `websockets >= 12` in its selected Python environment; install it in a separate virtual environment, activate it on `PATH` for `sc-req`, and set `WK_PYTHON3` to that environment's Python for `sc`. The plugin supplies skills only; `sc` itself injects its state hooks when starting Claude workers.

The plugin is not yet published. After publication, install `sc` separately, for example via Homebrew above, then run `/plugin install agent-screen-hub --marketplace astx-jp/agent-screen-hub` in Claude Code. The optional plugin contains only skills and does not install `sc` or hooks. Validate locally with both `claude plugin validate --strict .` and `claude plugin validate --strict plugins/agent-screen-hub`.

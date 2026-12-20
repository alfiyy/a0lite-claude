# Claude subscription for A0 Lite
[![A0 Lite Plugin](https://api.agent-zero.ai/lite/plugins/badge.svg?repo=alfiyy/a0lite-claude)](https://www.agent-zero.ai/p/lite/plugins/?repo=alfiyy/a0lite-claude)
## This port was done by claude. I cannot guarantee anything. Use at your own discretion
An A0 Lite plugin that adds the provider `claude`: Claude models on a Claude Pro/Max subscription, over the Messages API of Anthropic. Ported from the Anthropic OAuth support of [pi](https://github.com/earendil-works/pi) (`packages/ai/src/auth/oauth/anthropic.ts`, `packages/ai/src/api/anthropic-messages.ts`).

## How it works

- Sign-in: `/provider`, then `Claude subscription`. The plugin shows a claude.ai address (and opens it in a browser where there is one). After you sign in, Claude shows a code (`code#state`); paste it into the dialog. That is OAuth with PKCE on Claude Code's client id, and the code is traded for an access and a refresh token.
- Tokens: `CLAUDE_ACCESS_TOKEN`, `CLAUDE_REFRESH_TOKEN` and `CLAUDE_EXPIRES` (Unix seconds) in the global `.env`. The access token is renewed with the refresh token 5 minutes before it expires, on the next request. If another session renewed the tokens first, the plugin uses the tokens that session saved.
- Requests: the Messages API of the bundled plugin `a0lite/anthropic` (`"api": "claude"` reuses its `claude` function). Each request goes out the way Claude Code sends it: `Authorization: Bearer <token>`, `anthropic-beta: claude-code-20250219,oauth-2025-04-20`, `User-Agent: claude-cli/<version>`, `x-app: cli`, and the system prompt starts with the block `You are Claude Code, Anthropic's official CLI for Claude.`, with A0 Lite's own prompt after it.
- Limits: a request over the subscription's limits gets a 429. A0 Lite treats that as a provider that is unavailable for now and tries again with growing waits (`extensions/llm.py`, `WAITS`) until the limit resets or you stop it with Esc.

## Install

```sh
mkdir -p ~/.a0lite/config/.a0lite/plugins/alfin
ln -s /home/alfin/src/local/a0lite-claude ~/.a0lite/config/.a0lite/plugins/alfin/claude
```

It needs the bundled plugin `a0lite/anthropic` turned on.

## Tests

```sh
~/.a0lite/app/.venv/bin/python -m unittest discover -t . tests
```

`A0LITE_SRC=<checkout>/a0lite` tests against another A0 Lite.

## Caveats

- Anthropic's terms allow the subscription's OAuth tokens only in Claude Code and on claude.ai. This plugin makes its requests look like Claude Code's. Anthropic may refuse them, or restrict the account.
- `VERSION` (the Claude Code version requests name), the beta flags and the client id are copied from pi. If Anthropic changes what it checks, update them from pi's source.
- pi also renames tools to Claude Code's names (`bash` -> `Bash`). A0 Lite's tools (`terminal`) have no counterpart there, so this plugin leaves the names as they are.

"""A Claude Pro/Max subscription as a provider: sign in to claude.ai, models over the Messages API of Anthropic.

It brings the provider `claude`, and serves any provider with `"api": "claude"`. Requests are those of the plugin
`a0lite/anthropic`, sent the way Claude Code sends them: the subscription is open to Claude Code only.
The tokens are kept in `.env` like API keys.
"""

import asyncio
import base64
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from core import config, ui
from core.extensions import Call, after, before, extensible

from extensions import llm
from extensions.input import Box, run
from plugins.a0lite.anthropic.extensions import anthropic


PRESET = {**anthropic.PRESET, "title": "Claude subscription", "description": "Claude Pro/Max subscription", "api": "claude", "key": ""}
CLIENT = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"  # Claude Code's, which the subscription is open to
AUTHORIZE = "https://claude.ai/oauth/authorize"
TOKEN = "https://platform.claude.com/v1/oauth/token"
REDIRECT = "https://platform.claude.com/oauth/code/callback"  # a page that shows the code to paste, so no server is needed here
SCOPES = "org:create_api_key user:profile user:inference user:sessions:claude_code user:mcp_servers user:file_upload"
VERSION = "2.1.322"  # the Claude Code version requests name
AGENT = f"claude-cli/{VERSION}"
IDENTITY = "You are Claude Code, Anthropic's official CLI for Claude."  # the first block of the system prompt, which the API checks
BETAS = "claude-code-20250219,oauth-2025-04-20"
EARLY = 5 * 60  # seconds before it expires that a token is renewed
ACCESS, REFRESH, EXPIRES = "CLAUDE_ACCESS_TOKEN", "CLAUDE_REFRESH_TOKEN", "CLAUDE_EXPIRES"
SIGN_IN = "Not signed in to Claude. Run /provider and choose it again."


def post(url: str, values: dict) -> dict:
    """The JSON answer to values posted as JSON; blocks."""
    headers = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": AGENT}
    request = urllib.request.Request(url, json.dumps(values).encode(), headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


@extensible
def grant(values: dict) -> str:
    """Trade a code or a refresh token for new tokens and keep them, with the time the access token is renewed; the access token."""
    try:
        tokens = post(TOKEN, {"client_id": CLIENT, **values})
    except urllib.error.HTTPError as e:
        with e:
            raise RuntimeError(f"Claude answered {e.code}: {e.read(500).decode(errors='replace').strip()}") from None
    config.set_env(REFRESH, tokens["refresh_token"])
    config.set_env(ACCESS, tokens["access_token"])
    config.set_env(EXPIRES, str(int(time.time()) + int(tokens["expires_in"]) - EARLY))
    return tokens["access_token"]


def pkce() -> tuple[str, str]:
    """A verifier and its challenge (S256), which prove at the token endpoint that this process asked for the code."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def parse(text: str) -> tuple[str, str]:
    """Code and state from what the user pasted: `code#state` as the page shows it, the address it was shown at, or the code alone."""
    text = text.strip()
    if "code=" in text:
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(text).query or text))
        return query.get("code", ""), query.get("state", "")
    code, _, state = text.partition("#")
    return code, state


@extensible
def browse(url: str) -> None:
    """Open the address in a browser where there is one to open; quietly, as its messages would land in the input box."""
    opener = "open" if sys.platform == "darwin" else "xdg-open" if os.environ.keys() & {"DISPLAY", "WAYLAND_DISPLAY"} else None
    if opener and shutil.which(opener):
        quiet = subprocess.DEVNULL
        subprocess.Popen([opener, url], stdin=quiet, stdout=quiet, stderr=quiet, start_new_session=True)


@extensible
async def login() -> bool:
    """Show the address to sign in at and take the code the page shows behind it; False when the dialog is left."""
    verifier, challenge = pkce()
    query = {
        "code": "true", "client_id": CLIENT, "response_type": "code", "redirect_uri": REDIRECT, "scope": SCOPES,
        "code_challenge": challenge, "code_challenge_method": "S256", "state": verifier,
    }
    url = f"{AUTHORIZE}?{urllib.parse.urlencode(query)}"
    ui.write(f"Sign in to Claude at:\n{url}")
    browse(url)
    if not (answer := await run(Box(label="Paste the code Claude shows after you sign in"))):
        return False
    code, state = parse(answer)
    if not code:
        raise RuntimeError("No code to sign in with. Run /provider and choose Claude again")
    if state and state != verifier:
        raise RuntimeError("The code is of another sign-in. Run /provider and choose Claude again")
    signed = {"grant_type": "authorization_code", "code": code, "state": state or verifier, "redirect_uri": REDIRECT, "code_verifier": verifier}
    await asyncio.to_thread(grant, signed)
    ui.write("Signed in to Claude.")
    return True


@after("extensions.model.choose_provider")
async def sign_in(call: Call) -> None:
    """Choosing the provider in the dialog signs in, unless the user keeps a sign-in that is there."""
    if call.exception or not call.result or llm.providers()[call.result].api != "claude":
        return
    answer = "again"
    if config.env().get(REFRESH):
        choices = [("keep", "Stay signed in"), ("again", "Sign in again")]
        answer = await run(Box(label="Signed in to Claude", choices=choices))
    if not answer or answer == "again" and not await login():
        call.result = None


def token() -> str:
    """The access token, renewed first when it runs out."""
    kept = config.env()  # read anew: another session may have renewed the tokens
    if not kept.get(ACCESS):
        raise RuntimeError(SIGN_IN)
    if float(kept.get(EXPIRES) or 0) > time.time():
        return kept[ACCESS]
    try:
        return grant({"grant_type": "refresh_token", "refresh_token": kept[REFRESH]})
    except RuntimeError:
        kept = config.env()  # another session that renewed them meanwhile used up the refresh token we had
        if float(kept.get(EXPIRES) or 0) > time.time():
            return kept[ACCESS]
        raise RuntimeError(SIGN_IN) from None


@before("extensions.llm.fetch")
def sign(call: Call) -> None:
    """Every request goes out as Claude Code's, with the access token; a message has Claude Code's identity ahead of the system prompt."""
    provider, path, *rest = call.args
    if provider.api != "claude":
        return
    claude_code = {"Authorization": f"Bearer {token()}", "anthropic-beta": BETAS, "User-Agent": AGENT, "x-app": "cli"}
    provider.headers = {**provider.headers, **claude_code}
    if path == "/messages" and rest and rest[0]:
        body = rest[0]
        system = [{"type": "text", "text": IDENTITY}] + ([{"type": "text", "text": body["system"]}] if body.get("system") else [])
        call.args = (provider, path, {**body, "system": system})


@before("extensions.llm.models")
async def models(call: Call) -> None:
    provider = call.args[0]
    if provider.api == "claude":
        with await asyncio.to_thread(llm.fetch, provider, "/models?limit=1000") as response:
            call.result = sorted(model["id"] for model in json.load(response)["data"])


llm.PRESETS["claude"] = PRESET
llm.APIS["claude"] = anthropic.claude

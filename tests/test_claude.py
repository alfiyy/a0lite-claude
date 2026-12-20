"""The plugin against a Messages API and a token endpoint served from this process.

Run from the plugin's folder with A0 Lite's Python:
    ~/.a0lite/app/.venv/bin/python -m unittest discover -t . tests
A0LITE_SRC names the `a0lite` folder of another installation or checkout.
"""

import asyncio
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

PLUGIN = Path(__file__).resolve().parent.parent
sys.path.insert(0, os.environ.get("A0LITE_SRC") or str(Path.home() / ".a0lite/app/a0lite"))

from core import config, extensions, paths  # noqa: E402


class Anthropic(BaseHTTPRequestHandler):
    """The token endpoint and the Messages API: tokens for a code or a refresh token, a reply of `hello` for a signed request."""

    granted: list[dict] = []  # what the token endpoint was sent
    asked: list[tuple] = []  # headers and body of each message
    refusing = False  # the token endpoint answers 400

    def do_GET(self):
        if self.headers["Authorization"] != "Bearer fresh":
            return self.answer({}, 401)
        self.answer({"max_tokens": 9} if self.path == "/models/a" else {"data": [{"id": "b"}, {"id": "a"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/token":
            Anthropic.granted.append(body)
            if Anthropic.refusing:
                return self.answer({"error": "invalid_grant"}, 400)
            return self.answer({"access_token": "fresh", "refresh_token": "next", "expires_in": 3600})
        if self.headers["Authorization"] != "Bearer fresh":
            return self.answer({}, 401)
        Anthropic.asked.append((self.headers, body))  # read without regard to case
        events = [
            {"type": "message_start", "message": {"usage": {"input_tokens": 2, "output_tokens": 0}}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "hello"}},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 1}},
        ]
        self.answer("".join(f"data: {json.dumps(event)}\n\n" for event in events))

    def answer(self, body, status: int = 200):
        self.send_response(status)
        self.end_headers()
        self.wfile.write((body if isinstance(body, str) else json.dumps(body)).encode())

    def log_message(self, *args):
        pass


class ClaudeTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(mock.patch.object(paths, "HOME", self.home / ".a0lite"))
        self.enterContext(mock.patch.object(config, "layers", None))
        self.enterContext(mock.patch.dict(sys.modules))
        self.enterContext(mock.patch.dict(os.environ))
        self.addCleanup(extensions._before.clear)
        self.addCleanup(extensions._after.clear)
        self.addCleanup(extensions._wrap.clear)
        self.addCleanup(os.chdir, os.getcwd())
        installed = paths.personal() / "plugins" / "alfin" / "claude"
        installed.parent.mkdir(parents=True)
        installed.symlink_to(PLUGIN)
        os.chdir(self.home)
        extensions.load()
        import extensions.llm as llm
        import plugins.alfin.claude.extensions.claude as claude

        server = HTTPServer(("127.0.0.1", 0), Anthropic)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"
        self.enterContext(mock.patch.object(claude, "TOKEN", self.url + "/token"))
        Anthropic.granted, Anthropic.asked, Anthropic.refusing = [], [], False
        self.llm, self.claude = llm, claude

    def use(self) -> None:
        """The provider `claude`, at the server."""
        config.save({"provider": "claude", "model": "a", "providers": {"claude": {"url": self.url}}})

    def test_preset_is_the_anthropic_one_without_a_key(self):
        provider = self.llm.providers()["claude"]
        self.assertEqual((provider.api, provider.key, provider.title), ("claude", "", "Claude subscription"))
        self.assertEqual(provider.url, "https://api.anthropic.com/v1")
        self.assertIn("anthropic-version", provider.headers)

    def test_requests_go_out_as_claude_code_and_renew_the_token(self):
        self.use()
        provider = self.llm.current()[0]
        with self.assertRaisesRegex(RuntimeError, "Not signed in"):
            asyncio.run(self.llm.models(provider))
        config.set_env(self.claude.ACCESS, "stale")
        config.set_env(self.claude.REFRESH, "old")
        config.set_env(self.claude.EXPIRES, str(int(time.time()) - 1))
        self.assertEqual(asyncio.run(self.llm.models(provider)), ["a", "b"])
        self.assertEqual(Anthropic.granted, [{"client_id": self.claude.CLIENT, "grant_type": "refresh_token", "refresh_token": "old"}])
        env = config.env()
        self.assertEqual((env[self.claude.ACCESS], env[self.claude.REFRESH]), ("fresh", "next"))
        self.assertAlmostEqual(int(env[self.claude.EXPIRES]), time.time() + 3600 - self.claude.EARLY, delta=5)

        messages = [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]
        reply = asyncio.run(self.llm.complete(messages, lambda text: None))
        self.assertEqual(reply, {"role": "assistant", "content": "hello"})
        self.assertEqual(len(Anthropic.granted), 1)  # the renewed token holds
        headers, body = Anthropic.asked[0]
        self.assertEqual(headers["anthropic-beta"], self.claude.BETAS)
        self.assertEqual((headers["User-Agent"], headers["x-app"]), (self.claude.AGENT, "cli"))
        self.assertIn("anthropic-version", headers)
        self.assertEqual(body["system"], [{"type": "text", "text": self.claude.IDENTITY}, {"type": "text", "text": "be brief"}])
        self.assertEqual((body["max_tokens"], body["messages"]), (9, [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]))

    def test_a_refresh_token_another_session_used_up_takes_the_tokens_it_kept(self):
        self.use()
        config.set_env(self.claude.ACCESS, "stale")
        config.set_env(self.claude.REFRESH, "old")
        config.set_env(self.claude.EXPIRES, "0")
        Anthropic.refusing = True
        with self.assertRaisesRegex(RuntimeError, "Not signed in"):
            asyncio.run(self.llm.models(self.llm.current()[0]))

        def renewed_meanwhile(call):
            config.set_env(self.claude.ACCESS, "fresh")
            config.set_env(self.claude.EXPIRES, str(int(time.time()) + 600))

        extensions.before("plugins.alfin.claude.extensions.claude.grant")(renewed_meanwhile)
        self.assertEqual(asyncio.run(self.llm.models(self.llm.current()[0])), ["a", "b"])

    def test_pasted_codes(self):
        parse = self.claude.parse
        self.assertEqual(parse(" abc#xyz \n"), ("abc", "xyz"))
        self.assertEqual(parse("abc"), ("abc", ""))
        self.assertEqual(parse("https://platform.claude.com/oauth/code/callback?code=abc&state=xyz"), ("abc", "xyz"))
        self.assertEqual(parse("code=abc&state=xyz"), ("abc", "xyz"))

    def test_login_trades_the_pasted_code_and_checks_its_state(self):
        self.enterContext(mock.patch.object(self.claude, "pkce", return_value=("verifier", "challenge")))
        self.enterContext(mock.patch.object(self.claude, "browse"))
        shown = []
        self.enterContext(mock.patch.object(self.claude.ui, "write", side_effect=shown.append))
        with mock.patch.object(self.claude, "run", mock.AsyncMock(return_value="abc#verifier")):
            self.assertTrue(asyncio.run(self.claude.login()))
        self.assertIn("code_challenge=challenge", shown[0])
        self.assertIn("redirect_uri=https%3A%2F%2Fplatform.claude.com%2Foauth%2Fcode%2Fcallback", shown[0])
        self.assertEqual(Anthropic.granted, [{
            "client_id": self.claude.CLIENT, "grant_type": "authorization_code", "code": "abc", "state": "verifier",
            "redirect_uri": self.claude.REDIRECT, "code_verifier": "verifier",
        }])
        self.assertEqual(config.env()[self.claude.ACCESS], "fresh")
        with mock.patch.object(self.claude, "run", mock.AsyncMock(return_value="abc#other")):
            with self.assertRaisesRegex(RuntimeError, "another sign-in"):
                asyncio.run(self.claude.login())
        with mock.patch.object(self.claude, "run", mock.AsyncMock(return_value=None)):
            self.assertFalse(asyncio.run(self.claude.login()))  # left
        self.assertEqual(len(Anthropic.granted), 1)

    def test_choosing_the_provider_signs_in_unless_kept(self):
        import extensions.model as model

        login = self.enterContext(mock.patch.object(self.claude, "login", mock.AsyncMock(return_value=True)))
        with mock.patch.object(model, "run", mock.AsyncMock(return_value="Claude subscription")):
            self.assertEqual(asyncio.run(model.choose_provider()), "claude")
            self.assertEqual(login.await_count, 1)
            config.set_env(self.claude.REFRESH, "kept")
            with mock.patch.object(self.claude, "run", mock.AsyncMock(return_value="keep")):
                self.assertEqual(asyncio.run(model.choose_provider()), "claude")
            self.assertEqual(login.await_count, 1)
            login.return_value = False
            with mock.patch.object(self.claude, "run", mock.AsyncMock(return_value="again")):
                self.assertIsNone(asyncio.run(model.choose_provider()))  # sign-in left: no provider chosen


if __name__ == "__main__":
    unittest.main()

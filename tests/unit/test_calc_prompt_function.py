"""
Unit tests for src/mirai/calc_prompt_function.py
"""
import io
import json
import ssl
import unittest
import urllib.error
from unittest.mock import MagicMock, patch

import pytest

# ── Install UNO stubs FIRST so the module can be imported outside LibreOffice ──
from tests.stubs.helpers import base_config, http_response
from tests.stubs.uno_stubs import install

install()

# ── Now safe to import the module under test ──────────────────────────────────
from src.mirai.calc_prompt_function import (
    PromptFunction,
    build_ssl_context,
    call_llm,
    load_config,
)

# Helpers

def _make_ctx(config_dir: str = "/tmp/test_calc_prompt"):
    """Build a minimal UNO context mock that points PathSettings at config_dir."""
    path_settings = MagicMock()
    path_settings.UserConfig = config_dir

    service_manager = MagicMock()
    service_manager.createInstanceWithContext.return_value = path_settings

    ctx = MagicMock()
    ctx.getServiceManager.return_value = service_manager
    ctx.ServiceManager = service_manager
    return ctx


def _chat_response(content: str, status: int = 200) -> MagicMock:
    """Fake urllib response for a chat-completions JSON body."""
    payload = {
        "choices": [
            {"message": {"content": content}, "finish_reason": "stop"}
        ]
    }
    return http_response(payload, status)


def _completions_response(text: str) -> MagicMock:
    """Fake urllib response for a legacy completions JSON body."""
    payload = {
        "choices": [{"text": text, "finish_reason": "stop"}]
    }
    return http_response(payload)


# Tests for call_llm()

class TestCallLlmSuccess(unittest.TestCase):
    """Happy-path: the LLM returns a chat-completions response."""

    def setUp(self):
        self.config = base_config()
        self.ssl_ctx = ssl.create_default_context()

    def _patch_urlopen(self, response):
        return patch(
            "src.mirai.calc_prompt_function._urlopen",
            return_value=response,
        )

    def test_chat_format_returns_content(self):
        resp = _chat_response("Hello from the LLM")
        with self._patch_urlopen(resp):
            result = call_llm(
                message="Hi",
                system_prompt="",
                model="llama3",
                max_tokens=100,
                config=self.config,
                ssl_context=self.ssl_ctx,
            )
        self.assertEqual(result, "Hello from the LLM")

    def test_completions_format_returns_text(self):
        """Legacy completions: choices[0].text (no .message key)."""
        resp = _completions_response("Legacy completions answer")
        with self._patch_urlopen(resp):
            result = call_llm(
                message="What is 2+2?",
                system_prompt="",
                model="",
                max_tokens=50,
                config=self.config,
                ssl_context=self.ssl_ctx,
            )
        self.assertEqual(result, "Legacy completions answer")

    def test_stream_false_in_request_body(self):
        """Verify that stream=False is set in the serialised JSON body."""
        captured_body: list[bytes] = []

        def fake_urlopen(req, ssl_context, timeout):
            captured_body.append(req.data)
            return _chat_response("ok")

        with patch("src.mirai.calc_prompt_function._urlopen", side_effect=fake_urlopen):
            call_llm(
                message="test",
                system_prompt="",
                model="m",
                max_tokens=10,
                config=self.config,
                ssl_context=self.ssl_ctx,
            )

        self.assertTrue(captured_body, "No request body was captured")
        body = json.loads(captured_body[0].decode("utf-8"))
        self.assertIn("stream", body)
        self.assertFalse(body["stream"], "stream must be False for synchronous Calc use")

    def test_system_prompt_sent_as_system_message(self):
        """When system_prompt is provided it must appear as role=system in messages."""
        captured_body: list[bytes] = []

        def fake_urlopen(req, ssl_context, timeout):
            captured_body.append(req.data)
            return _chat_response("done")

        with patch("src.mirai.calc_prompt_function._urlopen", side_effect=fake_urlopen):
            call_llm(
                message="user msg",
                system_prompt="You are a helpful assistant.",
                model="m",
                max_tokens=10,
                config=self.config,
                ssl_context=self.ssl_ctx,
            )

        body = json.loads(captured_body[0].decode("utf-8"))
        messages = body.get("messages", [])
        roles = [m["role"] for m in messages]
        self.assertIn("system", roles)
        self.assertIn("user", roles)
        system_msg = next(m for m in messages if m["role"] == "system")
        self.assertIn("helpful assistant", system_msg["content"])

    def test_no_system_prompt_omits_system_message(self):
        captured_body: list[bytes] = []

        def fake_urlopen(req, ssl_context, timeout):
            captured_body.append(req.data)
            return _chat_response("done")

        with patch("src.mirai.calc_prompt_function._urlopen", side_effect=fake_urlopen):
            call_llm("msg", "", "m", 10, self.config, self.ssl_ctx)

        body = json.loads(captured_body[0].decode("utf-8"))
        roles = [m["role"] for m in body.get("messages", [])]
        self.assertNotIn("system", roles)

    def test_model_set_in_body(self):
        captured_body: list[bytes] = []

        def fake_urlopen(req, ssl_context, timeout):
            captured_body.append(req.data)
            return _chat_response("done")

        with patch("src.mirai.calc_prompt_function._urlopen", side_effect=fake_urlopen):
            call_llm("msg", "", "my-special-model", 10, self.config, self.ssl_ctx)

        body = json.loads(captured_body[0].decode("utf-8"))
        self.assertEqual(body.get("model"), "my-special-model")

    def test_auth_header_set_when_api_key_present(self):
        captured_headers: list[dict] = []

        def fake_urlopen(req, ssl_context, timeout):
            captured_headers.append(dict(req.headers))
            return _chat_response("done")

        with patch("src.mirai.calc_prompt_function._urlopen", side_effect=fake_urlopen):
            call_llm("msg", "", "", 10, self.config, self.ssl_ctx)

        hdrs = captured_headers[0]
        # urllib capitalises header names
        auth_value = hdrs.get("Authorization") or hdrs.get("authorization")
        self.assertIsNotNone(auth_value, "Authorization header missing")
        self.assertIn("test-token", auth_value)

    def test_no_auth_header_when_api_key_empty(self):
        config = dict(self.config)
        config["llm_api_tokens"] = ""
        captured_headers: list[dict] = []

        def fake_urlopen(req, ssl_context, timeout):
            captured_headers.append(dict(req.headers))
            return _chat_response("done")

        with patch("src.mirai.calc_prompt_function._urlopen", side_effect=fake_urlopen):
            call_llm("msg", "", "", 10, config, self.ssl_ctx)

        hdrs = captured_headers[0]
        self.assertNotIn("Authorization", hdrs)
        self.assertNotIn("authorization", hdrs)


# Tests for error handling in call_llm()

class TestCallLlmErrors(unittest.TestCase):

    def setUp(self):
        self.config = base_config()
        self.ssl_ctx = ssl.create_default_context()

    def _patch_urlopen(self, side_effect):
        return patch(
            "src.mirai.calc_prompt_function._urlopen",
            side_effect=side_effect,
        )

    def test_http_error_returns_error_string(self):
        http_err = urllib.error.HTTPError(
            url="http://localhost/chat/completions",
            code=401,
            msg="Unauthorized",
            hdrs={},
            fp=io.BytesIO(b"invalid token"),
        )
        with self._patch_urlopen(http_err):
            result = call_llm("msg", "", "", 10, self.config, self.ssl_ctx)

        self.assertTrue(
            result.startswith("#PROMPT_ERROR:"),
            f"Expected error string, got: {result!r}",
        )
        self.assertIn("401", result)

    def test_network_error_returns_error_string(self):
        url_err = urllib.error.URLError(reason="Connection refused")
        with self._patch_urlopen(url_err):
            result = call_llm("msg", "", "", 10, self.config, self.ssl_ctx)

        self.assertTrue(result.startswith("#PROMPT_ERROR:"))
        self.assertIn("Connection refused", result)

    def test_invalid_json_returns_error_string(self):
        with patch("src.mirai.calc_prompt_function._urlopen",
                   return_value=http_response(b"not json at all")):
            result = call_llm("msg", "", "", 10, self.config, self.ssl_ctx)

        self.assertTrue(result.startswith("#PROMPT_ERROR:"))

    def test_unexpected_exception_returns_error_string(self):
        with self._patch_urlopen(RuntimeError("unexpected")):
            result = call_llm("msg", "", "", 10, self.config, self.ssl_ctx)

        self.assertTrue(result.startswith("#PROMPT_ERROR:"))
        self.assertIn("unexpected", result)

    def test_no_exception_raised_on_any_error(self):
        """call_llm must never raise — always return a string."""
        for exc in [
            urllib.error.HTTPError("u", 500, "ISE", {}, io.BytesIO(b"")),
            urllib.error.URLError("timeout"),
            RuntimeError("boom"),
            ValueError("bad"),
        ]:
            with patch("src.mirai.calc_prompt_function._urlopen", side_effect=exc):
                try:
                    result = call_llm("msg", "", "", 10, self.config, self.ssl_ctx)
                    self.assertIsInstance(result, str)
                except Exception as propagated:
                    self.fail(f"call_llm raised {propagated!r} instead of returning an error string")


# Tests for PromptFunction (UNO component)

class TestPromptFunction(unittest.TestCase):

    def _make_fn(self, config_overrides=None):
        ctx = _make_ctx()
        fn = PromptFunction(ctx)
        config = base_config()
        if config_overrides:
            config.update(config_overrides)
        fn._config = config  # bypass file I/O
        fn._ssl_ctx = ssl.create_default_context()
        return fn

    def _patch_call_llm(self, return_value):
        return patch("src.mirai.calc_prompt_function.call_llm", return_value=return_value)

    def test_prompt_delegates_to_call_llm(self):
        fn = self._make_fn()
        with self._patch_call_llm("LLM answer"):
            result = fn.prompt("Hello")
        self.assertEqual(result, "LLM answer")

    def test_prompt_uses_config_default_model_when_none_given(self):
        fn = self._make_fn()
        captured: list[dict] = []

        def fake_call_llm(**kwargs):
            captured.append(kwargs)
            return "ok"

        with patch("src.mirai.calc_prompt_function.call_llm", side_effect=fake_call_llm):
            fn.prompt("Hello")

        self.assertEqual(captured[0]["model"], "llama3")  # from base_config

    def test_prompt_uses_explicit_model_when_given(self):
        fn = self._make_fn()
        captured: list[dict] = []

        def fake_call_llm(**kwargs):
            captured.append(kwargs)
            return "ok"

        with patch("src.mirai.calc_prompt_function.call_llm", side_effect=fake_call_llm):
            fn.prompt("Hello", model="gpt-4o")

        self.assertEqual(captured[0]["model"], "gpt-4o")

    def test_prompt_max_tokens_defaults_to_2048(self):
        fn = self._make_fn()
        captured: list[dict] = []

        def fake_call_llm(**kwargs):
            captured.append(kwargs)
            return "ok"

        with patch("src.mirai.calc_prompt_function.call_llm", side_effect=fake_call_llm):
            fn.prompt("Hello")

        self.assertEqual(captured[0]["max_tokens"], 2048)

    def test_prompt_invalid_max_tokens_defaults_to_2048(self):
        fn = self._make_fn()
        captured: list[dict] = []

        def fake_call_llm(**kwargs):
            captured.append(kwargs)
            return "ok"

        with patch("src.mirai.calc_prompt_function.call_llm", side_effect=fake_call_llm):
            fn.prompt("Hello", max_tokens="notanumber")

        self.assertEqual(captured[0]["max_tokens"], 2048)

    def test_prompt_returns_error_string_not_exception(self):
        fn = self._make_fn()
        with self._patch_call_llm("#PROMPT_ERROR: HTTP 500"):
            result = fn.prompt("test")
        self.assertIsInstance(result, str)
        self.assertIn("#PROMPT_ERROR", result)

    def test_getImplementationName(self):
        fn = self._make_fn()
        self.assertEqual(
            fn.getImplementationName(),
            "fr.gouv.interieur.mirai.PromptFunction",
        )

    def test_supportsService(self):
        fn = self._make_fn()
        self.assertTrue(fn.supportsService("com.sun.star.sheet.AddIn"))
        self.assertFalse(fn.supportsService("com.sun.star.text.TextDocument"))


# Tests for build_ssl_context()

class TestBuildSslContext(unittest.TestCase):

    def test_returns_ssl_context(self):
        ctx = build_ssl_context({})
        self.assertIsInstance(ctx, ssl.SSLContext)

    def test_insecure_flag_sets_cert_none(self):
        ctx = build_ssl_context({"proxy_allow_insecure_ssl": True})
        self.assertEqual(ctx.verify_mode, ssl.CERT_NONE)

    def test_default_is_not_cert_none(self):
        ctx = build_ssl_context({"proxy_allow_insecure_ssl": False})
        self.assertNotEqual(ctx.verify_mode, ssl.CERT_NONE)

    def test_loads_bundled_ca_if_present(self):
        """If the bundled PEM exists, it should be loaded without error."""
        import os

        from src.mirai.calc_prompt_function import _get_bundled_ca_path

        bundled = _get_bundled_ca_path()
        if not os.path.isfile(bundled):
            self.skipTest("Bundled CA chain not present in test environment")

        # Should not raise
        ctx = build_ssl_context({})
        self.assertIsInstance(ctx, ssl.SSLContext)


# Tests for load_config()

class TestLoadConfig(unittest.TestCase):

    def test_returns_dict(self):
        ctx = _make_ctx("/tmp")
        result = load_config(ctx)
        self.assertIsInstance(result, dict)

    def test_reads_user_config_json(self):
        import json
        import os
        import shutil
        import tempfile

        tmpdir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmpdir, ignore_errors=True)
        config_path = os.path.join(tmpdir, "config.json")
        with open(config_path, "w") as fh:
            json.dump({"llm_base_urls": "http://my-server:8080", "llm_api_tokens": "secret"}, fh)

        ctx = _make_ctx(tmpdir)
        result = load_config(ctx)
        self.assertEqual(result.get("llm_base_urls"), "http://my-server:8080")
        self.assertEqual(result.get("llm_api_tokens"), "secret")

    def test_returns_empty_dict_on_broken_context(self):
        ctx = MagicMock()
        ctx.getServiceManager.side_effect = RuntimeError("no service manager")
        result = load_config(ctx)
        self.assertIsInstance(result, dict)


# Sources de la configuration et du jeton (disposition mirai/)

def test_load_config_reads_settings_and_dm_snapshot(tmp_path):
    from src.mirai import local_config
    cfg = local_config.LocalConfig(str(tmp_path), [])
    cfg.set("llm_default_models", "modele-choisi")
    cfg.save_dm_snapshot({"config": {"llm_base_urls": "https://dm/llm/v1"}})
    config = load_config(_make_ctx(str(tmp_path)))
    assert config["llm_default_models"] == "modele-choisi"
    assert config["llm_base_urls"] == "https://dm/llm/v1"


def _package(tmp_path, monkeypatch, **values):
    """Les réglages embarqués dans l'OXT, tels que l'add-in les trouve."""
    from src.mirai import local_config
    path = tmp_path / "oxt" / local_config.PACKAGE_CONFIG_FILE
    path.parent.mkdir()
    path.write_text(json.dumps(values), encoding="utf-8")
    monkeypatch.setattr(local_config, "package_config_candidates", lambda module_dir: [str(path)])
    return [str(path)]


@pytest.mark.parametrize("developer, model", [(False, "modele-du-dm"), (True, "modele-choisi")],
                         ids=["normal", "developer"])
def test_load_config_follows_the_order_of_the_shell(tmp_path, monkeypatch, developer, model):
    """La valeur du DM, puis le réglage de l'utilisateur, même vide ; en version
    développeur, le modèle choisi par l'utilisateur d'abord ; le proxy du poste,
    jamais celui du DM."""
    from src.mirai import local_config
    package = _package(tmp_path, monkeypatch, enabled=True, developer=developer,
                       llm_base_urls="https://ia.oxt/v1", authHeaderName="X-Oxt",
                       api_type="du-paquet")
    cfg = local_config.LocalConfig(str(tmp_path), package)
    cfg.update({"llm_base_urls": "https://ia.utilisateur/v1", "llm_default_models": "modele-choisi",
                "authHeaderPrefix": "", "authHeaderName": "", "systemPrompt": "du poste",
                "proxy_url": "http://proxy.poste:3128"})
    cfg.save_dm_snapshot({"config": {"llm_base_urls": "https://dm/llm/v1",
                                     "llm_default_models": "modele-du-dm",
                                     "authHeaderPrefix": "Token", "systemPrompt": "",
                                     "proxy_url": "http://proxy.dm:3128"}})
    config = load_config(_make_ctx(str(tmp_path)))
    assert (config["llm_base_urls"], config["llm_default_models"], config["authHeaderPrefix"],
            config["authHeaderName"], config["systemPrompt"], config["proxy_url"]) == (
        "https://dm/llm/v1", model, "Token", "", "du poste", "http://proxy.poste:3128")
    assert config == {key: cfg.get(key) for key in config}
    assert config["api_type"] == "du-paquet"


def test_load_config_falls_back_to_the_user_then_to_the_defaults_of_the_oxt(
        tmp_path, monkeypatch):
    """Sans valeur du DM, le réglage de l'utilisateur, même vide, passe avant le
    défaut de l'OXT."""
    from src.mirai import local_config
    _package(tmp_path, monkeypatch, llm_base_urls="https://ia.oxt/v1", systemPrompt="oxt",
             authHeaderName="X-Oxt")
    local_config.LocalConfig(str(tmp_path), []).update({"systemPrompt": "",
                                                        "authHeaderName": "X-Poste"})
    config = load_config(_make_ctx(str(tmp_path)))
    assert (config["llm_base_urls"], config["systemPrompt"], config["authHeaderName"]) == (
        "https://ia.oxt/v1", "", "X-Poste")


def test_load_config_takes_no_setting_of_the_workstation_nor_secret_from_the_snapshot(tmp_path):
    from src.mirai import local_config
    local_config.LocalConfig(str(tmp_path), []).save_dm_snapshot({"config": {
        "proxy_allow_insecure_ssl": True, "ca_bundle_path": "/ca/du/dm.pem",
        "llmToken": "jeton", "config_path": "/chemin/du/dm.json"}})
    config = load_config(_make_ctx(str(tmp_path)))
    assert not {"proxy_allow_insecure_ssl", "ca_bundle_path", "llmToken", "config_path"} & set(config)
    assert build_ssl_context(config).verify_mode == ssl.CERT_REQUIRED


MANAGED = {"enabled": True, "bootstrap_urls": ["https://dm.example"]}


def _sheet(tmp_path, package, profile, **served):
    """=PROMPT() sur un poste dont l'utilisateur a enregistré un modèle et dont le
    Device Management a servi `served`."""
    from src.mirai import credentials, local_config
    package(**profile)
    cfg = local_config.LocalConfig(str(tmp_path), local_config.package_config_candidates(""))
    cfg.set("llm_default_models", "modele-du-poste")
    cfg.save_dm_snapshot({"config": {"llm_base_urls": "https://ia.example/v1", **served}})
    credentials.remember(credentials.DM_LLM_TOKEN, "jeton-du-dm")
    return PromptFunction(_make_ctx(str(tmp_path)))


def _answering(network, models, status=200):
    network.on("GET", "/v1/models", models, status=status)
    network.on("POST", "/chat/completions", {"choices": [{"message": {"content": "ok"}}]})


def _models_asked(network):
    return [sent.json().get("model") for sent in network.requests("POST", "/chat/completions")]


def test_prompt_asks_for_the_model_of_the_device_management(tmp_path, package, network):
    """Celui que l'utilisateur a enregistré ne compte pas, et la liste du service
    d'IA n'est pas demandée."""
    _answering(network, {"data": [{"id": "modele-premier"}]})
    sheet = _sheet(tmp_path, package, MANAGED, llm_default_models="modele-du-dm")
    assert sheet.prompt("bonjour") == "ok"
    assert _models_asked(network) == ["modele-du-dm"]
    assert network.requests("GET", "/v1/models") == []


@pytest.mark.parametrize("listed", [
    {"data": [{"id": "modele-premier"}, {"id": "modele-du-poste"}]},
    {"models": ["modele-premier", "modele-du-poste"]}], ids=["objects", "names"])
def test_without_a_model_of_the_device_management_prompt_takes_the_first_listed(
        tmp_path, package, network, listed):
    """Demandée une fois pour toutes les cellules, avec le jeton du service."""
    _answering(network, listed)
    sheet = _sheet(tmp_path, package, MANAGED)
    assert [sheet.prompt("un"), sheet.prompt("deux")] == ["ok", "ok"]
    assert _models_asked(network) == ["modele-premier"] * 2
    [asked] = network.requests("GET", "/v1/models")
    assert asked.header("Authorization") == "Bearer jeton-du-dm"


def test_the_model_given_to_prompt_needs_no_list(tmp_path, package, network):
    _answering(network, {"data": [{"id": "modele-premier"}]})
    assert _sheet(tmp_path, package, MANAGED).prompt("bonjour", None, "modele-de-la-cellule") == "ok"
    assert _models_asked(network) == ["modele-de-la-cellule"]
    assert network.requests("GET", "/v1/models") == []


def test_without_a_device_management_prompt_asks_no_list(tmp_path, package, network):
    _answering(network, {"data": [{"id": "modele-premier"}]})
    package(enabled=False, llm_base_urls="https://ia.example/v1")
    assert PromptFunction(_make_ctx(str(tmp_path))).prompt("bonjour") == "ok"
    assert network.requests("GET", "/v1/models") == []


@pytest.mark.parametrize("answer, status", [({}, 500), ({"data": []}, 200)], ids=["failure", "empty"])
def test_prompt_still_asks_when_the_ai_service_lists_nothing(
        tmp_path, package, network, answer, status):
    _answering(network, answer, status)
    assert _sheet(tmp_path, package, MANAGED).prompt("bonjour") == "ok"
    assert _models_asked(network) == [None]


def test_prompt_uses_the_remembered_dm_token(tmp_path):
    from src.mirai import credentials
    credentials.remember(credentials.DM_LLM_TOKEN, "dm-token-123")
    fn = PromptFunction(_make_ctx(str(tmp_path)))
    fn._config = {"llm_base_urls": "https://dm/llm/v1"}
    seen = {}

    def _fake_call(**kwargs):
        seen.update(kwargs["config"])
        return "ok"

    with patch("src.mirai.calc_prompt_function.call_llm", side_effect=_fake_call):
        assert fn.prompt("bonjour") == "ok"
    assert seen["llm_api_tokens"] == "dm-token-123"


def test_prompt_without_token_returns_a_readable_error(tmp_path):
    from src.mirai import credentials
    credentials.forget_all()
    fn = PromptFunction(_make_ctx(str(tmp_path)))
    fn._config = {"llm_base_urls": "https://dm/llm/v1"}
    result = fn.prompt("bonjour")
    assert result.startswith("#PROMPT_ERROR:")


def test_prompt_reloads_a_config_cached_without_endpoint(tmp_path):
    from src.mirai import credentials
    credentials.remember(credentials.DM_LLM_TOKEN, "dm-token-123")
    fn = PromptFunction(_make_ctx(str(tmp_path)))
    fn._config = {"enabled": True}
    seen = {}

    def _fake_call(**kwargs):
        seen.update(kwargs["config"])
        return "ok"

    with patch("src.mirai.calc_prompt_function.load_config",
               return_value={"enabled": True, "llm_base_urls": "https://dm/llm/v1"}), \
            patch("src.mirai.calc_prompt_function.call_llm", side_effect=_fake_call):
        assert fn.prompt("bonjour") == "ok"
    assert seen["llm_base_urls"] == "https://dm/llm/v1"
    assert seen["llm_api_tokens"] == "dm-token-123"


def test_prompt_without_endpoint_never_calls_the_llm(tmp_path):
    from src.mirai import credentials
    credentials.remember(credentials.DM_LLM_TOKEN, "dm-token-123")
    fn = PromptFunction(_make_ctx(str(tmp_path)))
    fn._config = {}
    with patch("src.mirai.calc_prompt_function.load_config", return_value={}), \
            patch("src.mirai.calc_prompt_function.call_llm") as call:
        assert fn.prompt("bonjour").startswith("#PROMPT_ERROR:")
    call.assert_not_called()


def test_offline_tier_calls_the_llm_without_key(tmp_path):
    from src.mirai import credentials
    credentials.forget_all()
    fn = PromptFunction(_make_ctx(str(tmp_path)))
    fn._config = {"enabled": False, "llm_base_urls": "http://localhost:11434/v1"}
    seen = {}

    def _fake_call(**kwargs):
        seen.update(kwargs["config"])
        return "ok"

    with patch("src.mirai.calc_prompt_function.call_llm", side_effect=_fake_call):
        assert fn.prompt("bonjour") == "ok"
    assert seen["llm_api_tokens"] == ""


def test_dm_tier_without_token_still_returns_the_error(tmp_path):
    from src.mirai import credentials
    credentials.forget_all()
    fn = PromptFunction(_make_ctx(str(tmp_path)))
    fn._config = {"enabled": True, "llm_base_urls": "https://dm/llm/v1"}
    with patch("src.mirai.calc_prompt_function.call_llm") as call:
        assert fn.prompt("bonjour").startswith("#PROMPT_ERROR:")
    call.assert_not_called()


def test_prompt_uses_the_user_key_from_the_store(tmp_path):
    from src.mirai import credentials
    credentials.forget_all()
    credentials.set_secret("llm_api_tokens", "user-key", "")
    fn = PromptFunction(_make_ctx(str(tmp_path)))
    fn._config = {"enabled": False, "llm_base_urls": "http://localhost:11434/v1"}
    seen = {}

    def _fake_call(**kwargs):
        seen.update(kwargs["config"])
        return "ok"

    with patch("src.mirai.calc_prompt_function.call_llm", side_effect=_fake_call):
        assert fn.prompt("bonjour") == "ok"
    assert seen["llm_api_tokens"] == "user-key"


def test_prompt_prefers_the_session_copy_of_a_key_refused_by_the_store(tmp_path):
    from src.mirai import credentials
    credentials.forget_all()
    credentials.set_secret("llm_api_tokens", "ancienne", "")
    credentials.remember("llm_api_tokens", "nouvelle")
    fn = PromptFunction(_make_ctx(str(tmp_path)))
    fn._config = {"enabled": False, "llm_base_urls": "http://localhost:11434/v1"}
    seen = {}

    def _fake_call(**kwargs):
        seen.update(kwargs["config"])
        return "ok"

    with patch("src.mirai.calc_prompt_function.call_llm", side_effect=_fake_call):
        assert fn.prompt("bonjour") == "ok"
    assert seen["llm_api_tokens"] == "nouvelle"


@pytest.mark.parametrize("served", [
    {"llmToken": ""},
    {"llm_api_tokens": ""},
    {"keycloakIssuerUrl": "https://sso.example", "keycloakRealm": "mirai"},
], ids=["proxy-without-a-token", "direct-without-a-token", "keycloak"])
def test_prompt_sends_no_key_of_the_user_to_the_service_the_dm_announces(tmp_path, served):
    """La cellule dit qu'il manque un jeton, même quand le Device Management n'en
    nomme aucun pour son service."""
    from src.mirai import credentials, local_config
    credentials.forget_all()
    cfg = local_config.LocalConfig(str(tmp_path), [])
    cfg.update({"enabled": True, "llm_base_urls": "https://ia.utilisateur/v1"})
    credentials.set_secret("llm_api_tokens", "cle-du-poste", cfg.transport_scope())
    cfg.save_dm_snapshot({"config": {"llm_base_urls": "https://ia-du-dm/v1", **served}})
    fn = PromptFunction(_make_ctx(str(tmp_path)))
    with patch("src.mirai.calc_prompt_function.call_llm") as call:
        assert fn.prompt("bonjour").startswith("#PROMPT_ERROR: jeton LLM indisponible")
    call.assert_not_called()


@pytest.mark.parametrize("withdrawn", [
    {"llmToken": "", "llm_base_urls": ""}, {"llmToken": ""}, {"llm_api_tokens": ""}],
    ids=["emptied", "proxy-gone", "direct-gone"])
def test_a_service_the_dm_withdraws_gets_no_key_of_the_user_from_the_next_cells(
        tmp_path, withdrawn):
    """Une cellule a appelé le service du Device Management, qui ne l'annonce plus :
    la suivante signale le jeton manquant, puis les autres vont au service de
    l'utilisateur avec sa clé."""
    from src.mirai import credentials, local_config
    credentials.forget_all()
    cfg = local_config.LocalConfig(str(tmp_path), [])
    cfg.update({"enabled": True, "llm_base_urls": "https://ia.utilisateur/v1"})
    credentials.set_secret("llm_api_tokens", "cle-du-poste", cfg.transport_scope())
    cfg.save_dm_snapshot({"config": {"llm_base_urls": "https://ia-du-dm/v1", "llmToken": "x"}})
    credentials.remember(credentials.DM_LLM_TOKEN, "jeton-du-dm")
    fn = PromptFunction(_make_ctx(str(tmp_path)))
    with patch("src.mirai.calc_prompt_function.call_llm", return_value="ok") as call:
        assert fn.prompt("bonjour") == "ok"
        cfg.save_dm_snapshot({"config": withdrawn})
        credentials.remember_dm_tokens(withdrawn)
        assert fn.prompt("bonjour").startswith("#PROMPT_ERROR: jeton LLM indisponible")
        assert fn.prompt("bonjour") == "ok"
    sent = [(made.kwargs["config"]["llm_base_urls"], made.kwargs["config"]["llm_api_tokens"])
            for made in call.call_args_list]
    assert sent == [("https://ia-du-dm/v1", "jeton-du-dm"),
                    ("https://ia.utilisateur/v1", "cle-du-poste")]


def test_a_service_the_dm_announces_replaces_the_one_of_the_user_in_the_next_cells(tmp_path):
    """Sans jeton pour ce service, la cellule suivante signale qu'il manque ; dès
    que le Device Management en donne un, elle l'appelle avec."""
    from src.mirai import credentials, local_config
    credentials.forget_all()
    cfg = local_config.LocalConfig(str(tmp_path), [])
    cfg.update({"enabled": True, "llm_base_urls": "https://ia.utilisateur/v1"})
    credentials.set_secret("llm_api_tokens", "cle-du-poste", cfg.transport_scope())
    fn = PromptFunction(_make_ctx(str(tmp_path)))
    with patch("src.mirai.calc_prompt_function.call_llm", return_value="ok") as call:
        assert fn.prompt("bonjour") == "ok"
        cfg.save_dm_snapshot({"config": {"llm_base_urls": "https://ia-du-dm/v1"}})
        assert fn.prompt("bonjour").startswith("#PROMPT_ERROR: jeton LLM indisponible")
        credentials.remember(credentials.DM_LLM_TOKEN, "jeton-du-dm")
        assert fn.prompt("bonjour") == "ok"
    sent = [(made.kwargs["config"]["llm_base_urls"], made.kwargs["config"]["llm_api_tokens"])
            for made in call.call_args_list]
    assert sent == [("https://ia.utilisateur/v1", "cle-du-poste"),
                    ("https://ia-du-dm/v1", "jeton-du-dm")]


@pytest.mark.parametrize("announced", [{}, {"llm_base_urls": ""}, {"llm_base_urls": "ia.fr"}],
                         ids=["none", "empty", "under-six-characters"])
def test_prompt_sends_the_key_of_the_user_to_their_own_service(tmp_path, announced):
    """Le Device Management n'annonce pas de service d'IA, même s'il nomme un jeton."""
    from src.mirai import credentials, local_config
    credentials.forget_all()
    cfg = local_config.LocalConfig(str(tmp_path), [])
    cfg.update({"enabled": True, "llm_base_urls": "https://ia.utilisateur/v1"})
    credentials.set_secret("llm_api_tokens", "cle-du-poste", cfg.transport_scope())
    cfg.save_dm_snapshot({"config": {"llmToken": "", "api_type": "chat", **announced}})
    fn = PromptFunction(_make_ctx(str(tmp_path)))
    with patch("src.mirai.calc_prompt_function.call_llm", return_value="ok") as call:
        assert fn.prompt("bonjour") == "ok"
    config = call.call_args.kwargs["config"]
    assert (config["llm_base_urls"], config["llm_api_tokens"]) == (
        "https://ia.utilisateur/v1", "cle-du-poste")


def test_prompt_sends_no_key_of_the_user_to_a_service_waiting_for_the_dm_token(tmp_path):
    """Sans le jeton du Device Management, la clé enregistrée sur le poste ne part
    pas vers le service d'IA que l'instantané annonce, comme pour la coquille."""
    from src.mirai import credentials, local_config
    credentials.forget_all()
    cfg = local_config.LocalConfig(str(tmp_path), [])
    cfg.update({"enabled": True, "llm_base_urls": "https://ia.utilisateur/v1"})
    credentials.set_secret("llm_api_tokens", "cle-du-poste", cfg.transport_scope())
    cfg.save_dm_snapshot({"config": {"llm_base_urls": "https://dm/llm/v1", "llmToken": "jeton"}})
    fn = PromptFunction(_make_ctx(str(tmp_path)))
    with patch("src.mirai.calc_prompt_function.call_llm") as call:
        assert fn.prompt("bonjour").startswith("#PROMPT_ERROR:")
    call.assert_not_called()


def test_prompt_sends_the_remembered_dm_token_to_a_service_waiting_for_it(tmp_path):
    from src.mirai import credentials, local_config
    credentials.forget_all()
    cfg = local_config.LocalConfig(str(tmp_path), [])
    cfg.update({"enabled": True})
    credentials.set_secret("llm_api_tokens", "cle-du-poste", cfg.transport_scope())
    cfg.save_dm_snapshot({"config": {"llm_base_urls": "https://dm/llm/v1", "llmToken": "jeton"}})
    credentials.remember(credentials.DM_LLM_TOKEN, "jeton-du-dm")
    fn = PromptFunction(_make_ctx(str(tmp_path)))
    seen = {}

    def _fake_call(**kwargs):
        seen.update(kwargs["config"])
        return "ok"

    with patch("src.mirai.calc_prompt_function.call_llm", side_effect=_fake_call):
        assert fn.prompt("bonjour") == "ok"
    assert (seen["llm_base_urls"], seen["llm_api_tokens"]) == ("https://dm/llm/v1", "jeton-du-dm")


def _served_flags(tmp_path, features):
    """Un poste dont la dernière réponse /config portait ces flags."""
    from src.mirai import feature_flags, local_config
    response = {"meta": {"schema_version": 2}, "features": features,
                "config": {"llm_base_urls": "https://dm/llm/v1", "enabled": False}}
    local_config.LocalConfig(str(tmp_path), []).save_dm_snapshot(
        response, features=feature_flags.served(response))
    return PromptFunction(_make_ctx(str(tmp_path)))


def test_prompt_switched_off_by_the_device_management_says_so_without_calling_the_llm(tmp_path):
    fn = _served_flags(tmp_path, {"calc_prompt_function": False})
    with patch("src.mirai.calc_prompt_function.call_llm") as call:
        result = fn.prompt("bonjour")
    assert result == "#PROMPT_ERROR: fonction désactivée par votre administration"
    call.assert_not_called()


def test_prompt_answers_when_another_function_is_switched_off(tmp_path):
    fn = _served_flags(tmp_path, {"calc_assistant": False})
    with patch("src.mirai.calc_prompt_function.call_llm", return_value="ok") as call:
        assert fn.prompt("bonjour") == "ok"
    call.assert_called_once()


if __name__ == "__main__":
    unittest.main()

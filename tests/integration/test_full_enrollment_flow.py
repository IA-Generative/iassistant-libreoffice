"""
Integration test: full new-user enrollment flow (fresh install, no local state).

Sequence validated (per device-management README — Secure Relay Flow):

  1.  Plugin → DM:  GET /config/libreoffice/config.json   (no relay headers)
  2.  DM → Plugin:  public config (keycloak endpoints, secrets scrubbed)
  3.  Plugin → KC:  PKCE authorization code flow (browser redirect + callback)
  4.  KC → Plugin:  access_token + refresh_token
  5.  Plugin → DM:  POST /enroll                          (Authorization: Bearer access_token)
  6.  DM → Plugin:  relayClientId + relayClientKey + expiry
  7.  Plugin → DM:  GET /config/libreoffice/config.json   (X-Relay-Client + X-Relay-Key)
  8.  DM → Plugin:  config with secret values (llm_api_tokens, llm_base_urls)
  9.  Plugin → LLM: POST /v1/chat/completions             (Authorization: Bearer llm-secret-token)
      (the request is built and checked, never sent)

All external HTTP calls are intercepted via MockHttpRouter.
The PKCE callback server IS real (localhost socket started by _wait_for_auth_code).
webbrowser.open is patched to auto-send the auth code to that server.
"""
import base64
import hashlib
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from unittest.mock import MagicMock, patch

from tests.integration.mock_http import MockHttpRouter
from tests.stubs.uno_stubs import install, make_job, make_jwt, read_user_config, seed_user_config

install()

from src.mirai import entrypoint
from src.mirai.i18n import t
from src.mirai.shell import sign_in

# Helpers

def _pkce_auto_callback(auth_url: str, delay: float = 0.2):
    """Envoie le bon callback depuis un thread, une fois le flux en attente."""
    def _send():
        time.sleep(delay)
        try:
            _send_callback(auth_url)
        except OSError:
            pass  # serveur déjà fermé : le flux a retenu un autre callback

    threading.Thread(target=_send, daemon=True).start()


def _joining_new_threads(action):
    """Lance `action`, puis attend les threads qu'elle a démarrés. Sans wizard,
    le flux SSO enrôle le poste dans un thread de fond : il ne doit déborder ni
    sur la suite du test ni sur le test suivant."""
    before = set(threading.enumerate())
    action()
    for thread in set(threading.enumerate()) - before:
        thread.join(5)


_STATE_OF_THE_URL = object()

_LONG_SESSION_NOT_ALLOWED = {"status": 400, "body": {
    "error": "not_allowed",
    "error_description": "Offline tokens not allowed for the user or client"}}
_CODE_NOT_VALID = {"status": 400, "body": {
    "error": "invalid_grant", "error_description": "Code not valid"}}


def _send_callback(auth_url, state=_STATE_OF_THE_URL, **query):
    """Envoie tout de suite le callback (par défaut le bon code) au serveur local
    et rend le statut HTTP."""
    params = urllib.parse.parse_qs(urllib.parse.urlparse(auth_url).query)
    query = query or {"code": "FAKE_AUTH_CODE"}
    if state is _STATE_OF_THE_URL:
        state = params["state"][0]
    if state is not None:
        query["state"] = state
    url = f"{params['redirect_uri'][0]}?{urllib.parse.urlencode(query)}"
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def _non_loopback_address():
    """Adresse IPv4 de la machine hors boucle locale, ou None. Le connect UDP
    n'envoie aucun paquet."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
            address = probe.getsockname()[0]
        except OSError:
            return None
    return None if address.startswith("127.") else address


def _free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


# Constants

BOOTSTRAP_URL = "http://dm.test"
KC_BASE = "http://keycloak.test/realms/mirai"
LLM_BASE = "http://llm.test"

FAKE_ACCESS_TOKEN = make_jwt({"sub": "user-1", "email": "user@test.local", "exp": 9_999_999_999})
FAKE_REFRESH_TOKEN = "refresh-token-abc"
RELAY_CLIENT_ID = "relay-client-001"
RELAY_CLIENT_KEY = "relay-key-secret"
LLM_SECRET_TOKEN = "llm-secret-token"

# DM public config (step 1): keycloak endpoints + no LLM secrets.
# Keys must match what _flat_keycloak() recognises (see entrypoint._keycloak_config).
DM_PUBLIC_CONFIG = {
    "configVersion": 1,
    "settings": {
        # Keycloak — recognised by _flat_keycloak via authorization_endpoint / token_endpoint
        "authorization_endpoint": f"{KC_BASE}/protocol/openid-connect/auth",
        "token_endpoint": f"{KC_BASE}/protocol/openid-connect/token",
        "userinfo_endpoint": f"{KC_BASE}/protocol/openid-connect/userinfo",
        "clientId": "libreoffice-plugin",
        "telemetryEnabled": False,
        # No LLM secrets on first fetch
        "llm_base_urls": "",
        "llm_api_tokens": "",
        "endpoints": {
            "enroll": f"{BOOTSTRAP_URL}/enroll",
        },
    },
}

# DM config returned after enrollment (relay headers present → secrets unlocked).
DM_SECRET_CONFIG = {
    "configVersion": 1,
    "settings": {
        **DM_PUBLIC_CONFIG["settings"],
        "llm_base_urls": LLM_BASE,
        "llm_api_tokens": LLM_SECRET_TOKEN,
        "llm_default_models": "mistral:7b",
        "api_type": "chat",
    },
}

# Test class

class TestFullEnrollmentFlow(unittest.TestCase):
    """
    End-to-end enrollment flow without real network or LibreOffice.

    The PKCE callback socket server is real (bound to localhost).
    All other HTTP is routed through MockHttpRouter.
    """

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self._write_local_config()
        self.job = make_job(config_dir=self.tmpdir)

        self.router = MockHttpRouter()
        self._register_routes()

    def _write_local_config(self):
        """
        Write the user settings with bootstrap URL and Keycloak client settings.

        _authorization_code_flow reads keycloakClientId, keycloak_redirect_uri,
        and keycloak_allowed_redirect_uri directly from the local config file
        (via _get_config_from_file), so they must live here — not in DM config.
        """
        redirect_uri = f"http://localhost:{_free_port()}/callback"
        config = {
            "configVersion": 1,
            "enabled": True,
            "bootstrap_url": BOOTSTRAP_URL,
            "config_path": "/config/libreoffice/config.json",
            # PKCE client settings (read by _authorization_code_flow from local file)
            "keycloakClientId": "libreoffice-plugin",
            # L'URL d'AUTORISATION (celle ouverte dans le navigateur) est
            # toujours dérivée de l'émetteur + du realm lus ICI, jamais de
            # l'`authorization_endpoint` servi par le DM : le navigateur doit
            # atteindre le vrai SSO, jamais le relais. Le token_endpoint, lui,
            # reste surchargeable par le DM (appel programmatique, relayable).
            "keycloakIssuerUrl": "http://keycloak.test",
            "keycloakRealm": "mirai",
            "keycloak_redirect_uri": redirect_uri,
            "keycloak_allowed_redirect_uri": [redirect_uri],
            # Plancher du code : un callback manqué échoue en 60 s, pas 180 s.
            "keycloak_auth_timeout_seconds": 60,
        }
        seed_user_config(self.tmpdir, config)

    def _register_routes(self):
        # Step 1: public config (first call, before enrollment)
        self.router.add("GET", "/config/libreoffice/config.json",
                        body=DM_PUBLIC_CONFIG)
        # Step 4: Keycloak token exchange
        self.router.add("POST", "/protocol/openid-connect/token", body={
            "access_token": FAKE_ACCESS_TOKEN,
            "refresh_token": FAKE_REFRESH_TOKEN,
            "expires_in": 3600,
            "token_type": "Bearer",
        })
        # Step 5: enrollment
        self.router.add("POST", "/enroll", body={
            "relayClientId": RELAY_CLIENT_ID,
            "relayClientKey": RELAY_CLIENT_KEY,
            "relayKeyExpiresAt": 9_999_999_999,
        })

    def _patch_urlopen(self):
        return patch.object(self.job, "_urlopen", side_effect=self.router)

    def _patch_confirm(self, result=True):
        return patch.object(self.job, "_confirm_message", return_value=result)

    def _patch_enrollment_wizard(self, proceed=True):
        """Neutralise l'assistant d'enrôlement graphique.

        Au PREMIER enrôlement, `_authorization_code_flow` passe par
        `_show_enrollment_wizard` au lieu d'un simple `_confirm_message`. Hors
        LibreOffice, le wizard échoue à construire son dialogue et retombe sur
        `(False, None, None, None, None)` : le flux sortirait avant même
        d'ouvrir le navigateur. On rend ici la décision de l'utilisateur, sans
        la couche graphique.
        """
        return patch.object(
            self.job, "_show_enrollment_wizard",
            return_value=(proceed, None, None, None, None))

    def _patch_show_message(self):
        return patch.object(self.job, "_show_message", return_value=None)

    # Step 1 + 2: Bootstrap config fetch — no relay headers

    def test_01_bootstrap_config_fetch_no_relay_headers(self):
        """
        Steps 1-2: Plugin fetches public config from DM.
        First call must NOT carry relay headers.
        """
        with self._patch_urlopen():
            config = self.job._fetch_config(force=True)

        self.assertIsNotNone(config, "Bootstrap config should be returned")

        calls = self.router.calls_for("GET", "/config/libreoffice/config.json")
        self.assertGreaterEqual(len(calls), 1, "At least one GET /config call expected")

        first_headers = {k.lower(): v for k, v in calls[0]["headers"].items()}
        self.assertNotIn("x-relay-client", first_headers,
                         "No relay headers on first bootstrap fetch")
        self.assertNotIn("x-relay-key", first_headers,
                         "No relay key header on first bootstrap fetch")

    # Steps 3 + 4: PKCE — browser opens, code received, tokens stored

    def test_02_pkce_flow_stores_tokens(self):
        """
        Steps 3-4: PKCE flow completes → access_token + refresh_token stored.
        webbrowser.open is intercepted; the auth code is sent automatically to the
        local callback server started by _wait_for_auth_code.
        """
        captured = {}

        def fake_browser_open(url):
            captured["auth_url"] = url
            _pkce_auto_callback(url, delay=0.2)

        # Pre-load DM config so keycloak endpoints are available
        self.job.config_cache = DM_PUBLIC_CONFIG
        self.job.config_loaded_at = time.time()

        with self._patch_urlopen(), \
             self._patch_confirm(True), \
             self._patch_enrollment_wizard(True), \
             self._patch_show_message(), \
             patch("webbrowser.open", side_effect=fake_browser_open):
            _joining_new_threads(lambda: self.job._authorization_code_flow(DM_PUBLIC_CONFIG))

        self.assertIn("auth_url", captured, "webbrowser.open must have been called")

        # Verify PKCE parameters in auth URL
        params = urllib.parse.parse_qs(urllib.parse.urlparse(captured["auth_url"]).query)
        self.assertEqual(params.get("response_type"), ["code"], "response_type must be 'code'")
        self.assertEqual(params.get("code_challenge_method"), ["S256"], "S256 challenge required")
        self.assertIn("code_challenge", params, "code_challenge must be present")
        self.assertIn("state", params, "state must be present")

        # Keycloak /token must have been called
        self.assertTrue(
            self.router.called("POST", "/protocol/openid-connect/token"),
            "Keycloak /token endpoint must be called for code exchange"
        )

        # Tokens must be stored (memory / credential store, never a file)
        self.assertTrue(self.job._get_config_from_file("access_token", ""),
                        "access_token must be stored")
        self.assertTrue(self.job._get_config_from_file("refresh_token", ""),
                        "refresh_token must be stored")

    def _run_pkce_flow(self, browser):
        self.job.config_cache = DM_PUBLIC_CONFIG
        self.job.config_loaded_at = time.time()
        with self._patch_urlopen(), \
             self._patch_confirm(True), \
             self._patch_enrollment_wizard(True), \
             self._patch_show_message() as shown, \
             patch("webbrowser.open", side_effect=browser):
            _joining_new_threads(lambda: self.job._authorization_code_flow(DM_PUBLIC_CONFIG))
        return shown

    def _exchanged_codes(self):
        return [urllib.parse.parse_qs(call["data"].decode())["code"][0]
                for call in self.router.calls_for("POST", "/protocol/openid-connect/token")]

    def _sign_in_pages(self, answer=_send_callback):
        """Paramètres de chaque page de connexion ouverte, `answer(url)` jouant le
        navigateur, et le mock des messages affichés."""
        pages = []

        def browser(url):
            pages.append(dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query)))
            answer(url)

        shown = self._run_pkce_flow(browser)
        return pages, shown

    def test_02k_the_sign_in_asks_for_a_session_that_outlives_the_browser(self):
        for enrolled in (False, True):
            with self.subTest(enrolled=enrolled):
                self.job.set_config("enrolled", enrolled)
                [page], _ = self._sign_in_pages()
                self.assertEqual(page["scope"], "openid profile email offline_access")

    def _token_endpoint_answers(self, *answers):
        """Réponses successives du point de jeton, avant celle qui connecte."""
        self.router = MockHttpRouter()
        for answer in answers:
            self.router.add("POST", "/protocol/openid-connect/token", once=True, **answer)
        self._register_routes()

    def _session(self):
        return (self.job._get_config_from_file("access_token", ""),
                self.job._get_config_from_file("refresh_token", ""))

    def _client_without_long_session(self, url):
        """Keycloak refuse la portée avant même d'afficher sa page de connexion."""
        if "offline_access" in url:
            _send_callback(url, error="invalid_scope", error_description="Invalid scopes: openid")
        else:
            _send_callback(url)

    def test_02l_a_client_refused_the_long_session_signs_in_with_a_short_one(self):
        with self.assertLogs(level="INFO") as logs:
            pages, shown = self._sign_in_pages(self._client_without_long_session)
        self.assertEqual([page.get("scope") for page in pages],
                         ["openid profile email offline_access", None])
        self.assertEqual(self._session(), (FAKE_ACCESS_TOKEN, FAKE_REFRESH_TOKEN))
        shown.assert_not_called()
        self.assertTrue(any("long session refused (invalid_scope)" in line
                            for line in logs.output))
        self.assertTrue(any("Invalid scopes: openid" in line for line in logs.output))

    def test_02m_a_user_refused_the_long_session_signs_in_with_a_short_one(self):
        """L'utilisateur n'a pas le rôle `offline_access` : Keycloak ne le dit qu'à
        l'échange du code, la seconde demande repart donc de la page de connexion."""
        self._token_endpoint_answers(_LONG_SESSION_NOT_ALLOWED)
        with self.assertLogs(level="INFO") as logs:
            pages, shown = self._sign_in_pages()
        self.assertEqual([page.get("scope") for page in pages],
                         ["openid profile email offline_access", None])
        self.assertNotEqual(pages[0]["state"], pages[1]["state"])
        self.assertEqual(self._session(), (FAKE_ACCESS_TOKEN, FAKE_REFRESH_TOKEN))
        shown.assert_not_called()
        self.assertTrue(any("long session refused (not_allowed)" in line
                            for line in logs.output))
        self.assertTrue(any("Offline tokens not allowed for the user or client" in line
                            for line in logs.output))

    def test_02s_each_code_is_exchanged_with_the_verifier_of_its_own_page(self):
        """Keycloak refuse un code dont le `code_verifier` ne répond pas au
        `code_challenge` de la page qui l'a donné."""
        self._token_endpoint_answers(_LONG_SESSION_NOT_ALLOWED)
        pages, _ = self._sign_in_pages()
        verifiers = [urllib.parse.parse_qs(call["data"].decode())["code_verifier"][0]
                     for call in self.router.calls_for("POST", "/protocol/openid-connect/token")]
        self.assertEqual([page["code_challenge"] for page in pages], [
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .decode().rstrip("=") for verifier in verifiers])
        self.assertEqual(len(set(verifiers)), 2)

    def test_02t_the_code_exchange_outlasts_the_wait_of_the_device_management(self):
        """Le Device Management laisse 30 s à Keycloak pour répondre à son relais."""
        self._sign_in_pages()
        [exchange] = self.router.calls_for("POST", "/protocol/openid-connect/token")
        self.assertEqual(exchange["timeout"], 35)

    def _assert_sign_in_failure_shown(self, shown, reason):
        shown.assert_called_once()
        self.assertEqual(shown.call_args.args, (
            t("enroll.failed_conn_title"), t("enroll.error_config_text", error=reason)))
        self.assertEqual(self._session(), ("", ""))

    def test_02n_a_refused_code_exchange_is_shown_with_its_reason(self):
        self._token_endpoint_answers(_CODE_NOT_VALID)
        with self.assertLogs(level="INFO") as logs:
            pages, shown = self._sign_in_pages()
        self.assertEqual(len(pages), 1)
        self._assert_sign_in_failure_shown(shown, "invalid_grant")
        self.assertTrue(any("invalid_grant" in line and "Code not valid" in line
                            for line in logs.output))
        self.assertEqual([line for line in logs.output if "FAKE_AUTH_CODE" in line], [])

    def test_02o_a_code_exchange_without_a_readable_answer_is_shown(self):
        for answer in ({"error": urllib.error.URLError("hors ligne")},
                       {"status": 502}, {"status": 502, "body": "<html>Bad gateway</html>"},
                       {"body": "<html>Portail captif</html>"}, {"body": "[]"}):
            with self.subTest(**answer):
                self._token_endpoint_answers(answer)
                pages, shown = self._sign_in_pages()
                self.assertEqual(len(pages), 1)
                self._assert_sign_in_failure_shown(shown, t("enroll.unknown_error"))

    def test_02p_a_short_session_refused_too_is_shown_after_a_single_retry(self):
        pages, shown = self._sign_in_pages(
            lambda url: _send_callback(url, error="invalid_scope"))
        self.assertEqual(len(pages), 2)
        self._assert_sign_in_failure_shown(shown, "invalid_scope")

    def test_02q_another_refusal_does_not_ask_twice(self):
        with self.assertLogs(level="INFO") as logs:
            pages, shown = self._sign_in_pages(lambda url: _send_callback(
                url, error="access_denied", error_description="User denied consent"))
        self.assertEqual(len(pages), 1)
        self._assert_sign_in_failure_shown(shown, "access_denied")
        self.assertTrue(any("access_denied" in line and "User denied consent" in line
                            for line in logs.output))

    def test_02r_the_log_names_the_type_of_the_refresh_token_never_the_token(self):
        for refresh_token, kind in ((make_jwt({"typ": "Offline"}), "Offline"),
                                    (make_jwt({"typ": "Refresh"}), "Refresh"),
                                    ("opaque-refresh-token", "unknown")):
            with self.subTest(kind=kind):
                self._token_endpoint_answers({"body": {"access_token": FAKE_ACCESS_TOKEN,
                                                       "refresh_token": refresh_token}})
                with self.assertLogs(level="INFO") as logs:
                    self._sign_in_pages()
                self.assertTrue(any(f"refresh token type: {kind}" in line
                                    for line in logs.output))
                self.assertEqual([line for line in logs.output
                                  if refresh_token in line or FAKE_ACCESS_TOKEN in line], [])

    def _sign_in_without_boxes(self, browser, **caller):
        """Une connexion menée par un appelant qui montre lui-même l'attente ; le
        test échoue si une boîte de dialogue s'ouvre."""
        with self._patch_urlopen(), self._patch_confirm() as confirm, \
             self._patch_enrollment_wizard() as wizard, \
             self._patch_show_message() as message, \
             patch("webbrowser.open", side_effect=browser):
            client, problems = sign_in.client_of(self.job, DM_PUBLIC_CONFIG)
            self.assertEqual(problems, [])
            outcome = sign_in.open_session(self.job, client, **caller)
        for box in (confirm, wizard, message):
            box.assert_not_called()
        return outcome

    def test_02u_a_sign_in_shows_no_box_and_reports_the_wait_to_its_caller(self):
        ticks = []
        outcome = self._sign_in_without_boxes(
            lambda url: _pkce_auto_callback(url, delay=0.3), tick=lambda: ticks.append(1))
        self.assertEqual(outcome, (FAKE_ACCESS_TOKEN, None))
        self.assertEqual(self._session(), (FAKE_ACCESS_TOKEN, FAKE_REFRESH_TOKEN))
        self.assertTrue(ticks)

    def test_02y_the_page_is_opened_by_the_caller_that_asks_to(self):
        opened = []

        def browse(url):
            opened.append(url)
            _pkce_auto_callback(url)
            return True

        outcome = self._sign_in_without_boxes(
            lambda url: self.fail("la page est ouverte deux fois"), browse=browse)
        self.assertEqual(outcome, (FAKE_ACCESS_TOKEN, None))
        self.assertEqual(len(opened), 1)

    def test_02z_a_page_its_caller_could_not_open_ends_the_sign_in(self):
        outcome = self._sign_in_without_boxes(lambda url: True, browse=lambda url: False)
        self.assertEqual(outcome, (None, "browser_unavailable"))

    def test_02v_a_sign_in_cancelled_by_its_caller_keeps_the_session(self):
        self.job.set_config("access_token", "acces-ancien")
        self.job.set_config("refresh_token", "renouvellement-ancien")
        cancel = threading.Event()

        def browser(url):
            cancel.set()
            return True

        self.assertEqual(self._sign_in_without_boxes(browser, cancel_event=cancel),
                         (None, "cancelled_by_user"))
        self.assertEqual(self._session(), ("acces-ancien", "renouvellement-ancien"))

    def test_02w_a_sign_in_that_cannot_start_says_what_is_missing(self):
        incomplete, refused = t("msg.kc_incomplete_title"), t("msg.kc_invalid_title")
        for setting, value, messages in (
                ("keycloakClientId", "", [(incomplete, t("msg.kc_client_id_missing"))]),
                ("keycloakIssuerUrl", "", [(incomplete, t("msg.kc_endpoints_missing"))]),
                ("keycloak_redirect_uri", "http://localhost:1/ailleurs",
                 [(refused, t("msg.kc_invalid_body")),
                  (incomplete, t("msg.kc_redirect_missing"))])):
            with self.subTest(setting=setting):
                self._write_local_config()
                seed_user_config(self.tmpdir, {**read_user_config(self.tmpdir), setting: value})
                job = make_job(config_dir=self.tmpdir)
                with patch.object(job, "_show_message") as shown:
                    self.assertEqual(sign_in.client_of(job, {}), (None, messages))
                    shown.assert_not_called()
                    job._authorization_code_flow({})
                self.assertEqual([call.args for call in shown.call_args_list], messages)

    def _wait_for_a_browser_that_never_comes_back(self):
        """Ce que rend la connexion, et les secondes qu'elle a attendues."""
        slept = [0.0]
        clock = MagicMock(wraps=time, time=lambda: slept[0],
                          sleep=lambda duration: slept.append(slept.pop() + duration))
        with patch.object(entrypoint, "time", clock):
            outcome = self._sign_in_without_boxes(lambda url: True)
        return outcome, slept[0]

    def test_02x_the_wait_for_the_browser_lasts_what_the_configuration_says(self):
        """Jamais moins d'une minute : le temps de saisir un mot de passe. Un réglage
        illisible laisse les trois minutes par défaut."""
        for configured, seconds in (("abc", 180), (5, 60), (600, 600)):
            with self.subTest(configured=configured):
                self.job.set_config("keycloak_auth_timeout_seconds", configured)
                outcome, waited = self._wait_for_a_browser_that_never_comes_back()
                self.assertEqual(outcome, (None, "timeout"))
                self.assertAlmostEqual(waited, seconds, delta=1)

    def test_02b_callback_sent_as_the_browser_opens_is_received(self):
        """Avec une session SSO ouverte, Keycloak redirige aussitôt : le serveur
        de callback écoute déjà quand le navigateur s'ouvre."""
        self._run_pkce_flow(_send_callback)
        self.assertEqual(self._exchanged_codes(), ["FAKE_AUTH_CODE"])

    def test_02c_callback_without_the_state_of_the_request_is_refused(self):
        statuses = []

        def browser(url):
            statuses.append(_send_callback(url, code="FORGED", state="forged-state"))
            statuses.append(_send_callback(url, code="FORGED", state=None))
            _pkce_auto_callback(url)

        self._run_pkce_flow(browser)
        self.assertEqual(statuses, [400, 400])
        self.assertEqual(self._exchanged_codes(), ["FAKE_AUTH_CODE"])

    def test_02e_log_keeps_no_authorization_parameter(self):
        urls = []

        def browser(url):
            urls.append(url)
            _send_callback(url)

        with self.assertLogs(level="INFO") as logs:
            self._run_pkce_flow(browser)
        params = urllib.parse.parse_qs(urllib.parse.urlparse(urls[0]).query)
        secrets = ["FAKE_AUTH_CODE", params["state"][0], params["code_challenge"][0]]
        self.assertTrue(any("PKCE callback received" in line for line in logs.output))
        self.assertEqual([line for line in logs.output if any(s in line for s in secrets)], [])

    def test_02d_callback_server_is_not_reachable_from_the_network(self):
        address = _non_loopback_address()
        if address is None:
            self.skipTest("aucune interface réseau hors boucle locale")
        reached = []

        def browser(url):
            redirect = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["redirect_uri"][0]
            try:
                socket.create_connection((address, urllib.parse.urlparse(redirect).port),
                                         timeout=2).close()
                reached.append(True)
            except OSError:
                reached.append(False)
            _send_callback(url)

        self._run_pkce_flow(browser)
        self.assertEqual(reached, [False])

    def _run_pkce_flow_with_libreoffice_shell(self, python_browser, shell_execute=None):
        """Flux PKCE où le service SystemShellExecute de LibreOffice ouvre la page,
        donc envoie le callback ; rend les URL qu'il a ouvertes et le mock des
        messages affichés. `shell_execute` remplace l'ouverture par LibreOffice."""
        opened = []
        services = self.job.ctx.getServiceManager()
        others = services.createInstanceWithContext.return_value
        shell = MagicMock()
        shell.execute.side_effect = shell_execute or (
            lambda url, *args: (opened.append(url), _send_callback(url)))
        # Tout autre service reste le mock partagé, quelle que soit la signature
        # de l'appel (nom seul, ou nom et contexte).
        services.createInstanceWithContext.side_effect = lambda name, *args: (
            shell if name == "com.sun.star.system.SystemShellExecute" else others)
        shown = self._run_pkce_flow(python_browser)
        return opened, shown

    def test_02f_without_a_browser_for_python_libreoffice_opens_the_login_page(self):
        opened, _ = self._run_pkce_flow_with_libreoffice_shell(lambda url: False)
        self.assertEqual(len(opened), 1)
        self.assertEqual(self._exchanged_codes(), ["FAKE_AUTH_CODE"])

    def test_02g_a_failing_python_browser_falls_back_to_libreoffice(self):
        def browser(url):
            raise webbrowser.Error("could not locate runnable browser")

        opened, _ = self._run_pkce_flow_with_libreoffice_shell(browser)
        self.assertEqual(len(opened), 1)
        self.assertEqual(self._exchanged_codes(), ["FAKE_AUTH_CODE"])

    def test_02h_login_page_opened_by_python_is_not_opened_again(self):
        opened, _ = self._run_pkce_flow_with_libreoffice_shell(
            lambda url: _send_callback(url) == 200)
        self.assertEqual(opened, [])
        self.assertEqual(self._exchanged_codes(), ["FAKE_AUTH_CODE"])

    def test_02i_log_keeps_no_authorization_parameter_when_libreoffice_fails(self):
        """L'exception de LibreOffice cite l'URL complète, state et code_challenge
        compris : le journal n'en garde que le type."""
        urls = []

        def browser(url):
            urls.append(url)
            return False

        def shell_execute(url, *args):
            # Le callback part d'abord : le test n'attend pas le délai du flux.
            _send_callback(url)
            raise RuntimeError(
                f"XSystemShellExecute.execute URIS_ONLY with non-absolute URI reference {url}")

        with self.assertLogs(level="INFO") as logs:
            self._run_pkce_flow_with_libreoffice_shell(browser, shell_execute)
        params = urllib.parse.parse_qs(urllib.parse.urlparse(urls[0]).query)
        secrets = [params["state"][0], params["code_challenge"][0]]
        self.assertEqual([line for line in logs.output if any(s in line for s in secrets)], [])
        self.assertTrue(any("RuntimeError" in line for line in logs.output))

    def test_02j_when_libreoffice_opens_no_browser_either_the_user_is_told_at_once(self):
        """Ni Python ni LibreOffice n'ouvrent la page : message immédiat au lieu
        du délai d'attente."""
        def shell_execute(url, *args):
            raise RuntimeError("no https handler")

        started = time.time()
        opened, shown = self._run_pkce_flow_with_libreoffice_shell(lambda url: False, shell_execute)
        self.assertLess(time.time() - started, 10)
        self.assertEqual(opened, [])
        self.assertEqual(self._exchanged_codes(), [])
        shown.assert_called_once()
        self.assertIn(t("msg.no_browser"), shown.call_args.args[1])

    def test_02e_relogin_failure_is_shown(self):
        """Poste déjà enrôlé : la reconnexion passe sans wizard, son échec
        s'affiche quand même."""
        self.job.set_config("enrolled", True)
        shown = self._run_pkce_flow(lambda url: _send_callback(url, error="access_denied"))
        shown.assert_called_once()
        self.assertIn("access_denied", shown.call_args.args[1])

    # Steps 5 + 6: Device Management enrollment

    def test_03_enroll_stores_relay_credentials(self):
        """
        Steps 5-6: POST /enroll with Bearer token → relay credentials stored.
        """
        # Pre-load tokens so _ensure_access_token skips interactive PKCE
        self.job.set_config("access_token", FAKE_ACCESS_TOKEN)
        # Pre-load DM config so enroll endpoint is found
        self.job.config_cache = DM_PUBLIC_CONFIG
        self.job.config_loaded_at = time.time()

        with self._patch_urlopen(), self._patch_show_message():
            self.job._ensure_device_management_state()

        # Enrollment POST must have occurred
        self.assertTrue(
            self.router.called("POST", "/enroll"),
            "POST /enroll must be called"
        )

        # Bearer token must be in enrollment request
        enroll_calls = self.router.calls_for("POST", "/enroll")
        enroll_headers = {k.lower(): v for k, v in enroll_calls[0]["headers"].items()}
        auth = enroll_headers.get("authorization", "")
        self.assertIn("Bearer", auth, "Enrollment must use Authorization: Bearer <token>")

        # Relay credentials persisted
        self.assertEqual(self.job._get_config_from_file("relay_client_id", ""), RELAY_CLIENT_ID,
                         "relayClientId must be persisted")
        self.assertEqual(self.job._get_config_from_file("relay_client_key", ""),
                         RELAY_CLIENT_KEY, "relayClientKey must be persisted")
        saved = read_user_config(self.tmpdir)
        self.assertTrue(saved.get("enrolled"), "enrolled flag must be True")

    def _enroll_answers(self, body):
        self.router = MockHttpRouter()
        self.router.add("POST", "/enroll", body=body)
        self._register_routes()

    def _seed_valid_relay_credentials(self):
        self.job.set_config("relay_client_id", RELAY_CLIENT_ID)
        self.job.set_config("relay_client_key", RELAY_CLIENT_KEY)
        self.job.set_config("relay_key_expires_at", int(time.time()) + 3600)

    def _enroll(self):
        self.job.set_config("access_token", FAKE_ACCESS_TOKEN)
        self.job.config_cache = DM_PUBLIC_CONFIG
        self.job.config_loaded_at = time.time()
        with self._patch_urlopen(), self._patch_show_message():
            self.job._ensure_device_management_state()

    def test_03b_enroll_without_relay_pair_leaves_the_device_unenrolled(self):
        self._enroll_answers({})
        self._enroll()
        self.assertTrue(self.router.called("POST", "/enroll"))
        self.assertFalse(read_user_config(self.tmpdir).get("enrolled"))

    def test_03c_valid_relay_credentials_mark_the_device_enrolled(self):
        self._seed_valid_relay_credentials()
        self._enroll()
        self.assertFalse(self.router.called("POST", "/enroll"))
        self.assertTrue(read_user_config(self.tmpdir).get("enrolled"))

    def _wizard_last_screen(self, dialog=None, browser=_send_callback, clicks=()):
        """Titre, texte et bouton du dernier écran du wizard, après connexion SSO.
        `clicks` : clics de l'utilisateur en attente, que `browser` peut y ajouter."""
        state = {"step": 4, "cancelled": False}
        screens = []
        dialog = dialog or MagicMock()

        def update(title, text, label, step, **kwargs):
            screens.append((title, text, kwargs.get("btn_next")))

        def click():
            """Le clic arrive avec les événements que pompe l'extension."""
            while clicks:
                clicks.pop()()
            if screens and screens[-1][2]:
                state["step"] += 1
                dialog.click_on_the_button()

        toolkit = MagicMock()
        toolkit.processEventsToIdle.side_effect = click
        wizard = (True, dialog, toolkit, update, state)
        self.job.config_cache = DM_PUBLIC_CONFIG
        self.job.config_loaded_at = time.time()
        with self._patch_urlopen(), \
             self._patch_show_message(), \
             patch.object(self.job, "_show_enrollment_wizard", return_value=wizard), \
             patch("webbrowser.open", side_effect=browser):
            self.job._authorization_code_flow(DM_PUBLIC_CONFIG)
        return screens[-1]

    def _assert_closed_by_the_click(self, dialog):
        """La fenêtre reste ouverte jusqu'au clic : l'utilisateur a pu lire le motif."""
        self.assertEqual([call[0] for call in dialog.method_calls
                          if call[0] in ("click_on_the_button", "dispose")],
                         ["click_on_the_button", "dispose"])

    def _wizard_outcome(self):
        """Titre final du wizard d'enrôlement, après connexion SSO."""
        return self._wizard_last_screen()[0]

    def test_03d_wizard_reports_success_with_a_relay_pair(self):
        self.assertEqual(self._wizard_outcome(), t("enroll.done_title"))

    def test_03h_wizard_reports_a_refused_code_exchange_then_closes(self):
        self._token_endpoint_answers(_CODE_NOT_VALID)
        dialog = MagicMock()
        self.assertEqual(self._wizard_last_screen(dialog), (
            t("enroll.failed_conn_title"),
            t("enroll.error_config_text", error="invalid_grant"), t("common.close")))
        self._assert_closed_by_the_click(dialog)

    def _cancel_on_page(self, number):
        """L'utilisateur clique « Annuler » quand s'ouvre la page `number` ; rend le
        titre affiché, le nombre de pages ouvertes et le dialogue."""
        self._token_endpoint_answers(_LONG_SESSION_NOT_ALLOWED)
        dialog = MagicMock()
        pages, clicks = [], []

        def cancel():
            cancel_button = dialog.getControl("wiz_btn_cancel")
            cancel_button.addActionListener.call_args.args[0].actionPerformed(None)

        def browser(url):
            pages.append(url)
            if len(pages) < number:
                _send_callback(url)
                return
            clicks.append(cancel)
            # Un clic jamais reçu laisserait le test attendre tout le délai de connexion.
            unheard = threading.Timer(5, _send_callback, [url], {"error": "access_denied"})
            self.addCleanup(unheard.cancel)
            unheard.daemon = True
            unheard.start()

        title, _, _ = self._wizard_last_screen(dialog, browser, clicks)
        return title, len(pages), dialog

    def test_03i_cancelling_the_sign_in_ends_it_on_either_page(self):
        """« Annuler » vaut aussi pendant la seconde page, celle de la session courte."""
        for number in (1, 2):
            with self.subTest(page=number):
                title, opened, dialog = self._cancel_on_page(number)
                self.assertEqual((title, opened), (t("enroll.cancelled_title"), number))
                self.assertEqual(self._session(), ("", ""))
                self._assert_closed_by_the_click(dialog)

    def test_03e_wizard_reports_failure_without_a_relay_pair(self):
        self._enroll_answers({})
        self.assertEqual(self._wizard_outcome(), t("enroll.failed_title"))

    def test_03f_wizard_reports_success_when_relay_credentials_are_still_valid(self):
        self._seed_valid_relay_credentials()
        self.assertEqual(self._wizard_outcome(), t("enroll.done_title"))
        self.assertFalse(self.router.called("POST", "/enroll"))

    def test_03g_wizard_reports_failure_when_the_relay_pair_is_already_expired(self):
        self._enroll_answers({"relayClientId": RELAY_CLIENT_ID,
                              "relayClientKey": RELAY_CLIENT_KEY,
                              "relayKeyExpiresAt": int(time.time()) - 60})
        self.assertEqual(self._wizard_outcome(), t("enroll.failed_title"))

    # Steps 7 + 8: Re-fetch config with relay headers → secrets returned

    def test_04_second_config_fetch_uses_relay_headers(self):
        """
        Steps 7-8: After enrollment, re-fetch includes X-Relay-Client + X-Relay-Key.
        """
        # Inject relay creds as if enrollment just completed
        self.job.set_config("relay_client_id", RELAY_CLIENT_ID)
        self.job.set_config("relay_client_key", RELAY_CLIENT_KEY)
        # Invalidate cache to force a fresh fetch
        self.job.config_cache = None
        self.job.config_loaded_at = 0

        with self._patch_urlopen():
            config = self.job._fetch_config(force=True)

        self.assertIsNotNone(config, "Config should be returned after enrollment")

        calls = self.router.calls_for("GET", "/config/libreoffice/config.json")
        self.assertGreaterEqual(len(calls), 1)

        relay_call = next(
            (c for c in calls
             if any(k.lower() in ("x-relay-client", "x-relay-key")
                    for k in c["headers"])),
            None,
        )
        self.assertIsNotNone(relay_call,
                             "At least one config fetch must include relay headers after enrollment")

    # Step 9: LLM call with correct credentials

    def test_05_llm_call_uses_secret_token(self):
        """
        Step 9: make_chat_request targets /chat/completions with the LLM secret token.
        """
        # Simulate post-enrollment state: config cache holds LLM secrets
        self.job.config_cache = DM_SECRET_CONFIG
        self.job.config_loaded_at = time.time()
        self.job.set_config("llm_base_urls", LLM_BASE)
        self.job.set_config("llm_api_tokens", LLM_SECRET_TOKEN)
        self.job.set_config("llm_default_models", "mistral:7b")

        with self._patch_urlopen():
            req = self.job.make_chat_request(
                [{"role": "system", "content": "Tu es un assistant."},
                 {"role": "user", "content": "Dis bonjour."}],
                max_tokens=50,
            )

        self.assertIsNotNone(req, "make_chat_request must return a Request object")
        req_headers = {k.lower(): v for k, v in dict(req.headers).items()}
        auth = req_headers.get("authorization", "")
        self.assertIn(LLM_SECRET_TOKEN, auth,
                      "LLM request must carry the secret token")
        self.assertIn("chat/completions", req.full_url,
                      "Chat API must target /chat/completions")

    # Golden path: all steps in sequence

    def test_06_full_sequence_in_order(self):
        """
        Runs steps 1 to 9 in sequence, verifying each stage of the
        device-management README Secure Relay Flow diagram.
        """
        captured_browser = {}

        def fake_browser(url):
            captured_browser["url"] = url
            _pkce_auto_callback(url, delay=0.2)

        # Steps 1-2: Bootstrap config (no relay headers)
        with self._patch_urlopen():
            config = self.job._fetch_config(force=True)
        self.assertIsNotNone(config, "Step 1: bootstrap config must be returned")
        step1 = self.router.calls_for("GET", "/config/libreoffice/config.json")
        self.assertFalse(
            any("x-relay-client" in {k.lower(): v for k, v in c["headers"].items()}
                for c in step1),
            "Step 1: no relay headers on first fetch"
        )
        self.router.calls.clear()

        # Steps 3-4: PKCE
        self.job.config_cache = DM_PUBLIC_CONFIG
        self.job.config_loaded_at = time.time()

        with self._patch_urlopen(), \
             self._patch_confirm(True), \
             self._patch_enrollment_wizard(True), \
             self._patch_show_message(), \
             patch("webbrowser.open", side_effect=fake_browser):
            _joining_new_threads(lambda: self.job._authorization_code_flow(DM_PUBLIC_CONFIG))

        self.assertIn("url", captured_browser, "Steps 3-4: browser must open for PKCE")
        self.assertTrue(self.router.called("POST", "/protocol/openid-connect/token"),
                        "Steps 3-4: Keycloak /token must be called")
        self.assertTrue(self.job._get_config_from_file("access_token", ""),
                        "Step 4: access_token must be stored")

        # Steps 5-6: Enrollment, run by the SSO flow in a background thread
        self.assertTrue(self.router.called("POST", "/enroll"),
                        "Step 5: POST /enroll must be called")
        self.assertEqual(self.job._get_config_from_file("relay_client_id", ""), RELAY_CLIENT_ID,
                         "Step 6: relay_client_id must be stored")
        saved = read_user_config(self.tmpdir)
        self.assertTrue(saved.get("enrolled"), "Step 6: enrolled flag must be set")
        self.router.calls.clear()

        # Steps 7-8: Re-fetch with relay headers
        self.job.config_cache = None
        self.job.config_loaded_at = 0
        # Garde de récursion : _ensure_device_management_state a pu la laisser
        # armée. Sans cette remise à zéro, _fetch_config sort immédiatement et
        # l'assertion suivante porte sur une liste d'appels vide — donc verte
        # pour de mauvaises raisons, ou rouge sans rapport avec les en-têtes.
        self.job._fetching_config = False

        with self._patch_urlopen():
            self.job._fetch_config(force=True)

        dm_calls = self.router.calls_for("GET", "/config/libreoffice/config.json")
        self.assertTrue(dm_calls, "Steps 7-8: le re-fetch doit réellement partir")
        has_relay = any(
            "x-relay-client" in {k.lower(): v for k, v in c["headers"].items()}
            for c in dm_calls
        )
        self.assertTrue(has_relay, "Steps 7-8: config re-fetch must include relay headers")
        self.router.calls.clear()

        # Step 9: LLM request
        self.job.config_cache = DM_SECRET_CONFIG
        self.job.config_loaded_at = time.time()
        self.job.set_config("llm_base_urls", LLM_BASE)
        self.job.set_config("llm_api_tokens", LLM_SECRET_TOKEN)

        with self._patch_urlopen():
            req = self.job.make_chat_request([{"role": "user", "content": "Dis bonjour."}],
                                             max_tokens=20)

        req_headers = {k.lower(): v for k, v in dict(req.headers).items()}
        self.assertIn(LLM_SECRET_TOKEN, req_headers.get("authorization", ""),
                      "Step 9: LLM request must carry the secret credential")
        self.assertIn("chat/completions", req.full_url,
                      "Step 9: LLM call must target /chat/completions")

"""Le jeton que l'extension présente à l'IA : d'où il vient, sous quel en-tête,
quand il expire, comment la session se renouvelle et ce que fait une requête
refusée (401)."""

import logging
import threading
import time
import urllib.error
from unittest.mock import MagicMock, patch

import pytest

from src.mirai import credentials, entrypoint, local_config
from src.mirai.calc_prompt_function import PromptFunction
from src.mirai.core import orchestrator
from src.mirai.core.llm_client import LLMClient
from src.mirai.core.shell_facade import MainJobShell
from src.mirai.i18n import t
from tests.stubs.dm_responses import dm_response
from tests.stubs.uno_stubs import make_job, make_jwt, seed_user_config

DM = "https://dm-a.example"
SECOND_DM = "https://dm-b.example"
CONFIG = "/config/config.json"
LLM = "https://ia.example/v1"
CHAT = LLM + "/chat/completions"
TOKEN = "https://sso.example/realms/mirai/protocol/openid-connect/token"
EMAIL = "agent@ministere.example"
LATER = 4102444800
PAIR = {"relay_client_id": "client-1", "relay_client_key": "cle-1", "relay_dm_base": DM,
        "relay_key_expires_at": LATER}
MESSAGES = [{"role": "user", "content": "bonjour"}]
STREAM = (b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n'
          b'data: [DONE]\n\n')
REFUSED = {"error": {"code": "invalid_api_key", "message": "jeton refusé"}}
RENEWED = {"body": {"access_token": "acces-2", "refresh_token": "renouvellement-2"}}
REFUSED_RENEWAL = {"status": 400, "body": {"error": "invalid_grant"}}
ENROLLED = {"relayClientId": "client-2", "relayClientKey": "cle-2", "relayKeyExpiresAt": LATER}


@pytest.fixture(autouse=True)
def _models(network):
    """La liste des modèles du service d'IA, pour les tests qui la demandent."""
    network.on("GET", "/models", {"data": [{"id": "modele"}]})


@pytest.fixture(autouse=True)
def _known_service(package):
    """L'extension connaît l'adresse du service d'IA avant toute réponse du Device
    Management."""
    package(llm_base_urls=LLM)


@pytest.fixture
def developer_version(package):
    """La même en version développeur, où l'utilisateur peut enregistrer sa clé."""
    package(llm_base_urls=LLM, developer=True)


def _job(tmp_path, paired=True, background_refresh=False, **settings):
    """Un poste rattaché au Device Management `DM`, sans télémétrie ; `paired`, il
    tient une paire relais valide et une reprise ne l'enrôle pas."""
    seed_user_config(str(tmp_path), {"enabled": True, "bootstrap_urls": [DM],
                                     "telemetryEnabled": False,
                                     **(PAIR if paired else {}), **settings})
    return make_job(config_dir=str(tmp_path), background_refresh=background_refresh)


def _answer(**settings):
    """Une réponse /config sans jeton pour l'IA, complétée de `settings` sous `config`."""
    served = dm_response("v2")
    del served["config"]["llmToken"]
    served["config"].update(settings)
    return served


def _warm(job):
    """Une reprise : la réponse /config est alors en cache."""
    return MainJobShell(job).recover_llm_auth()


def _build(job):
    """La requête de chat que le moteur enverrait."""
    return MainJobShell(job).build_chat_request(MESSAGES)


def _request(job):
    """La requête de chat d'une demande de la palette : elle s'assure d'abord
    d'une configuration fraîche."""
    shell = MainJobShell(job)
    shell.wait_for_config("run")
    return shell.build_chat_request(MESSAGES)


def _presented(request, name="Authorization"):
    return {key.lower(): value for key, value in request.header_items()}.get(name.lower())


def _step(job):
    """Un aller du moteur vers l'IA, sur le faux réseau."""
    return LLMClient(MainJobShell(job)).step(MESSAGES)


def _chats(network):
    """L'en-tête `Authorization` de chaque requête de chat partie, dans l'ordre."""
    return [sent.header("Authorization")
            for sent in network.requests("POST", "/chat/completions")]


def _addin(config_dir):
    """L'add-in =PROMPT() d'un LibreOffice dont le profil est `config_dir`."""
    ctx = MagicMock()
    ctx.getServiceManager.return_value.createInstanceWithContext.return_value.UserConfig = (
        str(config_dir))
    return PromptFunction(ctx)


def _session(expires_in=3600):
    """Le jeton d'accès d'une session ouverte, valable encore `expires_in` secondes."""
    return make_jwt({"email": EMAIL, "exp": int(time.time()) + expires_in})


@pytest.mark.parametrize("served, presented", [
    (_answer(llmToken="jeton-du-dm", llm_api_tokens="jeton-du-cache", llmTokenExpiresAt=LATER),
     "jeton-du-cache"),
    (_answer(llmToken="jeton-du-dm", llm_api_tokens="sixcar", llmTokenExpiresAt=LATER),
     "sixcar"),
    (_answer(llmToken="jeton-du-dm", llm_api_tokens="court", llmTokenExpiresAt=LATER),
     "jeton-du-dm"),
    (_answer(llmToken="jeton-du-dm", llmTokenExpiresAt=LATER), "jeton-du-dm"),
], ids=["llm_api_tokens", "llm_api_tokens-of-six-characters",
        "llm_api_tokens-under-six-characters", "llmToken"])
@pytest.mark.usefixtures("developer_version")
def test_the_token_of_the_answer_comes_before_the_key_of_the_user(
        tmp_path, network, served, presented):
    """`llm_api_tokens` de la réponse en cache s'il a six caractères ou plus, sinon
    la copie en mémoire du jeton de la réponse (`llmToken` d'abord)."""
    network.on("GET", CONFIG, served)
    job = _job(tmp_path, llm_api_tokens="cle-utilisateur")
    _warm(job)
    assert _presented(_build(job)) == "Bearer " + presented


@pytest.mark.usefixtures("developer_version")
def test_the_token_of_the_device_management_in_memory_comes_before_the_key_of_the_user(
        tmp_path, network):
    job = _job(tmp_path, llm_api_tokens="cle-utilisateur")
    credentials.remember(credentials.DM_LLM_TOKEN, "jeton-du-dm")
    assert _presented(_build(job)) == "Bearer jeton-du-dm"


@pytest.mark.usefixtures("developer_version")
def test_without_a_token_of_the_device_management_the_key_of_the_user_is_presented(
        tmp_path, network):
    assert _presented(_build(_job(tmp_path, llm_api_tokens="cle-utilisateur"))) == (
        "Bearer cle-utilisateur")


def test_without_any_token_the_default_is_given(tmp_path, network):
    assert _job(tmp_path).get_config("llm_api_tokens", "par-defaut") == "par-defaut"


@pytest.mark.parametrize("section, presented", [("config", "Bearer abc"), ("settings", None)])
def test_a_token_under_six_characters_is_presented_only_from_the_config_section(
        tmp_path, network, section, presented):
    """Sous `config`, la réponse remplit aussi la mémoire, qui ne compte pas les
    caractères."""
    network.on("GET", CONFIG, {section: {"llm_base_urls": LLM, "llm_api_tokens": "abc"}})
    job = _job(tmp_path)
    _warm(job)
    assert _presented(_build(job)) == presented


@pytest.mark.parametrize("section", ["config", "settings"])
@pytest.mark.parametrize("expires_in, presented", [
    (3600, "Bearer jeton-du-dm"), (120, "Bearer jeton-du-dm"), (30, "Bearer jeton-neuf")],
    ids=["valid", "two-minutes-left", "within-a-minute"])
def test_a_request_whose_token_expires_within_a_minute_asks_the_configuration_first(
        tmp_path, network, section, expires_in, presented):
    """Même avec une configuration de moins de cinq minutes : elle part avec le
    jeton que la nouvelle configuration apporte."""
    now = int(time.time())
    network.on("GET", CONFIG, {section: {
        "llm_base_urls": LLM, "llm_api_tokens": "jeton-du-dm",
        "llmTokenExpiresAt": now + expires_in}})
    network.on("GET", CONFIG, {section: {
        "llm_base_urls": LLM, "llm_api_tokens": "jeton-neuf", "llmTokenExpiresAt": now + 3600}})
    job = _job(tmp_path, background_refresh=True)
    _warm(job)
    assert _presented(_request(job)) == presented


@pytest.mark.parametrize("expires_in, presented", [
    (3600, "Bearer jeton-du-dm"), (30, "Bearer jeton-neuf")], ids=["valid", "within-a-minute"])
def test_a_request_whose_token_in_memory_expires_within_a_minute_asks_the_configuration_first(
        tmp_path, network, expires_in, presented):
    network.on("GET", CONFIG, _answer())
    network.on("GET", CONFIG, _answer(llm_api_tokens="jeton-neuf"))
    job = _job(tmp_path, background_refresh=True)
    _warm(job)
    credentials.remember(credentials.DM_LLM_TOKEN, "jeton-du-dm", int(time.time()) + expires_in)
    assert _presented(_request(job)) == presented


def test_a_token_about_to_expire_is_asked_again_only_thirty_seconds_after_a_failure(
        tmp_path, network, later):
    network.on("GET", CONFIG, {"config": {
        "llm_base_urls": LLM, "llm_api_tokens": "jeton-du-dm",
        "llmTokenExpiresAt": int(time.time()) + 30}})
    network.on("GET", CONFIG, status=503)
    job = _job(tmp_path, background_refresh=True)
    _warm(job)
    shell = MainJobShell(job)
    shell.wait_for_config("run")
    network.settle()
    failed = len(network.requests("GET", CONFIG))
    later(29)
    shell.wait_for_config("run")
    network.settle()
    within_the_pause = len(network.requests("GET", CONFIG))
    later(2)
    shell.wait_for_config("run")
    network.settle()
    assert failed > 1
    assert within_the_pause == failed
    assert len(network.requests("GET", CONFIG)) > failed


@pytest.mark.parametrize("served, session_presented", [
    (_answer(llmToken="jeton-expire", llmTokenExpiresAt=1), False), (_answer(), True)],
    ids=["proxy", "direct"])
def test_without_a_token_the_proxy_of_the_device_management_gets_no_session(
        tmp_path, network, served, session_presented):
    """Le proxy du Device Management, que signale la clé `llmToken` de la réponse, ne
    reçoit pas le jeton de la session ; la requête part quand même, sans en-tête."""
    network.on("GET", CONFIG, served)
    network.on("POST", "/chat/completions", STREAM)
    session = _session()
    job = _job(tmp_path, access_token=session)
    _warm(job)
    assert _step(job).text == "ok"
    assert _chats(network) == ["Bearer " + session if session_presented else None]


@pytest.mark.parametrize("llm, proxy", [
    (DM + "/llm/v1", True), ("https://dm-a.example.autre.example/llm/v1", True),
    ("https://ia.example/llm/v1", False), (DM + "/v1", False)],
    ids=["under-the-device-management", "other-host-with-the-same-start", "other-host",
         "other-path"])
def test_an_address_in_llm_v1_under_the_device_management_is_its_proxy(
        tmp_path, network, llm, proxy):
    """L'adresse de l'IA est comparée à celle du Device Management comme un texte
    qui commence pareil."""
    network.on("GET", CONFIG, {"config": {"llm_base_urls": llm}})
    session = _session()
    job = _job(tmp_path, access_token=session)
    _warm(job)
    assert _presented(_build(job)) == (None if proxy else "Bearer " + session)


@pytest.mark.parametrize("llm, proxy", [
    (SECOND_DM + "/llm/v1", True), (DM + "/llm/v1", False)],
    ids=["under-the-device-management-in-use", "under-the-first-one-configured"])
def test_after_a_failover_the_proxy_is_the_one_of_the_device_management_in_use(
        tmp_path, network, llm, proxy):
    """Le premier Device Management configuré ne répond pas, le second sert la
    configuration."""
    network.on("GET", DM + CONFIG, status=503)
    network.on("GET", SECOND_DM + CONFIG, {"config": {"llm_base_urls": llm}})
    session = _session()
    job = _job(tmp_path, bootstrap_urls=[DM, SECOND_DM], relay_dm_base=SECOND_DM,
               access_token=session)
    _warm(job)
    assert _presented(_build(job)) == (None if proxy else "Bearer " + session)


def test_without_a_device_management_no_session_token_is_presented(tmp_path, network):
    request = _build(_job(tmp_path, enabled=False, access_token=_session()))
    assert _presented(request) is None


@pytest.mark.parametrize("served", [
    _answer(llmToken="", llm_api_tokens=""),
    _answer(llmToken="jeton-expire", llmTokenExpiresAt=1),
    _answer(llm_api_tokens=""),
    _answer(llm_api_tokens="jeton-du-cache", llmTokenExpiresAt=1),
], ids=["proxy-without-a-token", "proxy-expired-token", "direct-without-a-token",
        "direct-expired-token"])
@pytest.mark.usefixtures("developer_version")
def test_without_a_valid_token_the_service_of_the_device_management_gets_no_key_of_the_user(
        tmp_path, network, served):
    """Un jeton échu ne part pas, et la clé que l'utilisateur a enregistrée pour son
    propre service ne prend pas sa place."""
    network.on("GET", CONFIG, served)
    job = _job(tmp_path, llm_api_tokens="cle-utilisateur")
    _warm(job)
    MainJobShell(job).refresh_models()
    network.settle()
    [models] = network.requests("GET", "/models")
    assert _presented(_build(job)) is None
    assert models.header("Authorization") is None


@pytest.mark.usefixtures("developer_version")
def test_with_the_login_settings_its_ai_service_gets_the_session_and_not_the_key_of_the_user(
        tmp_path, network):
    """Le Device Management annonce son service d'IA et les réglages Keycloak, sans
    jeton : ce service attend le jeton de la session."""
    network.on("GET", CONFIG, dm_response("keycloak"))
    session = _session()
    job = _job(tmp_path, llm_api_tokens="cle-utilisateur", access_token=session)
    _warm(job)
    MainJobShell(job).refresh_models()
    network.settle()
    [models] = network.requests("GET", "/models")
    assert _presented(_build(job)) == "Bearer " + session
    assert models.header("Authorization") == "Bearer " + session


def test_without_a_device_management_the_key_of_the_user_is_presented(tmp_path, network):
    job = _job(tmp_path, enabled=False, llm_api_tokens="cle-utilisateur", access_token=_session())
    assert _presented(_build(job)) == "Bearer cle-utilisateur"


@pytest.mark.parametrize("expires_in, renewed", [(90, False), (30, True), (-60, True)])
def test_a_session_is_renewed_once_it_expires_within_a_minute(
        tmp_path, network, expires_in, renewed):
    network.on("GET", CONFIG, dm_response("keycloak"))
    network.on("POST", TOKEN, {"access_token": "acces-renouvele"})
    session = _session(expires_in)
    job = _job(tmp_path, access_token=session, refresh_token="renouvellement-1")
    assert _presented(_build(job)) == "Bearer " + ("acces-renouvele" if renewed else session)


@pytest.mark.parametrize("session", [
    make_jwt({"email": EMAIL}), make_jwt({"email": EMAIL, "exp": "demain"}), "jeton-opaque"],
    ids=["without-exp", "exp-not-a-number", "not-a-jwt"])
def test_a_session_without_a_readable_expiry_is_never_renewed(tmp_path, network, session):
    network.on("GET", CONFIG, dm_response("keycloak"))
    job = _job(tmp_path, access_token=session, refresh_token="renouvellement-1")
    assert _presented(_build(job)) == "Bearer " + session
    assert network.requests("POST", TOKEN) == []


def test_a_session_whose_content_is_not_an_object_stops_the_request_before_it_leaves(
        tmp_path, network):
    """Le moteur rapporte une panne réseau."""
    network.on("GET", CONFIG, dm_response("keycloak"))
    job = _job(tmp_path, access_token=make_jwt([1]))
    assert _step(job).error == "network_error"
    assert network.requests("POST", "/chat/completions") == []


def test_the_token_of_the_device_management_expires_only_by_the_date_given_with_it(
        tmp_path, network):
    """Le jeton n'est pas lu : une échéance qu'il porterait ne compte pas."""
    token = make_jwt({"exp": int(time.time()) - 3600})
    network.on("GET", CONFIG, _answer(llmToken=token))
    job = _job(tmp_path)
    _warm(job)
    assert _presented(_build(job)) == "Bearer " + token


@pytest.mark.parametrize("settings, name, value", [
    ({}, "Authorization", "Bearer jeton-du-dm"),
    ({"authHeaderName": "X-Api-Key"}, "X-Api-Key", "Bearer jeton-du-dm"),
    ({"authHeaderName": "  "}, "Authorization", "Bearer jeton-du-dm"),
    ({"authHeaderPrefix": "Token"}, "Authorization", "Token jeton-du-dm"),
    ({"authHeaderPrefix": "Token "}, "Authorization", "Token jeton-du-dm"),
    ({"authHeaderPrefix": ""}, "Authorization", "Bearer jeton-du-dm"),
    ({"authHeaderPrefix": "   "}, "Authorization", "Bearer jeton-du-dm"),
], ids=["default", "name", "blank-name", "prefix", "prefix-ending-in-a-space", "empty-prefix",
        "blank-prefix"])
def test_the_token_goes_under_the_configured_header_and_prefix(
        tmp_path, network, settings, name, value):
    """Sur la requête de chat comme sur la liste des modèles. Une espace sépare
    toujours le préfixe du jeton, et un préfixe vide ou blanc devient `Bearer`."""
    job = _job(tmp_path, **settings)
    credentials.remember(credentials.DM_LLM_TOKEN, "jeton-du-dm")
    assert _presented(_build(job), name) == value
    MainJobShell(job).refresh_models()
    network.settle()
    [models] = network.requests("GET", "/models")
    assert models.header(name) == value


def test_the_header_of_the_device_management_wins_over_the_one_of_the_workstation(
        tmp_path, network):
    network.on("GET", CONFIG, _answer(llmToken="jeton-du-dm", authHeaderName="X-Dm-Key",
                                      authHeaderPrefix="Dm"))
    job = _job(tmp_path, authHeaderName="X-Poste-Key", authHeaderPrefix="Poste")
    _warm(job)
    request = _build(job)
    assert _presented(request, "X-Dm-Key") == "Dm jeton-du-dm"
    assert _presented(request, "X-Poste-Key") is None


@pytest.mark.parametrize("prefix, prompt", [
    ("   ", "cle-utilisateur"), ("", "Bearer cle-utilisateur")], ids=["blank", "empty"])
@pytest.mark.usefixtures("developer_version")
def test_prompt_sends_the_bare_key_under_a_blank_prefix(tmp_path, network, prefix, prompt):
    """L'assistant, lui, garde `Bearer`."""
    network.on("POST", "/chat/completions",
               {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})
    job = _job(tmp_path, llm_api_tokens="cle-utilisateur", authHeaderPrefix=prefix)
    assert _addin(tmp_path).prompt("bonjour") == "ok"
    assert _chats(network) == [prompt]
    assert _presented(_build(job)) == "Bearer cle-utilisateur"


def _renewing(tmp_path, network, answer, **settings):
    """Un poste à la session expirée, que son Device Management rattache au royaume
    Keycloak `mirai` ; `answer` décrit la réponse de son point de jeton."""
    network.on("GET", CONFIG, dm_response("keycloak"))
    network.on("POST", TOKEN, **answer)
    return _job(tmp_path, access_token=_session(-60), refresh_token="renouvellement-1",
                **settings)


class _FullVault:
    """Un coffre qui refuse toute nouvelle écriture ; il garde ce qu'il tient et
    laisse passer les effacements."""

    def __init__(self, held):
        self._held = held

    def get(self, name):
        return self._held.get(name)

    def set(self, name, value):
        return False

    def delete(self, name):
        self._held.delete(name)


def test_a_renewed_session_presents_its_new_token_and_keeps_the_refresh_token(
        tmp_path, network):
    """Quand le point de jeton n'en rend pas d'autre."""
    job = _renewing(tmp_path, network, {"body": {"access_token": "acces-2"}})
    assert _presented(_build(job)) == "Bearer acces-2"
    assert job.get_config("refresh_token", "") == "renouvellement-1"


def test_a_new_refresh_token_goes_to_the_vault(tmp_path, network):
    job = _renewing(tmp_path, network, RENEWED)
    _build(job)
    assert job.get_config("refresh_token", "") == "renouvellement-2"
    assert credentials.recall("refresh_token") == ""


def test_a_refresh_token_the_vault_refuses_is_kept_in_memory(tmp_path, network):
    job = _renewing(tmp_path, network, RENEWED)
    credentials.use_store(_FullVault(credentials.store()))
    _build(job)
    assert credentials.recall("refresh_token") == "renouvellement-2"
    assert job.get_config("refresh_token", "") == "renouvellement-2"


def test_the_tokens_of_a_renewed_session_are_written_to_no_file(tmp_path, network):
    job = _renewing(tmp_path, network, RENEWED)
    _build(job)
    written = "".join(path.read_text(errors="replace")
                      for path in tmp_path.rglob("*") if path.is_file())
    assert "acces-2" not in written
    assert "renouvellement-2" not in written


def test_the_access_token_of_a_renewed_session_stays_out_of_the_vault(tmp_path, network):
    _build(_renewing(tmp_path, network, RENEWED))
    assert credentials.store().get("access_token") is None


def test_the_lifetime_given_with_a_renewed_token_is_not_kept(
        tmp_path, network, fast_clock, monkeypatch):
    """Un jeton opaque renouvelé reste présenté une heure plus tard, malgré son
    `expires_in`."""
    monkeypatch.setattr(credentials, "time", fast_clock)
    job = _renewing(tmp_path, network, {"body": {"access_token": "acces-opaque", "expires_in": 60}})
    _build(job)
    fast_clock.sleep(3600)
    assert _presented(_build(job)) == "Bearer acces-opaque"
    assert len(network.requests("POST", TOKEN)) == 1


@pytest.mark.parametrize("answer", [
    {"status": 400, "body": {"error": "invalid_client"}}, {"status": 503},
    {"body": {"token_type": "Bearer"}}, {"body": ["invalid_grant"]},
    {"error": urllib.error.URLError("hors ligne")}],
    ids=["other-refusal", "server-error", "without-access-token", "not-an-object", "unreachable"])
def test_a_failed_renewal_erases_nothing(tmp_path, network, answer):
    """La session expirée n'est plus présentée, mais elle et son jeton de
    renouvellement restent."""
    job = _renewing(tmp_path, network, answer)
    expired = job.get_config("access_token", "")
    assert _presented(_build(job)) is None
    assert job.get_config("access_token", "") == expired
    assert job.get_config("refresh_token", "") == "renouvellement-1"


def test_a_refresh_token_refused_for_good_is_erased_and_never_sent_again(
        tmp_path, network, caplog):
    """Seule une nouvelle connexion rétablit la session ; le journal le dit."""
    job = _renewing(tmp_path, network, REFUSED_RENEWAL)
    with caplog.at_level(logging.INFO):
        assert _presented(_build(job)) is None
    assert credentials.store().get("refresh_token") is None
    assert job.get_config("refresh_token", "") == ""
    assert [line for line in caplog.messages if "refresh token erased" in line]
    assert _presented(_build(job)) is None
    assert len(network.requests("POST", TOKEN)) == 1


def _chat(job):
    """Le jeton que présente la requête de chat d'une action."""
    return _presented(_build(job))


def _models_refresh(job):
    MainJobShell(job).refresh_models()


def _enrollment(job):
    """La reprise d'un poste sans paire relais : elle l'enrôle."""
    MainJobShell(job).recover_llm_auth()


def _action_during_a_renewal(tmp_path, network, first, answer, **settings):
    """`first` renouvelle la session ; pendant que Keycloak prépare sa réponse,
    `answer`, l'utilisateur lance une autre action. Rend ce que rend `first`, puis
    le jeton que l'autre action présente. Keycloak refuse le jeton de renouvellement
    à son second usage."""
    held = threading.Event()
    job = _renewing(tmp_path, network, {**answer, "hold": held}, **settings)
    network.on("POST", TOKEN, **REFUSED_RENEWAL)
    network.on("POST", "/enroll", ENROLLED)
    given = {}
    threading.Thread(target=lambda: given.update(first=first(job)), daemon=True).start()
    deadline = time.monotonic() + 2
    while not network.requests("POST", TOKEN) and time.monotonic() < deadline:
        time.sleep(0.01)
    action = threading.Thread(target=lambda: given.update(
        action=_chat(make_job(config_dir=str(tmp_path)))), daemon=True)
    action.start()
    action.join(0.2)
    held.set()
    action.join(2)
    network.settle()
    return given["first"], given["action"]


@pytest.mark.parametrize("first, request_of_first, settings", [
    (_models_refresh, ("GET", "/models"), {}), (_enrollment, ("POST", "/enroll"), {"paired": False})],
    ids=["list-of-models", "enrollment"])
def test_an_action_during_a_background_renewal_waits_for_it_and_both_carry_the_new_token(
        tmp_path, network, first, request_of_first, settings):
    session = _session()
    _, presented = _action_during_a_renewal(tmp_path, network, first, {
        "body": {"access_token": session, "refresh_token": "renouvellement-2"}}, **settings)
    assert presented == "Bearer " + session
    assert [sent.header("Authorization") for sent in network.requests(*request_of_first)] == [
        "Bearer " + session]
    assert len(network.requests("POST", TOKEN)) == 1


def test_two_actions_share_one_renewal_and_both_carry_the_new_token(tmp_path, network):
    assert _action_during_a_renewal(tmp_path, network, _chat, RENEWED) == (
        "Bearer acces-2", "Bearer acces-2")
    assert len(network.requests("POST", TOKEN)) == 1


@pytest.mark.parametrize("answer", [
    REFUSED_RENEWAL, {"error": urllib.error.URLError("hors ligne")}],
    ids=["refused", "unreachable"])
def test_an_action_that_waited_for_a_failed_renewal_does_not_ask_another(
        tmp_path, network, answer):
    _, presented = _action_during_a_renewal(tmp_path, network, _models_refresh, answer)
    assert presented is None
    assert len(network.requests("POST", TOKEN)) == 1


def test_the_action_after_a_failed_renewal_asks_again(tmp_path, network):
    job = _renewing(tmp_path, network, {"error": urllib.error.URLError("hors ligne")})
    network.on("POST", TOKEN, **RENEWED)
    assert _presented(_build(job)) is None
    assert _presented(_build(job)) == "Bearer acces-2"


def test_a_failed_renewal_neither_asks_the_user_nor_opens_the_browser(tmp_path, network):
    """Sur un poste déjà enrôlé, la requête part sans session et sans rien afficher."""
    job = _renewing(tmp_path, network, REFUSED_RENEWAL, enrolled=True)
    # make_job rend le même objet pour tout createInstanceWithContext : la boîte à outils aussi.
    toolkit = job.ctx.getServiceManager.return_value.createInstanceWithContext.return_value
    with patch("webbrowser.open", return_value=True) as browser:
        assert _presented(_build(job)) is None
    assert browser.call_args_list == []
    assert toolkit.createMessageBox.call_args_list == []


def test_a_failed_renewal_is_tried_once_for_one_request(tmp_path, network):
    """Seule la requête de chat demande une session : la liste des modèles se
    demande à l'ouverture de la palette."""
    job = _renewing(tmp_path, network, REFUSED_RENEWAL)
    _build(job)
    network.settle()
    assert len(network.requests("POST", TOKEN)) == 1


def _llm(network, *statuses):
    """Les réponses successives de l'IA à la requête de chat : le flux pour 200."""
    for status in statuses:
        network.on("POST", "/chat/completions", STREAM if status == 200 else REFUSED,
                   status=status)


def test_a_refused_request_is_replayed_with_the_token_the_configuration_gives(
        tmp_path, network):
    network.on("GET", CONFIG, dm_response("v2"))
    _llm(network, 401, 200)
    job = _job(tmp_path)
    credentials.remember(credentials.DM_LLM_TOKEN, "jeton-refuse")
    step = _step(job)
    assert (step.error, step.text) == ("", "ok")
    assert _chats(network) == ["Bearer jeton-refuse", "Bearer jeton-du-dm"]
    assert [sent.url for sent in network.sent] == [
        CHAT, DM + CONFIG, CHAT]


def test_without_a_token_nor_a_valid_pair_the_workstation_enrolls_before_the_replay(
        tmp_path, network):
    for served in (_answer(), _answer(), dm_response("v2")):
        network.on("GET", CONFIG, served)
    network.on("POST", "/enroll", ENROLLED)
    _llm(network, 401, 200)
    job = _job(tmp_path, paired=False, access_token=_session())
    assert _step(job).text == "ok"
    assert [sent.url for sent in network.sent if sent.method == "POST"] == [
        CHAT, DM + "/enroll", CHAT]
    assert _chats(network)[-1] == "Bearer jeton-du-dm"


def test_a_request_refused_twice_ends_on_the_authentication_message(tmp_path, network):
    network.on("GET", CONFIG, dm_response("v2"))
    _llm(network, 401)
    job = _job(tmp_path)
    credentials.remember(credentials.DM_LLM_TOKEN, "jeton-refuse")
    step = _step(job)
    assert step.error == "http_401"
    assert orchestrator.error_message(step.error) == t("run.err_401")
    assert len(network.requests("POST", "/chat/completions")) == 2


def test_the_request_is_replayed_even_when_no_token_is_recovered(tmp_path, network):
    """Elle repart sans en-tête."""
    network.on("GET", CONFIG, status=503)
    _llm(network, 401, 200)
    assert _step(_job(tmp_path)).text == "ok"
    assert _chats(network) == [None, None]


@pytest.mark.usefixtures("developer_version")
def test_a_key_of_the_user_counts_as_a_recovered_token(tmp_path, network):
    """Même refusée par le service d'IA de l'utilisateur, que le Device Management ne
    remplace pas : le poste sans paire ne s'enrôle pas et la requête repart avec elle."""
    network.on("GET", CONFIG, _answer(llm_base_urls=""))
    _llm(network, 401)
    job = _job(tmp_path, paired=False, llm_base_urls=LLM, llm_api_tokens="cle-refusee",
               access_token=_session())
    assert _step(job).error == "http_401"
    assert _chats(network) == ["Bearer cle-refusee"] * 2
    assert network.requests("POST", "/enroll") == []


@pytest.mark.parametrize("unusable", [
    _answer(llmToken="", llm_api_tokens=""), _answer(llmToken="jeton-expire", llmTokenExpiresAt=1)],
    ids=["none", "expired"])
@pytest.mark.usefixtures("developer_version")
def test_a_key_of_the_user_is_no_recovered_token_for_the_service_of_the_device_management(
        tmp_path, network, unusable):
    """Son proxy refuse une requête partie sans jeton : le poste sans paire s'enrôle,
    puis la requête repart avec le jeton que le Device Management lui donne."""
    for served in (unusable, unusable, dm_response("v2")):
        network.on("GET", CONFIG, served)
    network.on("POST", "/enroll", ENROLLED)
    _llm(network, 401, 200)
    job = _job(tmp_path, paired=False, background_refresh=True,
               llm_api_tokens="cle-utilisateur", access_token=_session())
    MainJobShell(job).wait_for_config("run")
    assert _step(job).text == "ok"
    assert _chats(network) == [None, "Bearer jeton-du-dm"]


def test_a_refused_token_the_configuration_gives_again_counts_as_recovered(tmp_path, network):
    """Le poste sans paire ne s'enrôle pas et la requête repart avec le même jeton."""
    network.on("GET", CONFIG, _answer(llmToken="jeton-refuse"))
    _llm(network, 401)
    job = _job(tmp_path, paired=False, access_token=_session())
    credentials.remember(credentials.DM_LLM_TOKEN, "jeton-refuse")
    assert _step(job).error == "http_401"
    assert _chats(network) == ["Bearer jeton-refuse"] * 2
    assert network.requests("POST", "/enroll") == []


@pytest.mark.parametrize("later, same_instance, recovered", [
    (29, True, False), (31, True, True), (0, False, True)],
    ids=["same-instance-within-30-s", "same-instance-after-30-s", "other-instance"])
def test_a_refusal_is_recovered_at_most_once_in_thirty_seconds_per_instance(
        tmp_path, network, fast_clock, later, same_instance, recovered):
    """Pendant la pause, la requête refusée repart quand même, sans reprise."""
    network.on("GET", CONFIG, dm_response("v2"))
    _llm(network, 401, 200, 401, 200)
    job = _job(tmp_path)
    credentials.remember(credentials.DM_LLM_TOKEN, "jeton-refuse")
    _step(job)
    fast_clock.sleep(later)
    asked = len(network.requests("GET", CONFIG))
    assert _step(job if same_instance else make_job(config_dir=str(tmp_path))).text == "ok"
    assert (len(network.requests("GET", CONFIG)) > asked) is recovered


class _ShiftedClock:
    """Module `time` vu par la coquille, en avance de `ahead` secondes. Ses attentes
    restent réelles : le travail de fond attend vraiment la fin de la récupération
    de /config, au lieu de voir son échéance passer d'un coup."""

    def __init__(self):
        self.ahead = 0.0

    def time(self):
        return time.time() + self.ahead

    def __getattr__(self, name):
        return getattr(time, name)


def _notified(tmp_path, network, notice, **settings):
    """Un poste à la session ouverte et à la paire valide, dont la reprise reçoit une
    réponse /config portant `notice` sous `config`."""
    network.on("GET", CONFIG, _answer(**notice))
    network.on("POST", "/enroll", ENROLLED)
    job = _job(tmp_path, access_token=_session(), **settings)
    _warm(job)
    network.settle()
    return job


@pytest.mark.parametrize("notice", [{"_auth_notice": "relay-missing"}, {"llmToken": ""}],
                         ids=["notice", "empty-llmToken"])
def test_either_sign_of_a_missing_pair_enrolls_the_workstation_in_the_background(
        tmp_path, network, notice):
    """Même quand sa paire est encore valide."""
    _notified(tmp_path, network, notice)
    assert len(network.requests("POST", "/enroll")) == 1


def test_without_a_device_management_the_sign_of_a_missing_pair_is_ignored(tmp_path, network):
    _notified(tmp_path, network, {"_auth_notice": "relay-missing", "llmToken": ""},
              enabled=False)
    assert network.requests("POST", "/enroll") == []


@pytest.mark.parametrize("later, same_instance, enrollments", [
    (899, True, 1), (901, True, 2), (31, False, 2)],
    ids=["same-instance-within-15-min", "same-instance-after-15-min", "other-instance"])
def test_the_background_enrollment_waits_fifteen_minutes_per_instance(
        tmp_path, network, monkeypatch, later, same_instance, enrollments):
    clock = _ShiftedClock()
    monkeypatch.setattr(entrypoint, "time", clock)
    monkeypatch.setattr(local_config, "time", clock)
    job = _notified(tmp_path, network, {"_auth_notice": "relay-missing", "llmToken": ""})
    clock.ahead += later
    _warm(job if same_instance else make_job(config_dir=str(tmp_path)))
    network.settle()
    assert len(network.requests("POST", "/enroll")) == enrollments

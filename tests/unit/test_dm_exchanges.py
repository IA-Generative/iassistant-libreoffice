"""Échanges de la coquille avec le Device Management, tels qu'ils partent sur le
fil : récupération de la configuration, enrôlement du poste et compte rendu de
mise à jour, et acquittement des communications."""

import hashlib
import json
import logging
import os
import threading
import time
import urllib.error
import webbrowser

import pytest

from src.mirai import local_config
from src.mirai.core.shell_facade import MainJobShell
from src.mirai.shell import runtime as shell_runtime
from tests.stubs.dm_responses import dm_response
from tests.stubs.uno_stubs import make_job, make_jwt, read_user_config, seed_user_config

DM_A = "https://dm-a.example"
DM_B = "https://dm-b.example"
CONFIG = "/config/config.json"
PROXY = "http://proxy.example:3128"
EMAIL = "agent@ministere.example"
SIGNUP = "https://inscription.example/enroll"
PACKAGE = "/catalog/libreoffice/download/libreoffice-1.5.0.oxt"
STATUS = "/update/status"


def _job(tmp_path, bases=(DM_A,), lo_version="26.2.0", extension_version="",
         background_refresh=False, **settings):
    """Un poste rattaché aux Device Management `bases`, sans télémétrie."""
    seed_user_config(str(tmp_path), {"enabled": True, "bootstrap_urls": list(bases),
                                     "telemetryEnabled": False, **settings})
    return make_job(config_dir=str(tmp_path), lo_version=lo_version,
                    extension_version=extension_version, background_refresh=background_refresh)


def _recover(job):
    return MainJobShell(job).recover_llm_auth()


def _fetch(network, tmp_path, **options):
    """La requête /config d'une reprise, telle que le Device Management la reçoit."""
    network.on("GET", CONFIG, dm_response("v2"))
    _recover(_job(tmp_path, **options))
    [sent] = network.requests("GET", CONFIG)
    return sent


def test_the_configuration_is_asked_at_the_path_of_the_profile(tmp_path, network):
    network.on("GET", "?profile=int", dm_response("v2"))
    _recover(_job(tmp_path, config_path="/config/libreoffice/config.json?profile=int"))
    assert [sent.url for sent in network.sent] == [
        DM_A + "/config/libreoffice/config.json?profile=int"]


def test_the_request_names_the_extension_and_the_workstation(tmp_path, network):
    sent = _fetch(network, tmp_path, extension_version="1.4.0", plugin_uuid="poste-1")
    assert sent.header("Accept") == "application/json"
    assert sent.header("X-Plugin-Version") == "1.4.0"
    assert sent.header("X-Platform-Type") == "libreoffice"
    assert sent.header("X-Platform-Version") == "26.2.0"
    assert sent.header("X-Client-UUID") == "poste-1"
    assert sent.header("User-Agent") == "MIrAI-LibreOffice/1.4.0 LibreOffice/26.2.0"


def test_an_unknown_version_is_said_so(tmp_path, network):
    sent = _fetch(network, tmp_path, lo_version="")
    assert sent.header("X-Plugin-Version") == "unknown"
    assert sent.header("X-Platform-Version") is None
    assert sent.header("User-Agent") == "MIrAI-LibreOffice"


@pytest.mark.parametrize("configured, timeout", [
    (None, 4), (9, 9), (2.7, 2), ("abc", 4), (0, 4), (-3, 4)])
def test_the_configuration_waits_the_configured_time(tmp_path, network, configured, timeout):
    """Quatre secondes par défaut, et quand le réglage est illisible, nul ou négatif."""
    settings = {} if configured is None else {"config_fetch_timeout_seconds": configured}
    assert _fetch(network, tmp_path, **settings).timeout == timeout


def _pair(issuer="", **extra):
    """Une paire relais déjà reçue, émise par `issuer` (vide : émetteur inconnu)."""
    return {"relay_client_id": "client-1", "relay_client_key": "cle-1",
            "relay_dm_base": issuer, **extra}


def _presented_pair(sent):
    return sent.header("X-Relay-Client"), sent.header("X-Relay-Key")


@pytest.mark.parametrize("issuer, presented", [
    (DM_A, ("client-1", "cle-1")), (DM_B, (None, None)), ("", ("client-1", "cle-1"))])
def test_the_relay_pair_goes_only_to_the_device_management_that_issued_it(
        tmp_path, network, issuer, presented):
    """Une paire dont l'émetteur n'est pas connu vaut pour tout Device Management."""
    assert _presented_pair(_fetch(network, tmp_path, **_pair(issuer))) == presented


def test_an_expired_pair_is_still_presented(tmp_path, network):
    """Le Device Management reste seul juge de sa validité."""
    sent = _fetch(network, tmp_path, **_pair(DM_A, relay_key_expires_at=1))
    assert _presented_pair(sent) == ("client-1", "cle-1")


@pytest.mark.parametrize("minted, issuer", [(True, DM_A), (False, "")])
def test_the_device_management_that_mints_a_token_for_a_pair_becomes_its_issuer(
        tmp_path, network, minted, issuer):
    served = dm_response("v2")
    if not minted:
        del served["config"]["llmToken"]
    network.on("GET", CONFIG, served)
    job = _job(tmp_path, **_pair())
    _recover(job)
    assert job.get_config("relay_dm_base", "") == issuer


def _asked(network):
    """Les Device Management interrogés pour leur configuration, dans l'ordre."""
    return [sent.url.removesuffix(CONFIG) for sent in network.requests("GET", CONFIG)]


def _down_then_up(network):
    network.on("GET", DM_A + CONFIG, status=503)
    network.on("GET", DM_B + CONFIG, dm_response("v2"))


def test_a_second_device_management_that_mints_the_token_becomes_the_issuer(tmp_path, network):
    """Quand le premier ne répond pas, l'émetteur enregistré est celui qui a délivré le jeton."""
    _down_then_up(network)
    job = _job(tmp_path, bases=(DM_A, DM_B), **_pair())
    _recover(job)
    assert job.get_config("relay_dm_base", "") == DM_B


@pytest.mark.parametrize("enabled, routes", [
    (True, ["direct", "proxy", "direct", "proxy", "direct"]),
    (False, ["direct", "direct", "direct"])])
def test_the_extension_proxy_is_tried_after_the_direct_attempt_when_it_is_enabled(
        tmp_path, network, enabled, routes):
    _down_then_up(network)
    _recover(_job(tmp_path, bases=(DM_A, DM_B), proxy_enabled=enabled, proxy_url=PROXY))
    taken = ["proxy" if {"http": PROXY, "https": PROXY} in sent.proxies else "direct"
             for sent in network.requests("GET", CONFIG)]
    assert taken == routes
    assert _asked(network)[-1] == DM_B


def test_certificates_are_checked_or_not_for_each_device_management_asked(tmp_path, network):
    """Le Device Management du dernier échange ne décide pas pour les autres."""
    _down_then_up(network)
    _recover(_job(tmp_path, bases=(DM_A, DM_B), bootstrap_insecure_urls=[DM_A],
                  last_bootstrap_url=DM_B))
    checked = [(sent.url, sent.verifies_certificates) for sent in network.requests("GET", CONFIG)]
    assert checked == [(DM_A + CONFIG, False), (DM_A + CONFIG, False), (DM_B + CONFIG, True)]


def test_a_recovery_asking_several_device_managements_presents_the_pair_only_to_its_issuer(
        tmp_path, network):
    """Pendant une reprise qui interroge plusieurs Device Management, la paire ne part
    que vers celui qui l'a émise."""
    _down_then_up(network)
    _recover(_job(tmp_path, bases=(DM_A, DM_B), last_bootstrap_url=DM_B, **_pair(DM_B)))
    presented = [(sent.url, _presented_pair(sent)) for sent in network.requests("GET", CONFIG)]
    assert presented == [
        (DM_A + CONFIG, (None, None)), (DM_A + CONFIG, (None, None)),
        (DM_B + CONFIG, ("client-1", "cle-1"))]


@pytest.mark.parametrize("failure", [
    {"status": 401}, {"status": 403}, {"status": 404}, {"status": 500}, {"status": 503},
    {"error": urllib.error.URLError("hôte injoignable")},
    {"body": "pas du json"}, {"body": [1, 2]}],
    ids=["401", "403", "404", "500", "503", "network", "not-json", "not-an-object"])
def test_a_device_management_without_a_usable_answer_is_asked_twice_then_passed_over(
        tmp_path, network, failure):
    network.on("GET", DM_A + CONFIG, **failure)
    network.on("GET", DM_B + CONFIG, dm_response("v2"))
    assert _recover(_job(tmp_path, bases=(DM_A, DM_B))) is True
    assert _asked(network) == [DM_A, DM_A, DM_B]


def test_only_the_first_device_management_is_asked_a_second_time(tmp_path, network):
    third = "https://dm-c.example"
    network.on("GET", DM_A + CONFIG, status=503)
    network.on("GET", DM_B + CONFIG, status=503)
    network.on("GET", third + CONFIG, dm_response("v2"))
    _recover(_job(tmp_path, bases=(DM_A, DM_B, third)))
    assert _asked(network) == [DM_A, DM_A, DM_B, third]


def test_a_device_management_passed_over_is_asked_last_by_the_next_action(tmp_path, network):
    """Une base écartée reste dans la liste : quand tous les Device Management échouent,
    celle qu'on a laissée de côté est interrogée en dernier."""
    network.on("GET", DM_A + CONFIG, status=503)
    network.on("GET", DM_B + CONFIG, dm_response("v2"))
    network.on("GET", DM_B + CONFIG, status=503)
    _recover(_job(tmp_path, bases=(DM_A, DM_B)))
    before = len(network.requests("GET", CONFIG))
    _recover(make_job(config_dir=str(tmp_path)))
    assert _asked(network)[before:] == [DM_B, DM_B, DM_A]


def test_a_recovery_sends_nothing_while_a_fetch_is_in_flight(tmp_path, network, monkeypatch):
    monkeypatch.setattr(webbrowser, "open", lambda *_a, **_k: True)
    release = threading.Event()
    network.on("GET", CONFIG, dm_response("v2"), hold=release)
    job = _job(tmp_path, background_refresh=True)
    job.trigger("Documentation")
    deadline = time.monotonic() + 2
    while not network.requests("GET", CONFIG) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(network.requests("GET", CONFIG)) == 1, \
        "la récupération en arrière-plan n'est pas partie"
    recovered = _recover(job)
    release.set()
    network.settle()
    assert recovered is False
    assert len(network.requests("GET", CONFIG)) == 1


def test_the_device_management_that_answered_is_remembered(tmp_path, network):
    _down_then_up(network)
    _recover(_job(tmp_path, bases=(DM_A, DM_B)))
    assert read_user_config(str(tmp_path))["last_bootstrap_url"] == DM_B


@pytest.mark.parametrize("packaged, recorded", [
    ((DM_A,), [DM_A, "https://dm-c.example"]),
    ((DM_A, "http://dm-local.example"), [DM_A, "https://dm-c.example", "http://dm-d.example"])])
def test_the_bases_the_device_management_announces_are_recorded(
        tmp_path, network, packaged, recorded):
    """Une base en clair n'est gardée que si l'extension en embarque une."""
    served = dm_response("v2")
    served["config"]["bootstrapUrls"] = [DM_A, "https://dm-c.example/", "http://dm-d.example"]
    network.on("GET", CONFIG, served)
    _recover(_job(tmp_path, bases=packaged))
    assert read_user_config(str(tmp_path))["dm_bootstrap_urls"] == recorded


@pytest.mark.parametrize("shape, read", [
    ("v2", "chat"), ("settings_section", "chat"), ("flat", "défaut")])
def test_what_each_shape_of_answer_gives_to_a_read(tmp_path, network, shape, read):
    """Une réponse à plat, d'un ancien Device Management, ne donne aucun réglage :
    ni tout de suite, ni à l'action suivante."""
    network.on("GET", CONFIG, dm_response(shape))
    job = _job(tmp_path)
    _recover(job)
    assert job.get_config("api_type", "défaut") == read
    assert make_job(config_dir=str(tmp_path)).get_config("api_type", "défaut") == read


@pytest.mark.parametrize("section, recovered, token", [
    ("config", True, "jeton-du-dm"),
    ("settings", False, ""),
    ("parameters", False, ""),
    ("mirai", False, ""),
    ("mirai_config", False, ""),
    ("miraiConfig", False, "")])
def test_every_settings_section_gives_its_settings_and_only_config_its_token(
        tmp_path, network, section, recovered, token):
    """Une réponse peut ranger ses réglages sous six noms de section ; le jeton n'est
    gardé que sous `config`."""
    network.on("GET", CONFIG, {section: dm_response("settings_section")["settings"]})
    job = _job(tmp_path)
    assert _recover(job) is recovered
    assert job.get_config("api_type", "défaut") == "chat"
    assert make_job(config_dir=str(tmp_path)).get_config("api_type", "défaut") == "chat"
    assert job.get_config("llm_api_tokens", "") == token


def test_an_access_denied_answer_is_taken_as_a_configuration(tmp_path, network, fast_clock):
    """Le refus d'accès n'est pas lu : la réponse remplace la configuration
    précédente, et le jeton déjà reçu sert toujours."""
    network.on("GET", CONFIG, dm_response("v2"))
    network.on("GET", CONFIG, dm_response("access_denied"))
    job = _job(tmp_path)
    _recover(job)
    fast_clock.sleep(31)
    assert _recover(job) is True
    assert job.get_config("api_type", "défaut") == "défaut"
    assert make_job(config_dir=str(tmp_path)).get_config("api_type", "défaut") == "défaut"
    assert job.get_config("llm_api_tokens", "") == "jeton-du-dm"


def _session(expires_in=3600):
    """Le jeton d'accès d'une session ouverte, valable encore `expires_in` secondes."""
    return make_jwt({"email": EMAIL, "exp": int(time.time()) + expires_in})


def _untokened(**config):
    """Une réponse v2 qui ne porte aucun jeton pour l'IA : la reprise doit enrôler."""
    served = dm_response("v2")
    del served["config"]["llmToken"]
    served["config"].update(config)
    return served


def _enrolling(tmp_path, network, served=None, answer=None, after=None, **settings):
    """Un poste à la session ouverte et sans paire relais, dont la reprise s'enrôle ;
    `after` est la configuration servie une fois le poste enrôlé."""
    network.on("GET", CONFIG, served or _untokened())
    network.on("GET", CONFIG, after or dm_response("v2"))
    network.on("POST", "/enroll", answer or {
        "relayClientId": "client-2", "relayClientKey": "cle-2", "relayKeyExpiresAt": 4102444800})
    job = _job(tmp_path, **{"access_token": _session(), **settings})
    return job, _recover(job)


def _enrollment(network):
    [sent] = network.requests("POST", "/enroll")
    return sent


def test_a_workstation_without_a_pair_enrolls_then_asks_its_configuration_with_it(
        tmp_path, network):
    _, recovered = _enrolling(tmp_path, network)
    assert recovered is True
    assert [(sent.method, sent.url) for sent in network.sent] == [
        ("GET", DM_A + CONFIG), ("POST", DM_A + "/enroll"), ("GET", DM_A + CONFIG)]
    assert _presented_pair(network.sent[-1]) == ("client-2", "cle-2")


def test_the_enrollment_names_the_user_and_the_workstation(tmp_path, network):
    session = _session()
    _enrolling(tmp_path, network, served=_untokened(device_name="poste-du-dm"),
               access_token=session, extensionUUID="poste-e")
    sent = _enrollment(network)
    assert sent.header("Authorization") == "Bearer " + session
    assert sent.header("Content-Type") == "application/json"
    assert sent.header("User-Agent") == "MIrAI-LibreOffice LibreOffice/26.2.0"
    assert sent.json() == {"device_name": "poste-du-dm", "plugin_uuid": "poste-e", "email": EMAIL}


def _outside_the_section(**extra):
    served = _untokened()
    served.update(extra)
    return served


@pytest.mark.parametrize("served, url", [
    (_untokened(), DM_A + "/enroll"),
    (_untokened(endpoints={"enroll": "/v2/enroll"}), DM_A + "/v2/enroll"),
    (_untokened(endpoints={"enroll_endpoint": SIGNUP}), SIGNUP),
    (_untokened(endpoints={"enrollEndpoint": SIGNUP}), SIGNUP),
    (_untokened(enroll="/inscription/enroll"), DM_A + "/inscription/enroll"),
    (_untokened(enroll_endpoint=SIGNUP), SIGNUP),
    (_untokened(enrollEndpoint=SIGNUP), SIGNUP),
    (_outside_the_section(endpoints={"enroll": "/racine/enroll"}), DM_A + "/racine/enroll"),
], ids=["default", "endpoints.enroll", "endpoints.enroll_endpoint", "endpoints.enrollEndpoint",
        "enroll", "enroll_endpoint", "enrollEndpoint", "outside-the-section"])
def test_the_enrollment_goes_where_the_device_management_says(tmp_path, network, served, url):
    """Un chemin s'ajoute au Device Management qui a répondu ; une adresse complète
    est prise telle quelle."""
    _enrolling(tmp_path, network, served=served)
    assert _enrollment(network).url == url


@pytest.mark.parametrize("served, url", [
    (_untokened(), DM_B + "/enroll"),
    (_untokened(endpoints={"enroll": "/v2/enroll"}), DM_B + "/v2/enroll")],
    ids=["default", "endpoints.enroll"])
def test_the_enrollment_goes_to_the_device_management_that_answered_when_the_first_is_down(
        tmp_path, network, served, url):
    network.on("GET", DM_A + CONFIG, status=503)
    _enrolling(tmp_path, network, served=served, bases=(DM_A, DM_B))
    assert _enrollment(network).url == url


def test_an_enrollment_path_without_a_leading_slash_sends_nothing(tmp_path, network):
    _, recovered = _enrolling(tmp_path, network, served=_untokened(endpoints={"enroll": "enroll"}))
    assert recovered is False
    assert network.requests("POST", "/enroll") == []


@pytest.mark.parametrize("answer", [
    {"relayClientId": "client-2", "relayClientKey": "cle-2", "relayKeyExpiresAt": 4102444800},
    {"relay": {"client_id": "client-2", "client_key": "cle-2", "expires_at": 4102444800}}],
    ids=["flat", "under-relay"])
def test_the_pair_received_at_enrollment_is_kept(tmp_path, network, answer):
    """Avec le Device Management qui l'a émise, avant même qu'il délivre un jeton."""
    job, _ = _enrolling(tmp_path, network, answer=answer, after=_untokened())
    pair = [job.get_config(key, "") for key in (
        "relay_client_id", "relay_client_key", "relay_key_expires_at", "relay_dm_base")]
    assert pair == ["client-2", "cle-2", "4102444800", DM_A]
    assert read_user_config(str(tmp_path))["enrolled"] is True


def test_an_expired_session_is_renewed_before_the_enrollment(tmp_path, network):
    renewed = _session()
    network.on("POST", "https://sso.example/token", {"access_token": renewed})
    _enrolling(tmp_path, network, access_token=_session(expires_in=-60),
               refresh_token="jeton-de-renouvellement",
               keycloakTokenEndpoint="https://sso.example/token")
    assert [sent.url for sent in network.sent if sent.method == "POST"] == [
        "https://sso.example/token", DM_A + "/enroll"]
    assert _enrollment(network).header("Authorization") == "Bearer " + renewed


def test_a_workstation_with_a_valid_pair_does_not_enroll(tmp_path, network):
    _, recovered = _enrolling(tmp_path, network, **_pair(DM_A, relay_key_expires_at=4102444800))
    assert recovered is False
    assert network.requests("POST", "/enroll") == []


def test_the_configuration_and_the_enrollment_name_the_workstation_by_different_keys(
        tmp_path, network):
    """`X-Client-UUID` vient de `plugin_uuid`, le corps de l'enrôlement d'`extensionUUID`."""
    _enrolling(tmp_path, network, plugin_uuid="poste-p", extensionUUID="poste-e")
    assert network.requests("GET", CONFIG)[0].header("X-Client-UUID") == "poste-p"
    assert _enrollment(network).json()["plugin_uuid"] == "poste-e"


@pytest.mark.parametrize("insecure, checked", [
    ([DM_A], False), (["https://inscription.example"], True)])
def test_an_enrollment_address_on_another_host_is_checked_as_the_device_management_that_answered(
        tmp_path, network, insecure, checked):
    """Même quand l'adresse d'enrôlement désigne un autre hôte."""
    _enrolling(tmp_path, network, served=_untokened(endpoints={"enroll": SIGNUP}),
               bootstrap_insecure_urls=insecure)
    assert _enrollment(network).verifies_certificates is checked


@pytest.mark.parametrize("insecure, checked", [([DM_B], False), ([DM_A], True)])
def test_the_enrollment_checks_certificates_as_the_second_device_management_when_the_first_is_down(
        tmp_path, network, insecure, checked):
    """Le Device Management qui a répondu décide, quand le premier ne répond pas."""
    network.on("GET", DM_A + CONFIG, status=503)
    _enrolling(tmp_path, network, bases=(DM_A, DM_B), bootstrap_insecure_urls=insecure)
    assert _enrollment(network).verifies_certificates is checked


def test_a_new_pair_without_expiry_keeps_the_expiry_of_the_previous_one(tmp_path, network):
    job, _ = _enrolling(tmp_path, network,
                        answer={"relayClientId": "client-2", "relayClientKey": "cle-2"},
                        **_pair(DM_A, relay_key_expires_at=1000))
    assert job.get_config("relay_client_id", "") == "client-2"
    assert job.get_config("relay_key_expires_at", "") == "1000"


def _directed(action="update", **changes):
    """Une réponse v2 qui demande de passer à la version 1.5.0 du paquet."""
    served = dm_response("v2")
    served["update"] = {
        "action": action, "current_version": "1.4.0", "target_version": "1.5.0",
        "artifact_url": PACKAGE, "urgency": "normal", "campaign_id": 7,
        "checksum": "sha256:" + hashlib.sha256(b"paquet").hexdigest()}
    served.update(changes)
    return served


def _update(tmp_path, network, served, package=None, report=None, **settings):
    """La reprise d'un poste en 1.4.0, puis ce que le téléchargement lancé en
    arrière-plan a envoyé."""
    network.on("GET", CONFIG, served)
    network.on("GET", PACKAGE, **(package or {"status": 404}))
    network.on("POST", STATUS, **(report or {}))
    _recover(_job(tmp_path, extension_version="1.4.0", **settings))
    network.settle()


@pytest.mark.parametrize("action", ["update", "rollback"])
def test_a_directive_downloads_the_package_without_identifiers(
        tmp_path, network, fast_clock, action):
    """Deux passes, sans jeton ni paire relais."""
    _update(tmp_path, network, _directed(action), access_token=_session(), **_pair(DM_A))
    downloads = network.requests("GET", PACKAGE)
    assert [sent.url for sent in downloads] == [DM_A + PACKAGE] * 2
    assert [(sent.header("Authorization"), *_presented_pair(sent)) for sent in downloads] == [
        (None, None, None)] * 2


@pytest.mark.parametrize("served, installed", [
    (_directed(), "1.5.0"),
    (_directed(meta={"schema_version": 1}), "1.4.0"),
    (_directed(meta={}), "1.4.0")], ids=["target-installed", "schema-1", "no-schema"])
def test_no_download_starts_for_the_installed_version_or_another_schema(
        tmp_path, network, fast_clock, served, installed):
    network.on("GET", CONFIG, served)
    _recover(_job(tmp_path, extension_version=installed))
    network.settle()
    assert network.requests("GET", PACKAGE) == []


def _packaged(tmp_path, monkeypatch, **embedded):
    """L'OXT installé embarque la configuration `embedded`."""
    package = tmp_path / "oxt" / "config.default.json"
    package.parent.mkdir()
    package.write_text(json.dumps({"enabled": True, "bootstrap_urls": [DM_A], **embedded}),
                       encoding="utf-8")
    monkeypatch.setattr(
        local_config, "package_config_candidates", lambda module_dir: [str(package)])


@pytest.mark.parametrize("action", ["update", "rollback"])
@pytest.mark.parametrize("urgency", ["normal", "deferred", "critical"])
def test_a_developer_version_leaves_every_directive_aside(
        tmp_path, network, monkeypatch, caplog, action, urgency):
    """Ni téléchargement ni compte rendu ; le journal le dit, et le reste de la
    réponse s'applique."""
    _packaged(tmp_path, monkeypatch, developer=True)
    served = _directed(action)
    served["update"]["urgency"] = urgency
    network.on("GET", CONFIG, served)
    job = _job(tmp_path, extension_version="1.4.0")
    with caplog.at_level(logging.INFO):
        _recover(job)
    network.settle()
    assert [sent.url for sent in network.sent] == [DM_A + CONFIG]
    assert len([line for line in caplog.messages if "1.5.0" in line]) == 1
    assert job.get_config("llm_default_models", "") == "modele-du-dm"


def test_only_the_package_makes_a_developer_version(
        tmp_path, network, fast_clock, monkeypatch):
    """La marque posée dans les réglages ou servie par le Device Management est ignorée."""
    _packaged(tmp_path, monkeypatch)
    served = _directed(developer=True)
    served["config"]["developer"] = True
    _update(tmp_path, network, served, developer=True)
    assert network.requests("GET", PACKAGE)


def test_nothing_but_the_package_ends_a_developer_version(tmp_path, network, monkeypatch):
    _packaged(tmp_path, monkeypatch, developer=True)
    served = _directed(developer=False)
    served["config"]["developer"] = False
    network.on("GET", CONFIG, served)
    _recover(_job(tmp_path, extension_version="1.4.0", developer=False))
    network.settle()
    assert [sent.url for sent in network.sent] == [DM_A + CONFIG]


@pytest.mark.parametrize("packaged, marked, downloads", [
    ({}, True, [DM_A + PACKAGE] * 2),
    ({"developer": True}, False, [])], ids=["normal", "developer"])
def test_a_stored_answer_does_not_change_the_kind_of_version(
        tmp_path, network, fast_clock, monkeypatch, packaged, marked, downloads):
    """La réponse du Device Management relue au démarrage suivant ne fait pas une
    version développeur, et n'y met pas fin."""
    _packaged(tmp_path, monkeypatch, **packaged)
    first = dm_response("v2")
    first["config"].update({"developer": marked, "llm_default_models": "modele-premiere"})
    network.on("GET", CONFIG, first)
    network.on("GET", CONFIG, _directed())
    network.on("GET", PACKAGE, status=404)
    network.on("POST", STATUS)
    _recover(_job(tmp_path, extension_version="1.4.0"))

    shell_runtime.reset_for_tests()
    restarted = make_job(config_dir=str(tmp_path), extension_version="1.4.0")
    assert restarted.get_config("llm_default_models", "") == "modele-premiere"
    assert _recover(restarted) is True
    network.settle()

    assert _asked(network) == [DM_A, DM_A]
    assert [sent.url for sent in network.requests("GET", PACKAGE)] == downloads


@pytest.mark.parametrize("package, status", [
    ({"status": 404}, "download_error"), ({"body": b"autre paquet"}, "checksum_error")])
def test_a_failed_update_is_reported_to_the_device_management_that_answered(
        tmp_path, network, fast_clock, package, status):
    _update(tmp_path, network, _directed(), package=package, plugin_uuid="poste-1")
    [report] = network.requests("POST", STATUS)
    assert report.url == DM_A + STATUS
    sent = report.json()
    assert sent.pop("error_detail")
    assert sent == {"campaign_id": 7, "client_uuid": "poste-1", "status": status,
                    "version_before": "1.4.0", "version_after": ""}


def test_the_report_goes_to_the_second_device_management_when_the_first_is_down(
        tmp_path, network, fast_clock):
    network.on("GET", DM_A + CONFIG, status=503)
    _update(tmp_path, network, _directed(), bases=(DM_A, DM_B))
    assert [report.url for report in network.requests("POST", STATUS)] == [DM_B + STATUS]


def test_a_report_carries_the_session_and_the_pair_even_when_the_session_has_expired(
        tmp_path, network, fast_clock):
    expired = _session(expires_in=-60)
    _update(tmp_path, network, _directed(), access_token=expired, **_pair(DM_A))
    [report] = network.requests("POST", STATUS)
    assert report.header("Authorization") == "Bearer " + expired
    assert _presented_pair(report) == ("client-1", "cle-1")
    assert report.header("Content-Type") == "application/json"


def test_a_report_is_tried_three_times_then_given_up(tmp_path, network, fast_clock, monkeypatch):
    """Deux secondes après le premier essai, quatre après le deuxième."""
    waits = []
    sleep = fast_clock.sleep

    def waiting(seconds):
        waits.append(seconds)
        sleep(seconds)

    monkeypatch.setattr(fast_clock, "sleep", waiting)
    _update(tmp_path, network, _directed(), package={"body": b"autre paquet"},
            report={"status": 503})
    assert len(network.requests("POST", STATUS)) == 3
    assert waits == [2, 4]


def test_a_recovery_asks_the_configuration_even_when_the_device_management_is_off(
        tmp_path, network):
    network.on("GET", CONFIG, dm_response("v2"))
    assert _recover(_job(tmp_path, enabled=False)) is True
    assert _asked(network) == [DM_A]


@pytest.mark.parametrize("shape, section, enrollments", [
    ("v2", "config", 1), ("settings_section", "settings", 0)])
def test_a_missing_relay_notice_is_read_only_under_the_config_section(
        tmp_path, network, shape, section, enrollments):
    """Sous `config`, l'avis fait ré-enrôler le poste en arrière-plan, même quand sa
    paire est encore valide."""
    served = dm_response(shape)
    served[section].update({"_auth_notice": "relay-missing", "llmToken": ""})
    _enrolling(tmp_path, network, served=served, **_pair(DM_A, relay_key_expires_at=4102444800))
    network.settle()
    assert len(network.requests("POST", "/enroll")) == enrollments


def _telling(*identifiers):
    """Réponse /config qui porte une annonce par identifiant."""
    served = dm_response("v2")
    served["communications"] = [
        {"id": identifier, "type": "announcement", "title": f"Annonce {identifier}",
         "body": "Maintenance **samedi**.", "priority": "normal"}
        for identifier in identifiers]
    return served


def _waiting(job):
    """Identifiants des communications que le poste a encore à montrer."""
    return [item["id"] for item in MainJobShell(job).communications()]


def _read(job, network, *identifiers):
    """Le dialogue s'est ouvert, l'utilisateur a lu ces communications et l'a fermé."""
    shell = MainJobShell(job)
    shell.communications()
    shell.acknowledge_communications(list(identifiers))
    network.settle()


def _next_configuration(tmp_path, network):
    """Une action ultérieure reçoit /config : LibreOffice lui donne un job neuf."""
    job = make_job(config_dir=str(tmp_path))
    _recover(job)
    network.settle()
    return job


def test_a_read_communication_is_acknowledged_with_the_pair_and_the_workstation(
        tmp_path, network):
    network.on("GET", CONFIG, _telling(7))
    network.on("POST", "/ack", {"ok": True})
    job = _job(tmp_path, extension_version="1.4.0", plugin_uuid="poste-1", **_pair(DM_A))
    _recover(job)

    _read(job, network, 7)

    [ack] = network.requests("POST", "/ack")
    assert ack.url == DM_A + "/communications/7/ack"
    assert ack.json() == {"client_uuid": "poste-1"}
    assert ack.header("X-Client-UUID") == "poste-1"
    assert _presented_pair(ack) == ("client-1", "cle-1")
    assert ack.header("Authorization") is None
    assert ack.header("Content-Type") == "application/json"
    assert ack.header("User-Agent") == "MIrAI-LibreOffice/1.4.0 LibreOffice/26.2.0"
    assert ack.timeout == 10
    assert not ack.on_main_thread


def test_an_identifier_with_reserved_characters_is_one_segment_of_the_acknowledgement_path(
        tmp_path, network):
    network.on("GET", CONFIG, _telling("note/7 bis"))
    network.on("POST", "/ack", {"ok": True})
    job = _job(tmp_path, **_pair(DM_A))
    _recover(job)

    _read(job, network, "note/7 bis")

    [ack] = network.requests("POST", "/ack")
    assert ack.url == DM_A + "/communications/note%2F7%20bis/ack"


def test_the_acknowledgement_goes_to_the_device_management_that_answered(tmp_path, network):
    _down_then_up(network)
    network.on("POST", "/ack", {"ok": True})
    job = _job(tmp_path, bases=(DM_A, DM_B), **_pair())
    _recover(job)

    _read(job, network, 7)

    assert [ack.url for ack in network.requests("POST", "/ack")] == [
        DM_B + "/communications/7/ack"]


def test_an_acknowledgement_the_device_management_did_not_take_leaves_after_the_next_configuration(
        tmp_path, network):
    network.on("GET", CONFIG, _telling(7))
    network.on("POST", "/ack", status=503)
    network.on("POST", "/ack", {"ok": True})
    job = _job(tmp_path, **_pair(DM_A))
    _recover(job)
    _read(job, network, 7)

    for _ in range(2):
        _next_configuration(tmp_path, network)

    assert len(network.requests("POST", "/ack")) == 2


def test_an_acknowledgement_without_any_answer_is_sent_again_after_the_next_configuration(
        tmp_path, network):
    """Une panne réseau laisse l'acquittement dans la boîte d'envoi : il repart après le
    /config suivant."""
    network.on("GET", CONFIG, _telling(7))
    network.on("POST", "/ack", error=urllib.error.URLError("hôte injoignable"))
    network.on("POST", "/ack", {"ok": True})
    job = _job(tmp_path, **_pair(DM_A))
    _recover(job)
    _read(job, network, 7)

    _next_configuration(tmp_path, network)

    assert [ack.url for ack in network.requests("POST", "/ack")] == [
        DM_A + "/communications/7/ack"] * 2


@pytest.mark.parametrize("status", [400, 403, 404])
def test_an_acknowledgement_refused_with_a_client_error_is_not_sent_again(
        tmp_path, network, status):
    network.on("GET", CONFIG, _telling(7))
    network.on("POST", "/ack", status=status)
    job = _job(tmp_path, **_pair(DM_A))
    _recover(job)
    _read(job, network, 7)

    for _ in range(2):
        _next_configuration(tmp_path, network)

    assert len(network.requests("POST", "/ack")) == 1


def test_an_acknowledgement_waits_for_the_relay_pair(tmp_path, network):
    """Sans paire, le Device Management le refuserait : il part après le
    /config qui suit l'enrôlement."""
    network.on("GET", CONFIG, _telling(7))
    network.on("POST", "/ack", {"ok": True})
    job = _job(tmp_path)
    _recover(job)
    _read(job, network, 7)
    assert network.requests("POST", "/ack") == []

    for key, value in _pair(DM_A).items():
        job.set_config(key, value)
    _next_configuration(tmp_path, network)

    assert [ack.url for ack in network.requests("POST", "/ack")] == [
        DM_A + "/communications/7/ack"]


def test_a_read_communication_is_not_offered_again_after_a_restart(tmp_path, network):
    """Le Device Management la liste encore, son acquittement n'est pas arrivé."""
    network.on("GET", CONFIG, _telling(7, 8))
    network.on("POST", "/ack", status=500)
    job = _job(tmp_path, **_pair(DM_A))
    _recover(job)
    assert _waiting(job) == [7, 8]
    _read(job, network, 7)

    shell_runtime.reset_for_tests()

    assert _waiting(_job(tmp_path)) == [8]


def test_another_device_management_receives_no_acknowledgement_owed_to_the_previous_one(
        tmp_path, network):
    """Après la bascule, la communication de même numéro du nouveau Device
    Management reste à montrer."""
    network.on("GET", DM_A + CONFIG, _telling(7))
    network.on("GET", DM_A + CONFIG, status=503)
    network.on("GET", DM_B + CONFIG, _telling(7))
    network.on("POST", "/ack", status=500)
    network.on("POST", "/enroll", status=503)
    job = _job(tmp_path, bases=(DM_A, DM_B), **_pair())
    _recover(job)
    _read(job, network, 7)

    job = _next_configuration(tmp_path, network)

    assert [ack.url for ack in network.requests("POST", "/ack")] == [
        DM_A + "/communications/7/ack"]
    assert _waiting(job) == [7]


def test_a_switch_while_the_dialog_is_open_sends_the_new_device_management_nothing(
        tmp_path, network):
    """L'acquittement est dû au Device Management dont les communications ont
    été lues ; celle de même numéro du nouveau reste à montrer."""
    network.on("GET", DM_A + CONFIG, _telling(7))
    network.on("GET", DM_A + CONFIG, status=503)
    network.on("GET", DM_B + CONFIG, _telling(7))
    network.on("POST", "/ack", {"ok": True})
    network.on("POST", "/enroll", status=503)
    job = _job(tmp_path, bases=(DM_A, DM_B), **_pair())
    _recover(job)
    assert _waiting(job) == [7]

    job = _next_configuration(tmp_path, network)
    MainJobShell(job).acknowledge_communications([7])
    network.settle()

    assert network.requests("POST", "/ack") == []
    assert _waiting(job) == [7]


def test_a_configuration_is_applied_when_the_acknowledgements_cannot_be_kept(tmp_path, network):
    """Le fichier des acquittements ne s'écrit pas (un dossier a pris sa
    place) : le poste reçoit quand même ses réglages, son jeton et ce que le
    Device Management a à dire."""
    network.on("GET", CONFIG, _telling(7))
    job = _job(tmp_path)
    os.mkdir(os.path.join(str(tmp_path), "mirai", "dm_acks_pending.json"))

    assert _recover(job) is True

    assert job.get_config("llm_api_tokens", "") == "jeton-du-dm"
    assert _waiting(job) == [7]


@pytest.mark.parametrize("served", [
    {**_telling(7), "meta": {"schema_version": 3}},
    {key: value for key, value in _telling(7).items() if key != "meta"}],
    ids=["autre-schema", "sans-schema"])
def test_communications_are_read_only_from_the_schema_that_defines_them(
        tmp_path, network, served):
    network.on("GET", CONFIG, served)
    job = _job(tmp_path)
    _recover(job)

    assert _waiting(job) == []
    shell_runtime.reset_for_tests()
    assert _waiting(_job(tmp_path)) == []

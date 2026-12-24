"""Réglages Keycloak que l'extension accepte, et adresses de connexion qu'elle
en tire : page d'autorisation ouverte dans le navigateur, adresse de retour du
navigateur, point de jeton qui renouvelle la session, point userinfo qui en
donne l'adresse électronique."""

import base64
import json
import logging
import os
import socket
import time
import urllib.parse
from unittest.mock import patch

import pytest

from src.mirai.core.shell_facade import MainJobShell
from src.mirai.i18n import t
from tests.stubs.dm_responses import dm_response
from tests.stubs.uno_stubs import make_job, make_jwt, seed_user_config

DM = "https://dm.example"
CONFIG = "/config/config.json"
SSO = "https://sso.example"
AUTHORIZATION = SSO + "/realms/mirai/protocol/openid-connect/auth"
REALM_TOKEN = SSO + "/realms/mirai/protocol/openid-connect/token"
EMAIL = "agent@ministere.example"
CHOSEN = "https://choisi.example"


def _job(tmp_path, **settings):
    """Un poste rattaché au Device Management, sans télémétrie."""
    seed_user_config(str(tmp_path), {"enabled": True, "bootstrap_urls": [DM],
                                     "telemetryEnabled": False, **settings})
    return make_job(config_dir=str(tmp_path))


def _recover(tmp_path, network, served, **settings):
    """La reprise d'un poste qui reçoit `served` du Device Management."""
    network.on("GET", CONFIG, served)
    job = _job(tmp_path, **settings)
    MainJobShell(job).recover_llm_auth()
    return job


def _read(tmp_path, key):
    """Le réglage tel que le lit l'action suivante : une instance neuve, rien en
    mémoire, l'instantané du Device Management sur disque."""
    return make_job(config_dir=str(tmp_path)).get_config(key, None)


def _free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _callback():
    return f"http://localhost:{_free_port()}/callback"


def _keycloak(**changes):
    """La réponse du Device Management, avec une adresse de retour libre sur ce
    poste ; une valeur None retire la clé."""
    served = dm_response("keycloak")
    callback = _callback()
    section = {**served["config"], "keycloak_redirect_uri": callback,
               "keycloak_allowed_redirect_uri": callback, **changes}
    served["config"] = {key: value for key, value in section.items() if value is not None}
    return served


def _ranked(names):
    """Chaque nom de `names` avec ceux qui le suivent : le premier présent l'emporte."""
    return [(names[index], names[index + 1:]) for index in range(len(names))]


def _named(chosen, after):
    """Le nom retenu porte CHOSEN, chacun des noms suivants une autre valeur."""
    return {chosen: CHOSEN, **{name: f"https://ecarte-{rank}.example"
                               for rank, name in enumerate(after)}}


class _Login:
    """Ce que voit l'utilisateur d'un poste sans paire relais qui lance une action,
    enrôlé et sans session sauf si `settings` dit autre chose : la page ouverte dans
    le navigateur et les boîtes affichées. Il accepte la connexion ; le navigateur
    ne revient jamais."""

    def __init__(self, tmp_path, network, served, settings):
        network.on("GET", CONFIG, served)
        job = _job(tmp_path, **{"enrolled": True, **settings})
        toolkit = job.ctx.getServiceManager.return_value.createInstanceWithContext.return_value
        toolkit.createMessageBox.return_value.execute.return_value = 1
        with patch("webbrowser.open", return_value=True) as browser:
            job.trigger("OpenAssistant")
        self.opened = [call.args[0] for call in browser.call_args_list]
        self.boxes = [(call.args[4], call.args[5])
                      for call in toolkit.createMessageBox.call_args_list]

    @property
    def page(self):
        [url] = self.opened
        return url.split("?")[0]

    @property
    def query(self):
        [url] = self.opened
        return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))


@pytest.fixture
def login(tmp_path, network, fast_clock):
    """Lance la connexion d'un poste qui reçoit `served` du Device Management."""
    return lambda served, **settings: _Login(tmp_path, network, served, settings)


def _consent():
    return t("msg.connection_required_title"), t("msg.connection_required_body")


def _incomplete(message):
    return t("msg.kc_incomplete_title"), t(message)


def _refused():
    """Le refus d'une adresse de retour, suivi du message d'une adresse manquante."""
    return [(t("msg.kc_invalid_title"), t("msg.kc_invalid_body")),
            _incomplete("msg.kc_redirect_missing")]


def test_the_login_opens_the_authorization_page_of_the_realm(login):
    served = _keycloak()
    callback = served["config"]["keycloak_redirect_uri"]
    opened = login(served)
    assert opened.page == AUTHORIZATION
    query = opened.query
    assert query.pop("code_challenge")
    assert query.pop("state")
    assert query == {"response_type": "code", "client_id": "bureautique",
                     "redirect_uri": callback, "code_challenge_method": "S256",
                     "scope": "openid profile email offline_access"}
    assert opened.boxes == [_consent(), (t("msg.kc_expired_title"),
                                      t("msg.kc_expired_body", redirect_uri=callback))]


@pytest.mark.parametrize("issuer, realm, page", [
    (SSO + "/", "mirai", SSO + "/realms/mirai"),
    (SSO, "/mirai/", SSO + "/realms/mirai"),
    (SSO + "/realms/autre", "mirai", SSO + "/realms/autre"),
    (SSO, None, SSO),
], ids=["issuer-with-a-slash", "realm-with-slashes", "issuer-naming-a-realm", "no-realm"])
def test_the_realm_completes_the_issuer_unless_the_issuer_names_one(login, issuer, realm, page):
    opened = login(_keycloak(keycloakIssuerUrl=issuer, keycloakRealm=realm))
    assert opened.page == page + "/protocol/openid-connect/auth"


def test_the_authorization_page_announced_by_the_device_management_is_not_opened(login):
    """La page d'autorisation est toujours celle du serveur Keycloak, jamais un relais."""
    opened = login(_keycloak(keycloakAuthorizationEndpoint="https://relais.example/auth"))
    assert opened.page == AUTHORIZATION


def test_the_login_settings_of_the_device_management_beat_those_of_the_workstation(login):
    served = _keycloak(keycloak_allowed_redirect_uri=None)
    opened = login(served, keycloakIssuerUrl="https://sso-local.example", keycloakRealm="local",
                   keycloakClientId="poste", keycloak_redirect_uri=_callback())
    assert opened.page == AUTHORIZATION
    assert (opened.query["client_id"], opened.query["redirect_uri"]) == (
        "bureautique", served["config"]["keycloak_redirect_uri"])


def test_the_issuer_and_realm_of_the_workstation_may_use_their_snake_case_names(login):
    opened = login(_keycloak(keycloakIssuerUrl=None, keycloakRealm=None),
                   keycloak_base_url="https://sso-local.example", keycloak_realm="local")
    assert opened.page == "https://sso-local.example/realms/local/protocol/openid-connect/auth"


@pytest.mark.parametrize("missing, message", [
    ("keycloakIssuerUrl", "msg.kc_endpoints_missing"),
    ("keycloakClientId", "msg.kc_client_id_missing"),
    ("keycloak_redirect_uri", "msg.kc_redirect_missing"),
])
def test_without_a_login_setting_no_page_opens_and_the_user_is_told_which(
        login, missing, message):
    opened = login(_keycloak(**{missing: None}))
    assert opened.opened == []
    assert opened.boxes == [_incomplete(message)]


@pytest.mark.parametrize("from_dm, from_workstation", [
    ("http://localhost:1/autre , {callback}", None),
    (None, ["http://localhost:1/autre", "{callback}"]),
    (None, None),
], ids=["comma-separated", "list-of-the-workstation", "no-list"])
def test_a_return_address_named_by_the_allowed_list_or_without_a_list_is_sent(
        login, from_dm, from_workstation):
    callback = _callback()

    def _fill(allowed):
        if isinstance(allowed, list):
            return [_fill(address) for address in allowed]
        return allowed and allowed.format(callback=callback)

    settings = {} if from_workstation is None else {
        "keycloak_allowed_redirect_uri": _fill(from_workstation)}
    opened = login(_keycloak(keycloak_redirect_uri=callback,
                             keycloak_allowed_redirect_uri=_fill(from_dm)), **settings)
    assert opened.query["redirect_uri"] == callback


def test_a_return_address_outside_the_allowed_list_opens_no_page(login):
    """Le refus s'affiche, suivi du message d'une adresse de retour manquante."""
    opened = login(_keycloak(keycloak_allowed_redirect_uri="http://localhost:1/autre"))
    assert opened.opened == []
    assert opened.boxes == _refused()


@pytest.mark.parametrize("name", [
    "keycloak_allowed_redirect_uri", "allowed_redirect_uri", "allowedRedirectUri"])
def test_an_emptied_allowed_list_of_the_workstation_falls_back_to_the_config_section(login, name):
    """Liste vide sur le poste : la liste de la section `config` s'applique, sous chacun
    de ses noms, et l'adresse qu'elle ne nomme pas est refusée."""
    changes = {"keycloak_allowed_redirect_uri": None, name: "http://localhost:1/autre"}
    opened = login(_keycloak(**changes), keycloak_allowed_redirect_uri="")
    assert opened.opened == []
    assert opened.boxes == _refused()


@pytest.mark.parametrize("given, sent", [
    ("http://localhost:{port}", "http://localhost:{port}/"),
    ("http://127.0.0.1:{port}/callback?source=dm", "http://127.0.0.1:{port}/callback"),
], ids=["no-path", "query"])
def test_a_return_address_on_the_workstation_is_sent_in_its_full_form(login, given, sent):
    port = _free_port()
    opened = login(_keycloak(keycloak_redirect_uri=given.format(port=port),
                             keycloak_allowed_redirect_uri=None))
    assert opened.query["redirect_uri"] == sent.format(port=port)


@pytest.mark.parametrize("address", [
    "https://sso.example/callback", "https://localhost:{port}/callback",
    "http://poste.example:{port}/callback"], ids=["remote", "https", "other-host"])
def test_a_return_address_off_the_workstation_is_refused_once_the_user_has_agreed(
        login, address):
    """Le navigateur ne peut revenir que sur ce poste, en http : l'adresse n'est
    écartée qu'après le consentement, par un message d'erreur de configuration."""
    opened = login(_keycloak(keycloak_redirect_uri=address.format(port=_free_port()),
                             keycloak_allowed_redirect_uri=None))
    assert opened.opened == []
    assert opened.boxes == [_consent(), (t("enroll.failed_conn_title"), t(
        "enroll.error_config_text", error="redirect_uri_invalid"))]


_SNAPSHOT_FLAT = {
    "keycloakIssuerUrl": ("keycloakIssuerUrl", "issuerUrl", "issuerURL", "issuer_url",
                          "keycloak_base_url", "issuer"),
    "keycloakRealm": ("keycloakRealm", "keycloak_realm", "realm"),
    "keycloakClientId": ("keycloakClientId", "keycloak_client_id", "clientId", "client_id"),
    "keycloakAuthorizationEndpoint": (
        "keycloakAuthorizationEndpoint", "keycloak_authorization_endpoint",
        "authorization_endpoint", "authorizationEndpoint", "auth_endpoint", "authEndpoint",
        "auth_url", "authUrl", "auth"),
    "keycloakTokenEndpoint": ("keycloakTokenEndpoint", "keycloak_token_endpoint", "token_endpoint",
                              "tokenEndpoint", "token_url", "tokenUrl", "token"),
    "keycloakUserinfoEndpoint": (
        "keycloakUserinfoEndpoint", "keycloak_userinfo_endpoint", "userinfo_endpoint",
        "userinfoEndpoint", "user_info_endpoint", "userInfoEndpoint", "userinfo"),
    "keycloak_redirect_uri": ("keycloak_redirect_uri", "redirect_uri", "redirectUri"),
    "keycloak_allowed_redirect_uri": ("keycloak_allowed_redirect_uri", "allowed_redirect_uri",
                                      "allowedRedirectUri"),
}

_SNAPSHOT_NESTED = {
    "keycloakIssuerUrl": ("issuerUrl", "issuerURL", "keycloakIssuerUrl", "issuer_url",
                          "issuerUri", "issuerURI", "issuer", "baseUrl", "base_url", "url"),
    "keycloakRealm": ("realm", "keycloakRealm", "keycloak_realm"),
    "keycloakClientId": ("client_id", "clientId", "clientID", "keycloakClientId"),
    "keycloakAuthorizationEndpoint": (
        "authorization_endpoint", "authorizationEndpoint", "keycloakAuthorizationEndpoint",
        "auth_endpoint", "authEndpoint", "auth_url", "authUrl", "auth"),
    "keycloakTokenEndpoint": ("token_endpoint", "tokenEndpoint", "keycloakTokenEndpoint",
                              "token_url", "tokenUrl", "token"),
    "keycloakUserinfoEndpoint": ("userinfo_endpoint", "userinfoEndpoint",
                                 "keycloakUserinfoEndpoint", "user_info_endpoint",
                                 "userInfoEndpoint", "userinfo"),
    "keycloak_redirect_uri": ("redirect_uri", "redirectUri", "keycloak_redirect_uri"),
    "keycloak_allowed_redirect_uri": ("allowed_redirect_uri", "allowedRedirectUri",
                                      "keycloak_allowed_redirect_uri"),
}


def _name_cases(shape, table):
    return [pytest.param(shape, key, chosen, after, id=f"{shape}-{key}-{chosen}")
            for key, names in table.items() for chosen, after in _ranked(names)]


@pytest.mark.parametrize("shape, key, chosen, after",
                         _name_cases("flat", _SNAPSHOT_FLAT)
                         + _name_cases("nested", _SNAPSHOT_NESTED))
def test_each_accepted_name_of_a_setting_is_read_before_the_names_after_it(
        tmp_path, network, shape, key, chosen, after):
    """Une réponse peut nommer un réglage Keycloak de plusieurs façons, à plat dans
    sa section ou dans un dictionnaire `keycloak` ; l'action suivante le lit sous
    son nom à lui."""
    names = _named(chosen, after)
    _recover(tmp_path, network, {"config": names if shape == "flat" else {"keycloak": names}})
    assert _read(tmp_path, key) == CHOSEN


_POSITIONS = ("section-keycloak", "section-endpoints-keycloak", "section",
              "root-keycloak", "root-endpoints-keycloak", "root")


def _placed(first, key):
    """Une réponse où `key` porte CHOSEN à la position `first` et une autre valeur à
    chacune des positions suivantes."""
    served = {"config": {"api_type": "chat"}}
    for rank, position in enumerate(_POSITIONS[_POSITIONS.index(first):]):
        value = CHOSEN if rank == 0 else f"https://ecarte-{rank}.example"
        where = served["config"] if position.startswith("section") else served
        if position.endswith("endpoints-keycloak"):
            where["endpoints"] = {"keycloak": {key: value}}
        elif position.endswith("keycloak"):
            where["keycloak"] = {key: value}
        else:
            where[key] = value
    return served


@pytest.mark.parametrize("first", _POSITIONS)
def test_the_settings_are_looked_for_in_the_section_then_at_the_root(tmp_path, network, first):
    """Dans la section : le dictionnaire `keycloak`, puis `endpoints.keycloak`, puis
    les clés à plat ; puis les mêmes à la racine. La première position trouvée
    l'emporte sur les suivantes."""
    _recover(tmp_path, network, _placed(first, "keycloakIssuerUrl"))
    assert _read(tmp_path, "keycloakIssuerUrl") == CHOSEN


@pytest.mark.parametrize("section", [
    "config", "settings", "parameters", "mirai", "mirai_config", "miraiConfig"])
def test_the_settings_are_read_under_each_section_name(tmp_path, network, section):
    _recover(tmp_path, network, {section: {"issuer": SSO}})
    assert _read(tmp_path, "keycloakIssuerUrl") == SSO


@pytest.mark.parametrize("served", [
    {"config": {"api_type": "chat"}, "settings": {"issuer": SSO}},
    {"settings": {"issuer": SSO}, "config": {"api_type": "chat"}},
], ids=["config-first", "settings-first"])
def test_a_config_section_hides_the_other_sections_wherever_it_stands(tmp_path, network, served):
    """Les noms de section se lisent dans un ordre fixe, `config` d'abord, quel que
    soit leur ordre dans la réponse."""
    _recover(tmp_path, network, served)
    assert _read(tmp_path, "keycloakIssuerUrl") is None


def test_an_empty_keycloak_dictionary_hides_the_other_names_beside_it(tmp_path, network):
    """Seuls les réglages déjà sous leur nom à eux restent lus."""
    _recover(tmp_path, network, {"config": {
        "keycloak": {}, "keycloakIssuerUrl": SSO, "issuer": "https://ecarte.example",
        "realm": "mirai"}})
    assert _read(tmp_path, "keycloakIssuerUrl") == SSO
    assert _read(tmp_path, "keycloakRealm") is None


def test_the_snapshot_ignores_a_keycloak_dictionary_at_the_root_beside_the_section_settings(
        tmp_path, network):
    _recover(tmp_path, network, {"config": {"issuer": SSO}, "keycloak": {"realm": "autre"}})
    assert _read(tmp_path, "keycloakIssuerUrl") == SSO
    assert _read(tmp_path, "keycloakRealm") is None


def test_a_section_with_only_a_return_address_hides_the_root_keycloak_dictionary(tmp_path, network):
    """Dans l'instantané, cette section porte la seule adresse de retour : le
    dictionnaire `keycloak` de la racine n'est pas lu."""
    callback = _callback()
    _recover(tmp_path, network, {"config": {"keycloak_redirect_uri": callback},
                                 "keycloak": {"issuer": SSO}})
    assert _read(tmp_path, "keycloak_redirect_uri") == callback
    assert _read(tmp_path, "keycloakIssuerUrl") is None


def test_the_settings_are_kept_trimmed_and_blank_ones_are_dropped(tmp_path, network):
    _recover(tmp_path, network, {"config": {"issuer": "  https://sso.example/  ", "realm": "   "}})
    assert _read(tmp_path, "keycloakIssuerUrl") == "https://sso.example/"
    assert _read(tmp_path, "keycloakRealm") is None


@pytest.mark.parametrize("section, kept", [
    ({"keycloak_client_secret": "secret-du-client"}, {"keycloak_client_secret": ""}),
    ({"clientSecret": "secret-du-client"}, {"clientSecret": ""}),
    ({"client_secret": "secret-du-client"}, {"client_secret": ""}),
    ({"keycloak": {"client_secret": "secret-du-client"}}, {"keycloak": {"client_secret": ""}}),
    ({"keycloak": {"clientSecret": "secret-du-client"}}, {"keycloak": {"clientSecret": ""}}),
    ({"keycloak": {"keycloakClientSecret": "secret-du-client"}},
     {"keycloak": {"keycloakClientSecret": ""}}),
], ids=["keycloak_client_secret", "clientSecret", "client_secret", "nested-client_secret",
        "nested-clientSecret", "nested-keycloakClientSecret"])
def test_the_client_secret_is_never_written_to_disk(tmp_path, network, section, kept):
    """Le secret ne reste sur disque que sous sa clé, vidée, dans l'instantané."""
    _recover(tmp_path, network, {"config": section})
    for folder, _, files in os.walk(tmp_path):
        for name in files:
            with open(os.path.join(folder, name), "rb") as handle:
                assert b"secret-du-client" not in handle.read(), name
    with open(os.path.join(tmp_path, "mirai", "dm_snapshot.json"), encoding="utf-8") as handle:
        assert json.load(handle)["config_data"] == {"config": kept}


def _renewals(tmp_path, network, served, **settings):
    """Les demandes de renouvellement qu'envoie la reprise d'un poste dont la
    session a expiré ; Keycloak les refuse, la reprise s'arrête là."""
    network.on("POST", "", status=400)
    _recover(tmp_path, network, served, refresh_token="jeton-de-renouvellement",
             access_token=make_jwt({"email": EMAIL, "exp": int(time.time()) - 60}), **settings)
    return network.requests("POST", "")


def _form(sent):
    return dict(urllib.parse.parse_qsl(sent.body.decode("utf-8"), keep_blank_values=True))


def test_an_expired_session_is_renewed_at_the_token_endpoint_of_the_realm(tmp_path, network):
    [sent] = _renewals(tmp_path, network, _keycloak())
    assert sent.url == REALM_TOKEN
    assert sent.header("Content-Type") == "application/x-www-form-urlencoded"
    assert _form(sent) == {"grant_type": "refresh_token",
                           "refresh_token": "jeton-de-renouvellement", "client_id": "bureautique"}


def test_a_renewal_logs_the_type_of_the_refresh_token_received_never_a_token(
        tmp_path, network, caplog):
    """Au démarrage, cette ligne dit si la session du poste est longue (Offline)."""
    stored = {"access_token": make_jwt({"email": EMAIL, "exp": int(time.time()) - 60}),
              "refresh_token": "jeton-de-renouvellement"}
    renewed = {"access_token": make_jwt({"email": EMAIL, "exp": int(time.time()) + 300}),
               "refresh_token": make_jwt({"typ": "Offline"})}
    network.on("POST", REALM_TOKEN, renewed)
    network.on("POST", "/enroll", {})
    with caplog.at_level(logging.INFO):
        _recover(tmp_path, network, _keycloak(), **stored)
    assert [line for line in caplog.messages if "refresh token type: Offline" in line]
    assert [line for line in caplog.messages
            if any(token in line for token in (*stored.values(), *renewed.values()))] == []


def test_a_refused_renewal_logs_the_reason_given_by_keycloak(tmp_path, network, caplog):
    network.on("POST", REALM_TOKEN, {"error": "invalid_grant",
                                     "error_description": "Token is not active"}, status=400)
    with caplog.at_level(logging.INFO):
        _renewals(tmp_path, network, _keycloak())
    assert [line for line in caplog.messages
            if "invalid_grant" in line and "Token is not active" in line]
    assert [line for line in caplog.messages if "jeton-de-renouvellement" in line] == []


_TOKEN_FROM_DM = ("token_endpoint", "tokenEndpoint", "keycloakTokenEndpoint",
                  "keycloak_token_endpoint", "token_url", "tokenUrl", "token")
_TOKEN_FROM_DM_NESTED = ("token_endpoint", "tokenEndpoint", "token_url", "tokenUrl", "token")
_TOKEN_FROM_WORKSTATION = ("keycloakTokenEndpoint", "keycloak_token_endpoint",
                           "token_endpoint", "tokenEndpoint")


def _source_cases(**tables):
    return [pytest.param(source, chosen, after, id=f"{source}-{chosen}")
            for source, names in tables.items() for chosen, after in _ranked(names)]


def _with_names(source, chosen, after, served=None):
    """La réponse et les réglages du poste où `source` porte les noms donnés."""
    served = served or _keycloak()
    names = _named(chosen, after)
    if source == "workstation":
        return served, names
    if source == "nested":
        served["config"]["keycloak"] = names
    else:
        served["config"].update(names)
    return served, {}


@pytest.mark.parametrize("source, chosen, after", _source_cases(
    flat=_TOKEN_FROM_DM, nested=_TOKEN_FROM_DM_NESTED, workstation=_TOKEN_FROM_WORKSTATION))
def test_a_named_token_endpoint_replaces_that_of_the_realm(tmp_path, network, source, chosen, after):
    """Celui que nomme le Device Management l'emporte sur celui du poste."""
    served, settings = _with_names(source, chosen, after)
    settings = settings or {"keycloakTokenEndpoint": "https://sso-local.example/token"}
    assert [sent.url for sent in _renewals(tmp_path, network, served, **settings)] == [CHOSEN]


@pytest.mark.parametrize("first", _POSITIONS)
def test_the_renewal_looks_for_the_token_endpoint_in_the_section_then_at_the_root(
        tmp_path, network, first):
    renewals = _renewals(tmp_path, network, _placed(first, "token_endpoint"))
    assert [sent.url for sent in renewals] == [CHOSEN]


def test_the_renewal_ignores_a_keycloak_dictionary_at_the_root_beside_the_section_settings(
        tmp_path, network):
    """La section porte déjà des réglages Keycloak à plat : le dictionnaire `keycloak`
    de la racine est laissé de côté, le renouvellement va au point du realm."""
    served = _keycloak()
    served["keycloak"] = {"token_endpoint": CHOSEN}
    [sent] = _renewals(tmp_path, network, served)
    assert sent.url == REALM_TOKEN


def test_an_empty_keycloak_dictionary_hides_the_flat_token_url_from_the_renewal(tmp_path, network):
    """Le dictionnaire `keycloak` vide masque le point de jeton posé à plat : le
    renouvellement va au point du realm."""
    [sent] = _renewals(tmp_path, network, _keycloak(keycloak={}, token_url=CHOSEN))
    assert sent.url == REALM_TOKEN


def test_a_section_holding_only_a_return_address_leaves_the_renewal_to_the_root_keycloak_dictionary(
        tmp_path, network):
    """Une section qui ne porte qu'une adresse de retour ne compte pas comme réglages
    Keycloak : le renouvellement lit le dictionnaire `keycloak` de la racine."""
    served = {"config": {"keycloak_redirect_uri": _callback()},
              "keycloak": {"token_endpoint": CHOSEN, "clientId": "c"}}
    renewals = _renewals(tmp_path, network, served)
    assert [sent.url for sent in renewals] == [CHOSEN]
    assert _form(renewals[0])["client_id"] == "c"


@pytest.mark.parametrize("relay", [DM + "/auth/token", DM + "/auth/token/"])
def test_a_token_endpoint_behind_the_relay_receives_the_form_wrapped(tmp_path, network, relay):
    """Un pare-feu applicatif bloque les formulaires vers /openid-connect/token : le
    relais du Device Management les reçoit en JSON, encodés en base64."""
    [sent] = _renewals(tmp_path, network, _keycloak(keycloakTokenEndpoint=relay))
    assert sent.url == relay
    assert sent.header("Content-Type") == "application/json"
    form = urllib.parse.parse_qsl(base64.b64decode(sent.json()["p"]).decode("utf-8"),
                                  keep_blank_values=True)
    assert dict(form) == {"grant_type": "refresh_token",
                          "refresh_token": "jeton-de-renouvellement", "client_id": "bureautique"}


def test_without_a_token_endpoint_the_session_is_not_renewed(tmp_path, network):
    assert _renewals(tmp_path, network, _keycloak(keycloakIssuerUrl=None)) == []


_CLIENT_ID_FROM_DM = ("keycloakClientId", "keycloak_client_id", "clientId", "client_id")
_CLIENT_ID_FROM_DM_NESTED = ("client_id", "clientId", "clientID", "keycloakClientId")
_CLIENT_ID_FROM_WORKSTATION = ("keycloakClientId", "keycloak_client_id", "client_id")


@pytest.mark.parametrize("source, chosen, after", _source_cases(
    flat=_CLIENT_ID_FROM_DM, nested=_CLIENT_ID_FROM_DM_NESTED,
    workstation=_CLIENT_ID_FROM_WORKSTATION))
def test_the_renewal_names_the_client_under_each_accepted_name(
        tmp_path, network, source, chosen, after):
    served, settings = _with_names(source, chosen, after, _keycloak(keycloakClientId=None))
    [sent] = _renewals(tmp_path, network, served, **settings)
    assert _form(sent)["client_id"] == CHOSEN


@pytest.mark.parametrize("source, chosen", [
    *[("flat", name) for name in _CLIENT_ID_FROM_DM],
    ("nested", "client_id"), ("nested", "clientId")])
def test_the_renewal_prefers_the_client_of_the_device_management(
        tmp_path, network, source, chosen):
    """Comme à la connexion, il passe avant le réglage du poste."""
    served, _ = _with_names(source, chosen, (), _keycloak(keycloakClientId=None))
    [sent] = _renewals(tmp_path, network, served, keycloakClientId="poste")
    assert _form(sent)["client_id"] == CHOSEN


@pytest.mark.parametrize("chosen", ["clientID", "keycloakClientId"])
def test_a_client_named_otherwise_in_a_keycloak_dictionary_beats_the_workstation(
        tmp_path, network, chosen):
    """Sous ces noms, le dictionnaire ne le donne qu'à travers l'instantané, qui
    passe avant le réglage du poste."""
    served, _ = _with_names("nested", chosen, (), _keycloak(keycloakClientId=None))
    [sent] = _renewals(tmp_path, network, served, keycloakClientId="poste")
    assert _form(sent)["client_id"] == CHOSEN


@pytest.mark.parametrize("source, chosen, after", _source_cases(
    flat=("keycloak_client_secret", "clientSecret", "client_secret"),
    nested=("client_secret", "clientSecret")))
def test_the_renewal_sends_the_client_secret_of_the_device_management(
        tmp_path, network, source, chosen, after):
    served, _ = _with_names(source, chosen, after)
    [sent] = _renewals(tmp_path, network, served)
    assert _form(sent)["client_secret"] == CHOSEN


def _email_lookups(tmp_path, network, served):
    """Les adresses où la reprise d'un poste va chercher l'adresse électronique que
    sa session ne porte pas, et le jeton qu'elle y présente."""
    network.on("GET", CONFIG, served)
    network.on("GET", "", status=401)
    session = make_jwt({"exp": int(time.time()) + 3600})
    MainJobShell(_job(tmp_path, access_token=session)).recover_llm_auth()
    return [(sent.url, sent.header("Authorization") == "Bearer " + session)
            for sent in network.requests("GET", "") if CONFIG not in sent.url]


@pytest.mark.parametrize("source, chosen, after", _source_cases(
    flat=("userinfo_endpoint", "userinfoEndpoint", "keycloakUserinfoEndpoint",
          "keycloak_userinfo_endpoint", "user_info_endpoint", "userInfoEndpoint", "userinfo"),
    nested=("userinfo_endpoint", "userinfoEndpoint", "user_info_endpoint", "userInfoEndpoint",
            "userinfo")))
def test_the_email_is_looked_up_at_the_userinfo_endpoint_of_the_device_management(
        tmp_path, network, source, chosen, after):
    served, _ = _with_names(source, chosen, after)
    assert _email_lookups(tmp_path, network, served) == [(CHOSEN, True)]


def test_without_a_userinfo_endpoint_the_email_is_not_looked_up(tmp_path, network):
    assert _email_lookups(tmp_path, network, _keycloak()) == []


def _at_the_root(**changes):
    """La réponse du Device Management, ses réglages à la racine, sans section."""
    return _keycloak(**changes)["config"]


def test_the_login_reads_the_settings_at_the_root_of_an_answer_without_a_section(login):
    opened = login(_at_the_root())
    assert opened.page == AUTHORIZATION


def test_an_emptied_return_address_of_the_workstation_falls_back_to_the_root_of_an_answer(login):
    """Sans section, l'adresse de retour se lit à la racine de la réponse reçue."""
    served = _at_the_root()
    opened = login(served, keycloak_redirect_uri="")
    assert opened.query["redirect_uri"] == served["keycloak_redirect_uri"]


def test_a_renewal_with_the_settings_at_the_root_goes_to_the_realm_without_the_secret(
        tmp_path, network):
    [sent] = _renewals(tmp_path, network, _at_the_root(keycloak_client_secret="secret-du-client"))
    assert sent.url == REALM_TOKEN
    assert "client_secret" not in _form(sent)


def test_a_userinfo_endpoint_at_the_root_is_not_used(tmp_path, network):
    assert _email_lookups(tmp_path, network, _at_the_root(userinfo_endpoint=CHOSEN)) == []


def _beside_an_empty_root_dictionary():
    """Une réponse sans section : un dictionnaire `keycloak` vide à la racine, les
    réglages sous `endpoints.keycloak`."""
    return {"keycloak": {}, "endpoints": {"keycloak": {
        "issuerUrl": SSO, "realm": "mirai", "clientId": "bureautique", "token_endpoint": CHOSEN,
        "redirect_uri": _callback()}}}


def test_the_login_ignores_the_settings_beside_an_empty_root_dictionary(login):
    """La connexion lit l'instantané, que ce dictionnaire vide laisse sans réglage."""
    opened = login(_beside_an_empty_root_dictionary())
    assert opened.opened == []
    assert opened.boxes == [_incomplete("msg.kc_endpoints_missing")]


def test_the_renewal_reads_the_settings_beside_an_empty_root_dictionary(tmp_path, network):
    """Le renouvellement lit la réponse reçue, où ce dictionnaire vide est passé."""
    [sent] = _renewals(tmp_path, network, _beside_an_empty_root_dictionary())
    assert sent.url == CHOSEN
    assert _form(sent)["client_id"] == "bureautique"


@pytest.mark.parametrize("from_workstation", [None, "https://sso-local.example/token"])
def test_a_token_endpoint_under_its_own_name_in_a_keycloak_dictionary_beats_the_workstation(
        tmp_path, network, from_workstation):
    """Sous ce nom, le dictionnaire ne le donne qu'à travers l'instantané, qui passe
    avant le réglage du poste ; il l'emporte encore sur le point du realm."""
    served = _keycloak()
    served["config"]["keycloak"] = {"keycloakTokenEndpoint": CHOSEN, "clientId": "bureautique"}
    settings = {} if from_workstation is None else {"keycloakTokenEndpoint": from_workstation}
    assert [sent.url for sent in _renewals(tmp_path, network, served, **settings)] == [CHOSEN]


def test_a_userinfo_endpoint_under_its_own_name_in_a_keycloak_dictionary_is_not_used(
        tmp_path, network):
    served = _keycloak()
    served["config"]["keycloak"] = {"keycloakUserinfoEndpoint": CHOSEN}
    assert _email_lookups(tmp_path, network, served) == []


def test_an_allowed_list_sent_as_a_list_is_kept_as_its_text(tmp_path, network):
    addresses = ["http://localhost:28443/callback", "http://127.0.0.1:28443/callback"]
    _recover(tmp_path, network, {"config": {"keycloak_allowed_redirect_uri": addresses}})
    assert _read(tmp_path, "keycloak_allowed_redirect_uri") == str(addresses)


def test_an_allowed_list_sent_as_a_list_by_the_device_management_refuses_every_address(login):
    callback = _callback()
    opened = login(_keycloak(keycloak_redirect_uri=callback,
                             keycloak_allowed_redirect_uri=[callback]))
    assert opened.opened == []
    assert opened.boxes == _refused()


def test_an_allowed_list_naming_the_return_address_as_written_lets_its_full_form_go(login):
    written = f"http://localhost:{_free_port()}"
    opened = login(_keycloak(keycloak_redirect_uri=written, keycloak_allowed_redirect_uri=written))
    assert opened.query["redirect_uri"] == written + "/"


def test_an_allowed_list_naming_only_the_full_form_of_the_return_address_refuses_it(login):
    written = f"http://localhost:{_free_port()}"
    opened = login(_keycloak(keycloak_redirect_uri=written,
                             keycloak_allowed_redirect_uri=written + "/"))
    assert opened.opened == []
    assert opened.boxes == _refused()


def test_the_login_reads_the_client_of_the_workstation_under_one_name_only(login):
    opened = login(_keycloak(keycloakClientId=None), keycloak_client_id="poste")
    assert opened.opened == []
    assert opened.boxes == [_incomplete("msg.kc_client_id_missing")]


@pytest.mark.parametrize("name", ["keycloak_redirect_uri", "redirect_uri", "redirectUri"])
def test_an_emptied_return_address_of_the_workstation_falls_back_to_the_config_section(
        login, name):
    """Le réglage vide du poste ne masque pas l'adresse que la section `config` de
    la réponse donne, sous chacun de ses noms."""
    callback = _callback()
    changes = {"keycloak_redirect_uri": None, "keycloak_allowed_redirect_uri": None, name: callback}
    opened = login(_keycloak(**changes), keycloak_redirect_uri="")
    assert opened.query["redirect_uri"] == callback


def test_an_emptied_return_address_of_the_workstation_hides_no_section_of_the_answer(login):
    """Vide sur le poste, l'adresse de retour du Device Management passe, quelle
    que soit la section qui la porte."""
    served = _keycloak()
    opened = login({"settings": served["config"]}, keycloak_redirect_uri="")
    assert opened.query["redirect_uri"] == served["config"]["keycloak_redirect_uri"]


def test_a_blank_name_hides_the_names_after_it(tmp_path, network):
    _recover(tmp_path, network, {"config": {"issuerUrl": "   ", "issuer": SSO}})
    assert _read(tmp_path, "keycloakIssuerUrl") is None


def test_a_setting_named_token_in_the_section_is_taken_for_the_token_endpoint(tmp_path, network):
    """Une valeur qui n'est pas une adresse : le renouvellement ne part nulle part."""
    assert _renewals(tmp_path, network, _keycloak(token="jeton-quelconque")) == []


def test_an_issuer_ending_in_realms_gets_a_second_realms_segment(login):
    opened = login(_keycloak(keycloakIssuerUrl=SSO + "/realms"))
    assert opened.page == SSO + "/realms/realms/mirai/protocol/openid-connect/auth"


def test_a_client_secret_written_in_the_settings_of_the_workstation_is_not_sent(
        tmp_path, network):
    [sent] = _renewals(tmp_path, network, _keycloak(), keycloak_client_secret="secret-du-poste")
    assert "client_secret" not in _form(sent)


@pytest.mark.parametrize("refusal", [
    {"status": 400, "body": {"error": "invalid_grant"}},
    {"status": 503},
], ids=["refused", "unavailable"])
def test_a_first_enrollment_whose_session_cannot_be_renewed_opens_the_sign_in_page(
        login, network, refusal):
    """Au premier enrôlement, une session expirée que Keycloak ne renouvelle pas
    ouvre la page de connexion : l'utilisateur peut se connecter."""
    network.on("POST", REALM_TOKEN, **refusal)
    opened = login(_keycloak(), enrolled=False,
                   access_token=make_jwt({"exp": int(time.time()) - 60}),
                   refresh_token="renouvellement-1")
    [renewal] = network.requests("POST", REALM_TOKEN)
    assert _form(renewal)["grant_type"] == "refresh_token"
    assert opened.page == AUTHORIZATION

"""Renouvellement du jeton SSO : quand plusieurs fils trouvent le jeton d'accès
expiré en même temps, le jeton de renouvellement n'est échangé qu'une fois ;
tant que LibreOffice est ouvert, il est échangé à intervalle fixe ; un refus du
SSO dit sa cause."""

import base64
import io
import json
import threading
import time
import urllib.error
import urllib.parse

from src.mirai.shell import token_refresh


def test_a_token_renewed_while_waiting_is_reused_without_a_second_exchange():
    lock = threading.Lock()
    stored = {"token": ""}
    exchanges = []

    def refresh():
        exchanges.append(1)
        time.sleep(0.2)                 # le SSO répond lentement
        stored["token"] = "neuf"
        return "neuf"

    results = []
    threads = [threading.Thread(target=lambda: results.append(
        token_refresh.refresh_once(lock, lambda: stored["token"], refresh))) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(exchanges) == 1
    assert results == ["neuf", "neuf", "neuf"]


def test_a_refused_exchange_gives_no_token():
    assert token_refresh.refresh_once(threading.Lock(), lambda: "", lambda: None) is None


def test_the_client_comes_from_the_dm_configuration_then_from_the_settings():
    settings = {"keycloak_client_id": "local", "client_secret": "s"}
    assert token_refresh.refresh_payload("rt", {"clientId": "dm"}, settings.get) == {
        "grant_type": "refresh_token", "refresh_token": "rt", "client_id": "dm",
        "client_secret": "s"}
    assert token_refresh.refresh_payload("rt", {}, lambda _key: "")["client_id"] == ""


class _Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def _refusing(status, body):
    def send(request):
        raise urllib.error.HTTPError(request.full_url, status, "Bad Request", {},
                                     io.BytesIO(body))
    return send


def test_the_session_is_renewed_after_each_pause_until_the_loop_is_stopped():
    pauses = iter([True, True, True, False])
    renewals = []
    token_refresh.keep_alive(lambda: renewals.append(1), lambda: next(pauses), lambda _m: None)
    assert len(renewals) == 3


def test_a_renewal_that_raises_does_not_stop_the_following_ones():
    pauses = iter([True, True, False])
    renewals, logged = [], []

    def renew():
        renewals.append(1)
        raise OSError("réseau coupé")

    token_refresh.keep_alive(renew, lambda: next(pauses), logged.append)
    assert len(renewals) == 2
    assert logged == ["Session keep-alive: renewal raised OSError"] * 2


def test_the_exchange_reaches_the_dm_relay_as_a_base64_envelope():
    sent = []

    def send(request):
        sent.append(request)
        return _Answer(b'{"access_token": "a"}')

    form = {"grant_type": "refresh_token", "refresh_token": "rt", "client_id": "c"}
    answer = token_refresh.request_token(send, "https://dm.example.test/auth/token", form,
                                         lambda headers: headers, lambda _m: None)
    assert answer == {"access_token": "a"}
    envelope = json.loads(sent[0].data)
    assert dict(urllib.parse.parse_qsl(base64.b64decode(envelope["p"]).decode())) == form


def test_a_refusal_gives_and_logs_the_reason_the_sso_stated_and_no_token():
    logged = []
    body = b'{"error": "invalid_grant", "error_description": "Token is not active"}'
    answer = token_refresh.request_token(
        _refusing(400, body), "https://sso.example.test/token",
        {"grant_type": "refresh_token", "refresh_token": "rt-secret", "client_id": "c"},
        lambda headers: headers, logged.append)
    assert answer == {"error": "invalid_grant", "error_description": "Token is not active"}
    assert token_refresh.session_ended(answer)
    assert "invalid_grant: Token is not active" in logged[-1]
    assert not any("rt-secret" in line for line in logged)


def test_a_failure_without_a_stated_reason_does_not_end_the_session():
    answer = token_refresh.request_token(
        _refusing(502, b"<html>Bad Gateway</html>"), "https://sso.example.test/token",
        {"grant_type": "refresh_token"}, lambda headers: headers, lambda _m: None)
    assert answer is None
    assert not token_refresh.session_ended(answer)
    assert not token_refresh.session_ended({"error": "invalid_client"})

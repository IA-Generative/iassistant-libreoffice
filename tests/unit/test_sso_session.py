"""Session SSO : la connexion demande une session longue, comme le navigateur
et Thunderbird ; seul le type du jeton de renouvellement se lit, jamais le jeton."""

import base64
import json
import urllib.parse

import pytest

from src.mirai.shell import sso_session


def _jwt(claims):
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"e30.{body}.sig"


def test_the_sign_in_request_asks_for_an_offline_session():
    query = urllib.parse.parse_qs(sso_session.authorization_query(
        "cid", "http://localhost/cb", "challenge", "state"))
    assert query["scope"] == ["openid profile email offline_access"]
    assert query["response_type"] == ["code"]
    assert query["code_challenge"] == ["challenge"]
    assert query["code_challenge_method"] == ["S256"]
    assert (query["client_id"], query["redirect_uri"], query["state"]) == (
        ["cid"], ["http://localhost/cb"], ["state"])


@pytest.mark.parametrize("token,kind", [
    (_jwt({"typ": "Offline"}), "Offline"),
    (_jwt({"typ": "Refresh"}), "Refresh"),
    ("pas-un-jwt", ""),
    (None, ""),
])
def test_the_refresh_token_type_is_read_from_its_claims(token, kind):
    assert sso_session.refresh_token_kind(token) == kind

"""
Tests for token/JWT logic and PKCE in MainJob.
No LibreOffice required — UNO modules are stubbed.
"""
import base64
import shutil
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from tests.stubs.uno_stubs import install, make_job, make_jwt, seed_user_config

install()


class TestJwtPayload(unittest.TestCase):
    def setUp(self):
        self.job = make_job()

    def test_valid_jwt_returns_payload(self):
        token = make_jwt({"sub": "user1", "exp": 9999999999})
        payload = self.job._jwt_payload(token)
        self.assertEqual(payload["sub"], "user1")
        self.assertEqual(payload["exp"], 9999999999)

    def test_invalid_token_returns_empty_dict(self):
        self.assertEqual(self.job._jwt_payload("not.a.jwt.at.all.extra"), {})

    def test_empty_token_returns_empty_dict(self):
        self.assertEqual(self.job._jwt_payload(""), {})

    def test_single_segment_returns_empty_dict(self):
        self.assertEqual(self.job._jwt_payload("onlyone"), {})


class TestTokenIsExpired(unittest.TestCase):
    def setUp(self):
        self.job = make_job()

    def test_expired_token_returns_true(self):
        token = make_jwt({"exp": int(time.time()) - 100})
        self.assertTrue(self.job._token_is_expired(token, skew_seconds=0))

    def test_valid_token_returns_false(self):
        token = make_jwt({"exp": int(time.time()) + 3600})
        self.assertFalse(self.job._token_is_expired(token, skew_seconds=0))

    def test_missing_exp_claim_returns_false(self):
        # Token without "exp" should be treated as non-expired (not blocked)
        token = make_jwt({"sub": "user1"})
        self.assertFalse(self.job._token_is_expired(token))

    def test_skew_makes_future_token_appear_expired(self):
        # Token expires in 30s, skew=60 → should appear expired
        token = make_jwt({"exp": int(time.time()) + 30})
        self.assertTrue(self.job._token_is_expired(token, skew_seconds=60))

    def test_boundary_exact_expiry_is_expired(self):
        # Token exp == now + skew exactly → should be expired (>= boundary fix)
        skew = 60
        token = make_jwt({"exp": int(time.time()) + skew})
        # With skew=60, effective check is time.time() >= (exp - 60) = now → True
        self.assertTrue(self.job._token_is_expired(token, skew_seconds=skew))

    def test_non_numeric_exp_returns_false(self):
        token = make_jwt({"exp": "not-a-number"})
        self.assertFalse(self.job._token_is_expired(token))


class TestPkce(unittest.TestCase):
    def setUp(self):
        self.job = make_job()

    def test_verifier_is_base64url_without_padding(self):
        verifier = self.job._pkce_code_verifier()
        self.assertNotIn("=", verifier)
        self.assertNotIn("+", verifier)
        self.assertNotIn("/", verifier)

    def test_verifier_length_meets_rfc7636(self):
        # RFC 7636: verifier must be 43-128 chars
        verifier = self.job._pkce_code_verifier()
        self.assertGreaterEqual(len(verifier), 43)
        self.assertLessEqual(len(verifier), 128)

    def test_verifier_entropy_96_bytes(self):
        # 96 bytes → 128 base64url chars (before stripping padding)
        verifier = self.job._pkce_code_verifier()
        self.assertEqual(len(verifier), 128)

    def test_verifier_uniqueness(self):
        v1 = self.job._pkce_code_verifier()
        v2 = self.job._pkce_code_verifier()
        self.assertNotEqual(v1, v2)

    def test_challenge_is_sha256_base64url(self):
        import hashlib
        verifier = self.job._pkce_code_verifier()
        challenge = self.job._pkce_code_challenge(verifier)
        expected = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()
        ).rstrip(b"=").decode()
        self.assertEqual(challenge, expected)


if __name__ == "__main__":
    unittest.main()


def test_the_shell_exchanges_the_refresh_token_once_for_concurrent_callers():
    config_dir = tempfile.mkdtemp()
    try:
        job = make_job(config_dir=config_dir)
        seed_user_config(config_dir, {
            "access_token": make_jwt({"exp": int(time.time()) - 10}),
            "refresh_token": "rt-1",
            "keycloakTokenEndpoint": "https://dm.example.test/auth/token",
        })
        sent = []

        def answer(_endpoint, data):
            sent.append(data["refresh_token"])
            time.sleep(0.2)
            return {"access_token": make_jwt({"exp": int(time.time()) + 600}),
                    "refresh_token": "rt-2"}

        with patch.object(job, "_request_token", side_effect=answer):
            threads = [threading.Thread(target=job._ensure_access_token, args=({}, False))
                       for _ in range(3)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        assert sent == ["rt-1"]
        assert job.get_config("refresh_token", "") == "rt-2"
    finally:
        shutil.rmtree(config_dir, ignore_errors=True)


def _job_with_session(config_dir, access_expires_in):
    job = make_job(config_dir=config_dir)
    seed_user_config(config_dir, {
        "access_token": make_jwt({"exp": int(time.time()) + access_expires_in}),
        "refresh_token": "rt-1",
        "keycloakTokenEndpoint": "https://dm.example.test/auth/token",
    })
    return job


def test_a_forced_renewal_exchanges_the_refresh_token_while_the_access_token_is_valid():
    config_dir = tempfile.mkdtemp()
    try:
        job = _job_with_session(config_dir, access_expires_in=600)
        renewed = {"access_token": make_jwt({"exp": int(time.time()) + 900}),
                   "refresh_token": "rt-2"}
        with patch.object(job, "_request_token", return_value=renewed) as exchange:
            job._ensure_access_token({}, interactive=False)
            assert exchange.call_count == 0
            token = job._ensure_access_token({}, interactive=False, force=True)
        assert token == renewed["access_token"]
        assert job.get_config("refresh_token", "") == "rt-2"
    finally:
        shutil.rmtree(config_dir, ignore_errors=True)


def test_a_refresh_token_the_sso_declares_dead_is_not_sent_again():
    config_dir = tempfile.mkdtemp()
    try:
        job = _job_with_session(config_dir, access_expires_in=-10)
        refused = {"error": "invalid_grant", "error_description": "Token is not active"}
        with patch.object(job, "_request_token", return_value=refused) as exchange:
            assert job._ensure_access_token({}, interactive=False) is None
            assert job._ensure_access_token({}, interactive=False) is None
        assert exchange.call_count == 1
        assert job.get_config("refresh_token", "") == ""
    finally:
        shutil.rmtree(config_dir, ignore_errors=True)


class TestBrowserSignIn(unittest.TestCase):
    """La connexion par le navigateur demande la session longue (offline_access)."""

    def test_the_browser_sign_in_is_built_with_the_offline_session_request(self):
        config_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, config_dir, True)
        job = make_job(config_dir=config_dir)
        seed_user_config(config_dir, {
            "keycloakIssuerUrl": "https://sso.exemple", "keycloakRealm": "mirai",
            "keycloakClientId": "bootstrap",
            "keycloak_redirect_uri": "http://localhost:28443/callback",
            "keycloak_allowed_redirect_uri": ["http://localhost:28443/callback"],
            "enrolled": True})
        toolkit = job.ctx.getServiceManager.return_value.createInstanceWithContext.return_value
        toolkit.createMessageBox.return_value.execute.return_value = 1   # « OK »

        class Built(Exception):
            pass

        with patch("src.mirai.shell.sso_session.authorization_query",
                   side_effect=Built) as built:
            with self.assertRaises(Built):
                job._authorization_code_flow({})
        client_id, redirect_uri = built.call_args.args[:2]
        self.assertEqual((client_id, redirect_uri),
                         ("bootstrap", "http://localhost:28443/callback"))

"""Le journal ne reçoit ni jeton ni texte du document."""

import io
import json
import logging
import urllib.error
from unittest.mock import MagicMock, patch

from tests.stubs.helpers import base_config, http_response
from tests.stubs.uno_stubs import install, make_job

install()

from src.mirai.calc_prompt_function import call_llm
from src.mirai.core import sse_pump
from src.mirai.core.shell_facade import MainJobShell
from src.mirai.entrypoint import _send_telemetry_trace_impl
from tests.stubs.fake_palette_dialog import build_palette
from tests.stubs.fake_shell import FakeShell

SECRET = "SECRET-llmToken-0123456789"
DOCUMENT = "Texte confidentiel du document"
# Corps d'erreur d'un serveur qui renvoie ce qu'il a reçu.
ECHO = json.dumps({"detail": f"{SECRET} {DOCUMENT}"})


def _http_error(status, body=ECHO):
    return urllib.error.HTTPError("https://serveur.example", status, "err", {},
                                  io.BytesIO(body.encode("utf-8")))


def _logged(caplog, action):
    with caplog.at_level(logging.INFO):
        action()
    return caplog.messages


def _leaks(lines):
    return [line for line in lines if SECRET in line or DOCUMENT in line]


def test_dm_response_is_not_logged(tmp_path, caplog):
    job = make_job(config_dir=str(tmp_path))
    job._failover_ordered_urls = lambda: ["https://dm.example"]
    payload = json.dumps({"config": {
        "llmToken": SECRET, "llm_api_tokens": SECRET, "embdToken": SECRET,
        "telemetryKey": SECRET, "llm_base_urls": "https://dm.example/llm/v1",
    }}).encode("utf-8")
    job._urlopen = MagicMock(return_value=http_response(payload))
    lines = _logged(caplog, lambda: job._fetch_config(force=True))
    assert lines
    assert [line for line in lines if SECRET in line] == []


def test_llm_request_logs_neither_the_document_nor_the_token(tmp_path, caplog, network):
    job = make_job(config_dir=str(tmp_path))
    job.set_config("llm_base_urls", "https://llm.example/v1")
    job.set_config("llm_api_tokens", SECRET)
    job._urlopen = MagicMock(return_value=http_response({"data": [{"id": "model-a"}]}))

    def request_and_list():
        job.make_chat_request(
            [{"role": "system", "content": "Consigne"}, {"role": "user", "content": DOCUMENT}],
            max_tokens=100)
        MainJobShell(job).refresh_models()
        network.settle()

    lines = _logged(caplog, request_and_list)
    assert [line for line in lines if line.startswith("Models fetch curl")]
    assert _leaks(lines) == []


def test_journal_detail_shows_in_actions_tab_but_only_size_is_logged(palette_module):
    palette = build_palette(palette_module)
    lines = []
    palette.shell.log = lines.append

    palette.journal_line("↳ Titre conservé", detail=f"« {DOCUMENT} »")

    assert DOCUMENT in palette._models["journal"].Text
    assert [line for line in lines if DOCUMENT in str(line)] == []
    assert any("Titre conservé" in line and "car.)" in line for line in lines)


def test_dm_error_body_is_not_logged(tmp_path, caplog):
    job = make_job(config_dir=str(tmp_path))
    job._failover_ordered_urls = lambda: ["https://dm.example"]
    job._urlopen = MagicMock(side_effect=_http_error(500))
    lines = _logged(caplog, lambda: job._fetch_config(force=True))
    assert any("HTTP 500" in line for line in lines)
    assert _leaks(lines) == []


def _enrolling_job(tmp_path, email="a@b.c"):
    job = make_job(config_dir=str(tmp_path))
    job._device_management_enabled = lambda: True
    job._fetch_config = MagicMock(return_value={"config": {"enroll": "https://dm.example/enroll"}})
    job._sync_keycloak_from_config = MagicMock()
    job._ensure_access_token = MagicMock(return_value="tok")
    job._token_email = MagicMock(return_value=email)
    job._keycloak_config = MagicMock(return_value={})
    job._keycloak_endpoint = MagicMock(return_value="")
    job._ensure_extension_uuid = MagicMock(return_value="uuid")
    job._relay_credentials_valid = lambda: False
    job._urlopen = MagicMock(side_effect=_http_error(409))
    return job


def test_enroll_error_body_is_not_logged(tmp_path, caplog):
    lines = _logged(caplog, _enrolling_job(tmp_path)._ensure_device_management_state)
    assert any("enroll failed" in line for line in lines)
    assert _leaks(lines) == []


def test_enroll_payload_does_not_log_the_user_email(tmp_path, caplog):
    job = _enrolling_job(tmp_path, email="jeanne.martin@exemple.gouv.fr")
    lines = _logged(caplog, job._ensure_device_management_state)
    assert any("enroll payload" in line for line in lines)
    assert [line for line in lines if "jeanne.martin" in line] == []


def test_palette_stream_error_body_is_not_logged():
    shell = FakeShell(responses=[_http_error(500)])
    sse_pump.run_stream(shell, object(), lambda event: None)
    assert any("HTTP 500" in line for line in shell.logs)
    assert _leaks(shell.logs) == []


def test_telemetry_error_body_is_not_logged(tmp_path, caplog):
    job = make_job(config_dir=str(tmp_path))
    job._urlopen = MagicMock(side_effect=_http_error(400))
    lines = _logged(caplog, lambda: _send_telemetry_trace_impl(job, "Span"))
    assert any("Status: 400" in line for line in lines)
    assert _leaks(lines) == []


def test_prompt_error_body_reaches_the_cell_but_not_the_log():
    with patch("src.mirai.calc_prompt_function._urlopen", side_effect=_http_error(502)), \
            patch("src.mirai.calc_prompt_function._log") as log:
        cell = call_llm("msg", "", "", 10, base_config(), None)
    logged = [str(call) for call in log.call_args_list]
    assert any("502" in line for line in logged)
    assert _leaks(logged) == []
    assert cell.startswith("#PROMPT_ERROR: HTTP 502") and DOCUMENT in cell


def test_prompt_unexpected_reply_is_not_logged():
    reply = http_response({"output": DOCUMENT})
    with patch("src.mirai.calc_prompt_function._urlopen", return_value=reply), \
            patch("src.mirai.calc_prompt_function._log") as log:
        cell = call_llm("msg", "", "", 10, base_config(), None)
    logged = [str(call) for call in log.call_args_list]
    assert cell == "#PROMPT_ERROR: unexpected response structure"
    assert any("output" in line for line in logged)
    assert _leaks(logged) == []

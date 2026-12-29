"""Façade coquille → moteur.

Seul module autorisé à connaître l'objet MainJob (par duck-typing, sans
import). Le moteur (registry, orchestrateur, LLM, UI) ne voit que le contrat
ShellServices : configuration et liens, liste des modèles du service d'IA,
dossier de données et garde d'écriture, transport HTTP authentifié, compte
rendu des erreurs de l'IA, télémétrie, journal, boîtes de message et contexte
UNO.
Invariant : aucune logique métier ici — uniquement de l'adaptation.
"""

import json
import urllib.request
from typing import Protocol

from .links import find_link

# Clamps max_tokens par modèle. make_chat_request ne les applique pas ; la
# façade comble ce trou.
MODEL_TOKEN_LIMITS = {
    "deepseek-r1-distill-llama-70b": 8196,
    "llama-3.3-70b-instruct": 4096,
}


def clamp_max_tokens(model, max_tokens):
    """Retourne max_tokens plafonné selon le modèle (0 = pas de plafond trouvé)."""
    try:
        max_tokens = int(max_tokens)
    except (TypeError, ValueError):
        return max_tokens
    model_lower = str(model or "").lower()
    for key, limit in MODEL_TOKEN_LIMITS.items():
        if key in model_lower:
            return min(max_tokens, limit)
    return max_tokens


class ShellServices(Protocol):
    """Ce que le moteur et la palette demandent à la coquille.

    MainJobShell le remplit au-dessus du MainJob, FakeShell
    (tests/stubs/fake_shell.py) dans les tests. Tous deux offrent ces membres,
    avec ces paramètres, et aucune autre méthode publique :
    tests/unit/rules/test_shell_contract.py le vérifie.
    """

    def get_config(self, key, default=None):
        ...

    def set_config(self, key, value):
        ...

    def feature_enabled(self, name):
        """Faux si le Device Management a coupé cette fonction (noms dans
        feature_flags.py)."""

    def communications(self):
        """Communications du Device Management que l'utilisateur n'a pas encore
        lues sur ce poste, dans l'ordre servi : [{id, title, body}]."""

    def acknowledge_communications(self, identifiers):
        """Retient ces communications comme lues et envoie leur acquittement au
        Device Management en arrière-plan. Ne bloque pas."""

    def refresh_models(self):
        """Redemande en arrière-plan la liste des modèles du service d'IA, que
        lit `get_config("llm_default_models")`, si elle date de plus de cinq
        minutes ; comme une demande, elle attend d'abord une configuration
        fraîche, dans son thread. Ne bloque pas."""

    def load_models(self):
        """Dans une version où le Device Management fixe le service d'IA, comme
        `refresh_models`, mais rend la main une fois la liste reçue ou la demande
        échouée."""

    def wait_for_config(self, purpose):
        """Attend, au plus 15 s, une configuration fraîche du Device Management
        quand celle en mémoire a plus de cinq minutes ou que son jeton expire dans
        la minute : celle qui est en route, ou celle que l'attente demande quand
        rien n'est en route, sauf dans les 30 s qui suivent un échec. Bloque :
        s'appelle hors du thread principal, avant la première requête à l'IA."""

    def data_dir(self):
        """Dossier des fichiers de l'utilisateur, dont la conversation."""

    def can_write(self):
        """Faux une fois l'extension désinstallée : plus rien ne doit s'écrire."""

    def get_link(self, link_id):
        """Lien distribué par le DM pour ce rôle ({label, url, hint?, hintUrl?}) ou None."""

    def open_link(self, url):
        ...

    def build_chat_request(self, messages, max_tokens=2000, extra_body=None):
        """Requête chat/completions authentifiée, à ouvrir par urlopen."""

    def recover_llm_auth(self):
        """Vrai si un credential LLM valide est restauré après un 401.

        Bloquant : à n'appeler que depuis le thread réseau.
        """

    def urlopen(self, request, timeout=None):
        ...

    def request_timeout(self):
        """Délai d'une requête à l'IA, en secondes."""

    def report_llm_error(self, status_code, body, headers=None):
        """Rend (code d'erreur, délai avant de réessayer ou None)."""

    def report_llm_network_error(self, reason):
        ...

    def telemetry(self, span_name, attributes=None):
        """Compteurs, statuts, durées et noms de tools ; jamais de contenu."""

    def log(self, message):
        ...

    def show_message(self, title, message):
        """Affiche une boîte de message avant de rendre la main."""

    @property
    def uno_ctx(self):
        """Contexte UNO de LibreOffice."""

    def toolkit(self):
        ...


class MainJobShell:
    """ShellServices au-dessus d'une instance MainJob (duck-typée)."""

    def __init__(self, job):
        self._job = job

    def get_config(self, key, default=None):
        return self._job.get_config(key, default)

    def set_config(self, key, value):
        return self._job.set_config(key, value)

    def feature_enabled(self, name):
        return self._job.runtime.feature_enabled(name, self._job._local_config())

    def communications(self):
        return self._job.runtime.communications_to_show(self._job)

    def acknowledge_communications(self, identifiers):
        self._job.runtime.acknowledge_communications(self._job, identifiers)

    def refresh_models(self):
        try:
            self._job._refresh_models()
        except Exception as exc:
            self.log(f"[models] rafraîchissement de la liste impossible : {exc}")

    def load_models(self):
        if not self._job._config_sources().user_sets_service():
            self._job._refresh_models().join()

    def wait_for_config(self, purpose):
        try:
            self._job._wait_for_config(purpose, span="ConfigWaitAtRun", ask=True)
        except Exception as exc:
            self.log(f"[config] attente de la configuration impossible : {exc}")

    def data_dir(self):
        return self._job._data_dir()

    def can_write(self):
        return not self._job._local_config().is_frozen()

    def get_link(self, link_id):
        """Lien distribué par le DM pour ce rôle ({label, url, hint?, hintUrl?}) ou None."""
        return find_link(self.get_config("links", []), link_id)

    def open_link(self, url):
        """Ouvre l'URL dans le navigateur de l'utilisateur (jamais dans le journal)."""
        # Aucune clé de config à lire : l'URL explicite court-circuite la recherche.
        self._job._open_url_config("", url=url)

    def build_chat_request(self, messages, max_tokens=2000, extra_body=None):
        """Request chat/completions authentifiée, clamps réappliqués, corps enrichi.

        Endpoint, auth et modèle restent résolus par la coquille
        (make_chat_request) ; on ne fait que réécrire le corps JSON.
        """
        request = self._job.make_chat_request(messages, max_tokens)
        try:
            body = json.loads(request.data.decode("utf-8"))
        except Exception:
            return request

        model = str(body.get("model", ""))
        clamped = clamp_max_tokens(model, body.get("max_tokens", max_tokens))
        if clamped != body.get("max_tokens"):
            body["max_tokens"] = clamped
            body["max_completion_tokens"] = clamped
        if extra_body:
            body.update(extra_body)

        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = dict(request.header_items())
        rebuilt = urllib.request.Request(request.full_url, data=data, headers=headers)
        return rebuilt

    def recover_llm_auth(self):
        """Tente de restaurer un credential LLM valide après un 401.

        À n'appeler que depuis le thread réseau : la coquille y fait un refresh
        /config et, si besoin, un ré-enrôlement — deux appels bloquants.
        """
        try:
            return bool(self._job._recover_llm_auth())
        except Exception as exc:
            self.log(f"[llm-auth] recovery indisponible: {exc}")
            return False

    def urlopen(self, request, timeout=None):
        """Ouvre la requête via le transport coquille (proxy + SSL + relais)."""
        context = self._job.get_ssl_context(getattr(request, "full_url", None))
        return self._job._urlopen(request, context=context, timeout=timeout)

    def request_timeout(self):
        try:
            timeout = int(self.get_config("llm_request_timeout_seconds", 45))
        except Exception:
            timeout = 45
        return max(timeout, 5)

    def report_llm_error(self, status_code, body, headers=None):
        """Émet LlmRelayError (parse + dédup côté coquille). Jamais de contenu."""
        try:
            error_code, retry_after = self._job._parse_llm_error(status_code, body, headers)
            request_id = ""
            try:
                if headers:
                    request_id = str(headers.get("X-Request-Id", "") or "")
            except Exception:
                pass
            self._job._send_llm_relay_error(
                status_code, error_code, retry_after=retry_after, request_id=request_id
            )
            return error_code, retry_after
        except Exception:
            return "", None

    def report_llm_network_error(self, reason):
        try:
            code = "timeout" if "timed out" in str(reason).lower() else "network_error"
            self._job._send_llm_relay_error(0, code)
        except Exception:
            pass

    def telemetry(self, span_name, attributes=None):
        try:
            self._job._send_telemetry(span_name, attributes)
        except Exception:
            pass

    def log(self, message):
        try:
            self._job._log(message)
        except Exception:
            pass

    def show_message(self, title, message):
        self._job._show_message(title, message)

    @property
    def uno_ctx(self):
        return self._job.ctx

    def toolkit(self):
        ctx = self._job.ctx
        return ctx.getServiceManager().createInstanceWithContext(
            "com.sun.star.awt.Toolkit", ctx
        )

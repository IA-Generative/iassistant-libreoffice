"""Pont coquille → moteur : points d'entrée appelés par le dispatcher de la
coquille (palette, sonde du modèle).

Import paresseux depuis le dispatcher de la coquille — zéro coût au chargement
de l'extension tant qu'aucune action du moteur n'est déclenchée.
"""

from ..i18n import t as _t
from .shell_facade import MainJobShell


def test_model_capabilities(job):
    """Mesure ce que le modèle sait faire avec des outils, et le dit.

    Déclenché depuis le menu : la sonde coûte deux allers-retours, elle ne doit
    pas surgir au milieu du travail de l'utilisateur. Le verdict est mémorisé
    par couple (endpoint, modèle) et sert ensuite à choisir le chemin
    d'exécution — au lieu de le deviner à la formulation du prompt.
    """
    from . import capabilities as caps
    from .llm_client import LLMClient

    shell = MainJobShell(job)
    endpoint = str(shell.get_config("llm_base_urls", "") or "")
    model_name = str(shell.get_config("llm_default_models", "") or "")

    shell.log(f"[capabilities] sonde du modèle {model_name!r}")
    try:
        verdict = caps.probe(LLMClient(shell), model=model_name)
    except Exception as exc:
        shell.log(f"[capabilities] sonde impossible : {exc}")
        job._show_message(
            _t("entry.test_title"),
            _t("entry.test_failed", detail=exc))
        return None

    shell.log(f"[capabilities] {model_name} → accepte={verdict.accepts_tools} "
              f"appelle={verdict.calls_tool} enchaîne={verdict.chains} "
              f"({verdict.detail})")
    shell.telemetry("AssistantModelProbe", {
        "plugin.action": "assistant.probe",
        "assistant.accepts_tools": str(verdict.accepts_tools).lower(),
        "assistant.calls_tool": str(verdict.calls_tool).lower(),
        "assistant.chains": str(verdict.chains).lower(),
    })

    # Une sonde interrompue ne dit rien du modèle. Ni verdict annoncé, ni
    # verdict mémorisé : il écraserait le précédent.
    if verdict.error:
        job._show_message(
            _t("entry.test_title"),
            _t("entry.test_failed", detail=verdict.detail))
        return verdict

    caps.save_cached(shell, endpoint, model_name, verdict)
    job._show_message(
        _t("entry.test_title"),
        _t("entry.model_line", model=model_name or _t("entry.model_undefined"))
        + "\n\n" + verdict.summary() + "\n\n"
        + _t("entry.detail", detail=verdict.detail))
    return verdict


def _open_attributes(shell, model, app):
    """Ce qu'on sait de la situation à l'ouverture — sans réseau, sans document.

    Deux informations décident du chemin d'exécution et n'étaient nulle part :

    - `selection.active` : une demande libre porte sur la sélection quand elle
      existe, sur le document entier sinon ;
    - `caps.measured` / `caps.agentic` : le verdict est MESURÉ par le menu
      « Tester le modèle » et son défaut, en l'absence de mesure, est NON. Un
      poste jamais sondé ne passe donc jamais en mode agentique — mais rien ne
      permettait de distinguer « sonde jamais lancée » (un geste utilisateur le
      corrige) de « modèle incapable d'enchaîner » (il faut changer de modèle).
    """
    from . import capabilities as caps

    attributes = {"plugin.action": "assistant.open", "assistant.app": app}

    selected = ""
    if app == "writer":
        try:
            selected = model.CurrentController.getSelection().getByIndex(0).getString()
        except Exception:
            selected = ""
    attributes["selection.active"] = bool((selected or "").strip())

    verdict = None
    try:
        verdict = caps.load_cached(shell,
                                   shell.get_config("llm_base_urls", ""),
                                   shell.get_config("llm_default_models", ""))
    except Exception:
        verdict = None
    attributes["caps.measured"] = verdict is not None
    attributes["caps.agentic"] = bool(verdict and verdict.supports_agentic)
    return attributes


def open_palette(job, model):
    """Ouvre la palette universelle sur le document courant."""
    shell = MainJobShell(job)
    if hasattr(model, "Text"):
        app = "writer"
    elif hasattr(model, "Sheets"):
        app = "calc"
    else:
        shell.log(f"[palette] composant courant sans Text/Sheets : {type(model)}")
        try:
            job._show_message(_t("palette.title"), _t("entry.need_document"))
        except Exception:
            pass
        return None

    shell.telemetry("AssistantOpen", _open_attributes(shell, model, app))
    shell.log(f"[palette] ouverture demandée app={app}")

    try:
        from ..ui.palette import open_or_focus
        palette = open_or_focus(job.ctx, shell, app)
        shell.log("[palette] ouverte")
        return palette
    except Exception:
        import traceback
        shell.log("[palette] ÉCHEC d'ouverture :\n" + traceback.format_exc())
        return None


def eloignement_switch(shell):
    """Vrai si Éloignement est allumé, sans attendre le Device Management.

    Le MainJob d'une action vient d'être créé : tant que sa configuration
    n'est pas arrivée, il ne sait rien. Le processus, lui, tient la réponse
    du DM depuis le démarrage : c'est elle qui a posé le menu que l'agent
    vient d'utiliser."""
    from ..ui.eloignement import known_switch
    state = known_switch()
    if state is None:
        state = shell.feature_state("eloignement")
    return state is True


def open_eloignement(job, model, action="Eloignement"):
    """Commandes « Éloignement… » (barre d'outils, menu Éloignement)."""
    shell = MainJobShell(job)
    if not eloignement_switch(shell):
        shell.log("[eloignement] commande ignorée : interrupteur éteint")
        return None
    try:
        from ..ui.eloignement import open_eloignement as _open
        return _open(shell, model, action)
    except Exception:
        import traceback
        shell.log("[eloignement] ÉCHEC :\n" + traceback.format_exc())
        return None


def synchronize_astro(job, model):
    """Commande « Synchroniser avec Astro » (menu MIrAI de Calc) : ouvre le volet."""
    from . import astro_synchro
    shell = MainJobShell(job)
    refusal = astro_synchro.refusal(shell, model)
    if refusal is None:
        try:
            from ..ui.astro import open_panel
            open_panel(shell, model)
        except Exception as exc:
            shell.log(f"[astro] volet non ouvert : {type(exc).__name__}")
            job._show_message(_t("astro.title"), _t("astro.panel_failed"))
    elif refusal:
        job._show_message(_t("astro.title"), refusal)
    return None


def run_command(job, action, model):
    """Commandes du moteur que la coquille route par leur nom."""
    if action == "AstroSynchro":
        return synchronize_astro(job, model)
    return open_eloignement(job, model, action)


def on_document_event(job, args):
    """Événements de document (onLoad, onNew…) : ce que chaque fonction à
    interrupteur fait à l'ouverture d'un document."""
    shell = MainJobShell(job)
    try:
        from . import astro_synchro
        astro_synchro.sync_menu(shell)
        from ..ui import astro_deck
        astro_deck.sync(shell, shell.feature_state(astro_synchro.FEATURE))
    except Exception as exc:
        shell.log(f"[astro] menu : {type(exc).__name__}")
    return eloignement_on_load(job, args)


def _job_model(args):
    """Le document d'un événement de job (`Environment` → `Model`), ou None."""
    for item in args or ():
        if getattr(item, "Name", "") != "Environment":
            continue
        for env in getattr(item, "Value", None) or ():
            if getattr(env, "Name", "") == "Model":
                return env.Value
    return None


def eloignement_on_load(job, args):
    """Événements de job (démarrage, onLoad, onNew) : les documents du
    processus sont écoutés, puis le document de l'événement est traité."""
    shell = MainJobShell(job)
    _watch_documents(shell)
    return eloignement_document_opened(shell, _job_model(args))


def _watch_documents(shell):
    try:
        from ..ui.eloignement import watch_documents
        watch_documents(shell, lambda model: eloignement_document_opened(shell, model))
    except Exception as exc:
        shell.log(f"[eloignement] écoute des documents impossible : {exc}")


def eloignement_document_opened(shell, model):
    """Document ouvert ou créé : barre d'outils, menu et suivi d'un document lié.

    Pas encore de réponse du DM (démarrage) : l'écouteur d'enregistrement est
    posé quand même sur un document DÉJÀ lié, pour qu'un Ctrl+S ne parte pas
    sans être mis en file. Interrupteur éteint : seule la barre d'outils créée
    du temps où il était allumé est retirée."""
    state = shell.feature_state("eloignement")
    if model is None or state is None and not _linked(model):
        return False
    if state is False and not shell.get_config("eloignement_toolbar", False):
        return False
    try:
        if state is None:
            from .eloignement.session import get_session
            session = get_session(shell)
            session.attach(model)
            session.kick()
            return True
        from ..ui.eloignement import document_event
        return document_event(shell, model, state)
    except Exception as exc:
        shell.log(f"[eloignement] suivi du document impossible : {exc}")
        return False


def _linked(model):
    from .eloignement import link
    try:
        return link.read_link(model) is not None
    except Exception:
        return False

"""AssistantOpen enrichi : état de la sélection + verdict de capacités.

Le verdict mesuré (menu « Tester le modèle ») décide du chemin d'exécution du
prompt libre Writer — et son défaut prudent est NON : sur un poste jamais
sondé, le mode agentique est inaccessible. Sans `caps.measured` à l'ouverture,
impossible de savoir quelle part du parc travaille en mode dégradé faute
d'avoir lancé la sonde une seule fois.
"""

from src.mirai.core import capabilities, entry
from src.mirai.core.entry import _open_attributes
from src.mirai.i18n import t
from tests.stubs.fake_shell import FakeShell


class _Selection:
    def __init__(self, text):
        self._text = text

    def getByIndex(self, _index):
        return self

    def getString(self):
        return self._text


class _WriterModel:
    def __init__(self, selection_text=""):
        self.Text = object()

        class _Controller:
            def getSelection(_self):
                return _Selection(selection_text)

        self.CurrentController = _Controller()


class _BrokenModel:
    Text = object()

    @property
    def CurrentController(self):
        raise RuntimeError("contrôleur indisponible")


def test_an_active_selection_is_reported():
    attrs = _open_attributes(FakeShell(), _WriterModel("du texte"), "writer")
    assert attrs["assistant.app"] == "writer"
    assert attrs["selection.active"] is True


def test_an_empty_selection_is_reported():
    attrs = _open_attributes(FakeShell(), _WriterModel(""), "writer")
    assert attrs["selection.active"] is False


def test_an_unprobed_model_is_visible():
    attrs = _open_attributes(FakeShell(), _WriterModel(), "writer")
    assert attrs["caps.measured"] is False
    assert attrs["caps.agentic"] is False


def test_the_cached_verdict_is_reported():
    shell = FakeShell(config={"llm_base_urls": "http://relay",
                              "llm_default_models": "llama3.2"})
    capabilities.save_cached(
        shell, "http://relay", "llama3.2",
        capabilities.Capabilities(model="llama3.2", accepts_tools=True,
                                  calls_tool=True, chains=True))
    attrs = _open_attributes(shell, _WriterModel(), "writer")
    assert attrs["caps.measured"] is True
    assert attrs["caps.agentic"] is True


def test_a_measured_non_agentic_model_is_distinct_from_an_unprobed_one():
    """C'est LA distinction actionnable : « sonde jamais lancée » se corrige
    par un geste utilisateur, « modèle incapable » par un autre modèle."""
    shell = FakeShell(config={"llm_base_urls": "http://relay",
                              "llm_default_models": "mistral"})
    capabilities.save_cached(
        shell, "http://relay", "mistral",
        capabilities.Capabilities(model="mistral", accepts_tools=True,
                                  calls_tool=False, chains=False))
    attrs = _open_attributes(shell, _WriterModel(), "writer")
    assert attrs["caps.measured"] is True
    assert attrs["caps.agentic"] is False


def test_open_attributes_never_raise():
    attrs = _open_attributes(FakeShell(), _BrokenModel(), "writer")
    assert attrs["selection.active"] is False


def test_calc_has_no_meaningful_text_selection():
    attrs = _open_attributes(FakeShell(), object(), "calc")
    assert attrs["selection.active"] is False


def _opened_from_menu(monkeypatch, shell, model):
    monkeypatch.setattr(entry, "MainJobShell", lambda _job: shell)
    return entry.open_palette(object(), model)


def test_the_palette_opens_on_the_libreoffice_context_of_the_shell(
        palette_module, monkeypatch, tmp_path):
    shell = FakeShell(config_dir=str(tmp_path))

    palette = _opened_from_menu(monkeypatch, shell, _WriterModel())

    assert palette.uno_ctx is shell.uno_ctx


def test_without_a_document_the_assistant_asks_for_one(monkeypatch):
    shell = FakeShell()

    assert _opened_from_menu(monkeypatch, shell, object()) is None
    assert shell.message_boxes == [(t("palette.title"), t("entry.need_document"))]


def _announcement(identifier):
    return {"id": identifier, "title": f"Annonce {identifier}", "body": "Maintenance samedi."}


def _reader(monkeypatch, shell, *read, palette_module=None):
    """Le dialogue des communications, tenu par un lecteur qui en lit `read` ;
    rend ce que le dialogue a reçu, avec l'état de l'écran à son ouverture."""
    from src.mirai.ui import communications as dialog_module
    opened = []

    def show(_shell, communications):
        opened.append({"communications": [item["id"] for item in communications],
                       "boxes": list(shell.message_boxes),
                       "palette": palette_module and palette_module._open_palette[0]})
        return list(read)

    monkeypatch.setattr(dialog_module, "show", show)
    return opened


def test_what_the_device_management_has_to_say_comes_before_the_palette(
        palette_module, monkeypatch, tmp_path):
    """La palette s'ouvre à la fermeture du dialogue, et ce que l'utilisateur
    y a lu est acquitté."""
    shell = FakeShell(config_dir=str(tmp_path))
    shell.waiting_communications = [_announcement(4), _announcement(7)]
    opened = _reader(monkeypatch, shell, 4, palette_module=palette_module)

    palette = _opened_from_menu(monkeypatch, shell, _WriterModel())

    assert opened == [{"communications": [4, 7], "boxes": [], "palette": None}]
    assert palette is palette_module._open_palette[0] is not None
    assert shell.acknowledged == [4]


def test_with_nothing_to_say_the_palette_opens_without_a_dialog(
        palette_module, monkeypatch, tmp_path):
    shell = FakeShell(config_dir=str(tmp_path))
    opened = _reader(monkeypatch, shell)

    assert _opened_from_menu(monkeypatch, shell, _WriterModel()) is not None
    assert opened == []


def test_communications_are_shown_even_when_the_assistant_is_switched_off(monkeypatch):
    """Elles valent pour tout le poste : le dialogue passe avant le refus."""
    shell = FakeShell()
    shell.switched_off = {"writer_assistant"}
    shell.waiting_communications = [_announcement(4)]
    opened = _reader(monkeypatch, shell, 4)

    assert _opened_from_menu(monkeypatch, shell, _WriterModel()) is None

    assert opened == [{"communications": [4], "boxes": [], "palette": None}]
    assert shell.message_boxes == [(t("palette.title"), t("msg.feature_disabled"))]
    assert shell.acknowledged == [4]


def test_without_a_document_no_communication_is_shown(monkeypatch):
    shell = FakeShell()
    shell.waiting_communications = [_announcement(4)]
    opened = _reader(monkeypatch, shell, 4)

    _opened_from_menu(monkeypatch, shell, object())

    assert opened == []
    assert shell.acknowledged == []


def test_communications_leave_nothing_in_telemetry_nor_in_the_log(
        palette_module, monkeypatch, tmp_path):
    shell = FakeShell(config_dir=str(tmp_path))
    shell.waiting_communications = [_announcement(4)]
    _reader(monkeypatch, shell, 4)

    _opened_from_menu(monkeypatch, shell, _WriterModel())

    assert [span for span, _attributes in shell.telemetry_events] == ["AssistantOpen"]
    written = repr(shell.telemetry_events) + repr(shell.logs)
    assert "Annonce" not in written and "Maintenance" not in written


def test_a_dialog_that_cannot_be_shown_does_not_keep_the_palette_closed(
        palette_module, monkeypatch, tmp_path):
    """Rien n'est acquitté : les communications reviennent à l'ouverture suivante."""
    from src.mirai.ui import communications as dialog_module
    shell = FakeShell(config_dir=str(tmp_path))
    shell.waiting_communications = [_announcement(4)]

    def broken(_shell, _communications):
        raise RuntimeError("toolkit indisponible")

    monkeypatch.setattr(dialog_module, "show", broken)

    assert _opened_from_menu(monkeypatch, shell, _WriterModel()) is not None
    assert shell.acknowledged == []

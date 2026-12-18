"""Faux objets pour les tests Éloignement : propriétés personnalisées d'un
document, document Writer minimal, relais HTTP scripté et façade."""

import json
import os
import re
import tempfile
import threading
from types import SimpleNamespace


class FakeUserProperties:
    """`DocumentProperties.UserDefinedProperties` à état réel."""

    def __init__(self, values=None):
        self.values = dict(values or {})
        self.attributes = {}

    def getPropertySetInfo(self):
        props = self

        class _Info:
            def hasPropertyByName(self, name):
                return name in props.values

        return _Info()

    def getPropertyValue(self, name):
        return self.values[name]

    def setPropertyValue(self, name, value):
        if name not in self.values:
            raise KeyError(name)
        self.values[name] = value

    def addProperty(self, name, attributes, value):
        if name in self.values:
            raise ValueError("PropertyExistException")
        self.values[name] = value
        self.attributes[name] = attributes

    def removeProperty(self, name):
        del self.values[name]


class FakeDocumentProperties:
    def __init__(self, user=None):
        self.user = user or FakeUserProperties()
        self.Title = ""

    def getUserDefinedProperties(self):
        return self.user


class FakeLinkedDoc:
    """Document Writer réduit à ce que la session Éloignement touche :
    propriétés, emplacement, état modifié, enregistrement, écouteurs."""

    def __init__(self, location="", text="", user_values=None):
        self.props = FakeDocumentProperties(FakeUserProperties(user_values))
        self.location = location
        self.text = text
        self.modified = False
        self.stored = 0
        self.listeners = []
        self.copies = []

    def getDocumentProperties(self):
        return self.props

    def getLocation(self):
        return self.location

    def isModified(self):
        return self.modified

    def store(self):
        self.stored += 1
        self.modified = False
        if self.location.startswith("file://"):
            path = self.location[len("file://"):]
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"text": self.text, "props": self.props.user.values}, fh)

    def storeToURL(self, url, _args):
        """Copie : le fichier emporte les propriétés, le document ne change pas."""
        self.copies.append((url, dict(self.props.user.values)))

    def addDocumentEventListener(self, listener):
        self.listeners.append(listener)

    def removeDocumentEventListener(self, listener):
        self.listeners.remove(listener)

    def getBookmarks(self):
        raise AttributeError("pas de signets dans ce faux document")


class _FakeRange:
    """Plage trouvée par une recherche : elle suit le texte quand une plage
    placée avant elle est réécrite."""

    def __init__(self, doc, start, end):
        self.doc, self.start, self.end = doc, start, end

    def getString(self):
        return self.doc.text[self.start:self.end]

    def setString(self, value):
        doc, shift = self.doc, len(value) - (self.end - self.start)
        doc.text = doc.text[:self.start] + value + doc.text[self.end:]
        for other in doc.ranges:
            if other is not self and other.start >= self.end:
                other.start += shift
                other.end += shift
        self.end += shift


class FakePlaceholderField:
    """Champ « espace réservé » (`text:placeholder`) de Writer."""

    def __init__(self, placeholder):
        self.PlaceHolder = placeholder

    def supportsService(self, name):
        return name == "com.sun.star.text.TextField.JumpEdit"

    def getAnchor(self):
        return self


class FakeWriterDoc(FakeLinkedDoc):
    """Document dont le texte se cherche comme dans Writer : `findAll` et
    `findFirst` parcourent `text` (corps, en-têtes et pieds confondus, comme
    le fait Writer), jamais le contenu des champs."""

    def __init__(self, text="", fields=(), **kwargs):
        super().__init__(text=text, **kwargs)
        self.fields = [FakePlaceholderField(p) for p in fields]
        self.ranges = []
        self.selected = []
        self.undo = SimpleNamespace(enterUndoContext=lambda _label: None,
                                    leaveUndoContext=lambda: None)

    def getTextFields(self):
        fields = list(self.fields)
        return SimpleNamespace(createEnumeration=lambda: SimpleNamespace(
            hasMoreElements=lambda: bool(fields), nextElement=lambda: fields.pop(0)))

    def getText(self):
        return SimpleNamespace(compareRegionStarts=lambda _a, _b: 0)

    def createSearchDescriptor(self):
        return SimpleNamespace(SearchString="", SearchRegularExpression=False,
                               SearchCaseSensitive=False)

    def _find(self, descriptor):
        pattern = descriptor.SearchString
        if descriptor.SearchRegularExpression:
            pattern = pattern.replace(r"\p{L}\p{N}_", r"\w")     # ICU → `re`
        else:
            pattern = re.escape(pattern)
        self.ranges = [_FakeRange(self, m.start(), m.end())
                       for m in re.finditer(pattern, self.text)]
        return self.ranges

    def findAll(self, descriptor):
        found = self._find(descriptor)
        return SimpleNamespace(getCount=lambda: len(found), getByIndex=lambda i: found[i])

    def findFirst(self, descriptor):
        found = self._find(descriptor)
        return found[0] if found else None

    def getCurrentController(self):
        return SimpleNamespace(select=self.selected.append)

    def getUndoManager(self):
        return self.undo


class ScriptedRelay:
    """`send(method, path, body, headers, timeout)` qui rejoue des réponses."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, path, body, headers, timeout):
        self.calls.append({"method": method, "path": path, "body": body,
                           "headers": dict(headers or {}), "timeout": timeout})
        if not self.responses:
            raise AssertionError(f"appel inattendu : {method} {path}")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        status, headers, body = response
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode("utf-8")
        return status, headers or {}, body or b""


class FakeEloignementShell:
    """Façade minimale pour la session : dossier de données, interrupteur,
    relais scripté, journal."""

    def __init__(self, relay=None, enabled=True, data_dir=None):
        self.relay = relay or ScriptedRelay()
        self.enabled = enabled
        self.directory = data_dir or tempfile.mkdtemp(prefix="mirai-elo-")
        self.uno_ctx = None
        self.logs = []
        self.config = {}
        self.session = "connected"     # état de la session SSO de l'agent
        self.sign_in_answer = "jeton"   # ce que rend une connexion proposée
        self.sign_ins = 0
        self.renewal_answer = "jeton"   # ce que rend un renouvellement
        self.renewals = []              # thread de chaque renouvellement
        self.config_waits = []          # (objet, thread) de chaque attente

    def renew_session(self):
        self.renewals.append(threading.current_thread().name)
        if self.renewal_answer:
            self.session = "connected"
        return self.renewal_answer

    def wait_for_config(self, purpose):
        self.config_waits.append((purpose, threading.current_thread().name))

    def session_state(self):
        return self.session

    def sign_in(self):
        self.sign_ins += 1
        if self.sign_in_answer:
            self.session = "connected"
        return self.sign_in_answer

    def data_dir(self):
        return self.directory

    def feature_enabled(self, name):
        return self.enabled and name == "eloignement"

    def feature_state(self, name):
        return self.feature_enabled(name)

    def tools_request(self, method, path, body=None, headers=None, timeout=20):
        return self.relay(method, path, body, headers, timeout)

    def log(self, message):
        self.logs.append(message)

    def telemetry(self, *_args, **_kwargs):
        pass

    def get_config(self, key, default=None):
        return self.config.get(key, default)

    def set_config(self, key, value):
        self.config[key] = value


def saved_file(directory, name="acte.odt", content=b"PK-odt"):
    path = os.path.join(directory, name)
    with open(path, "wb") as fh:
        fh.write(content)
    return path

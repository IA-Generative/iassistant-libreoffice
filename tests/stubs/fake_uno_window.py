"""Une fenêtre LibreOffice sans LibreOffice : ce qu'elle dessine, et ce qu'en font une
souris, un clavier et un lecteur d'écran.

`FakeOffice().ctx` tient lieu de contexte UNO. La fenêtre ouverte est `office.dialog` ;
`office.user` joue l'utilisateur pendant son `execute()`.
"""

from types import SimpleNamespace

from tests.stubs.fake_async_callback import FakeAsyncCallback

TAB, NOT_THE_KEYBOARD = 17, 0
_CANCEL = 2


class _Graphics:
    """Un XGraphics qui retient ce qu'on dessine, en pixels de l'écran."""

    def __init__(self):
        self.drawn = []
        self._fill = self._text = self._font = None

    def setFillColor(self, colour):
        self._fill = colour

    def setLineColor(self, _colour):
        pass

    def setTextColor(self, colour):
        self._text = colour

    def selectFont(self, font):
        self._font = font

    def getFontMetric(self):
        return SimpleNamespace(Ascent=round(self._font.Height * 0.9),
                               Descent=round(self._font.Height * 0.2))

    def drawRect(self, x, y, width, height):
        self.drawn.append(SimpleNamespace(
            what="rect", x=x, y=y, width=width, height=height, colour=self._fill))

    def drawText(self, x, y, text):
        self.drawn.append(SimpleNamespace(
            what="text", x=x, y=y, text=text, colour=self._text, family=self._font.Name,
            size=self._font.Height, weight=self._font.Weight))

    def drawImage(self, x, y, width, height, _style, graphic):
        self.drawn.append(SimpleNamespace(
            what="image", x=x, y=y, width=width, height=height, svg=graphic))


class _Drawing:
    """La fenêtre fille peinte par-dessus un contrôle."""

    def __init__(self, control):
        self.control, self.painters, self.mice = control, [], []
        self.size = (0, 0)

    def setBackground(self, _colour):
        pass

    def setVisible(self, _visible):
        pass

    def setPosSize(self, _x, _y, width, height, _flags):
        self.size = (width, height)

    def getPosSize(self):
        return SimpleNamespace(Width=self.size[0], Height=self.size[1])

    def addPaintListener(self, listener):
        self.painters.append(listener)

    def addMouseListener(self, listener):
        self.mice.append(listener)

    def invalidate(self, _style):
        pass

    def createGraphics(self):
        self.graphics = _Graphics()
        return self.graphics

    def content(self):
        """Ce que peindrait LibreOffice maintenant."""
        for painter in self.painters:
            painter.windowPaint(None)
        return self.graphics.drawn

    def mouse(self, event, x=1, y=1, buttons=1, clicks=1):
        for listener in self.mice:
            getattr(listener, event)(
                SimpleNamespace(X=x, Y=y, Buttons=buttons, ClickCount=clicks))


class _Control:
    def __init__(self, name, model, dialog):
        self.name, self.model, self.dialog = name, model, dialog
        self.visible, self.drawing = True, None
        self.area = (0, 0, 0, 0)
        self.actions, self.focus_listeners = [], []

    def getModel(self):
        return self.model

    def getPeer(self):
        return self if self.dialog.opened else None

    def setPosSize(self, x, y, width, height, _flags):
        self.area = (x, y, width, height)

    def setVisible(self, visible):
        self.visible = visible

    def setFocus(self):
        self.dialog.focus_on(self, NOT_THE_KEYBOARD)

    def addActionListener(self, listener):
        self.actions.append(listener)

    def addFocusListener(self, listener):
        self.focus_listeners.append(listener)

    @property
    def usable(self):
        return self.visible and getattr(self.model, "Enabled", True)


class _DialogModel:
    def __init__(self):
        self.dialog = None

    def createInstance(self, service):
        kind = service.removeprefix("com.sun.star.awt.UnoControl").removesuffix("Model")
        return SimpleNamespace(kind=kind, Label="")

    def insertByName(self, name, model):
        self.dialog.controls[name] = _Control(name, model, self.dialog)


class _Dialog:
    def __init__(self, office):
        self.office, self.controls = office, {}
        self.title, self.position, self.size = "", (0, 0), (0, 0)
        self.opened = self.closed = self.disposed = False
        self.focused = None

    def setModel(self, model):
        model.dialog = self

    def setTitle(self, title):
        self.title = title

    def setVisible(self, _visible):
        pass

    def setPosSize(self, x, y, width, height, flags):
        if flags & 3:
            self.position = (x, y)
        if flags & 12:
            self.size = (width, height)

    def getControl(self, name):
        return self.controls.get(name)

    def createPeer(self, _toolkit, _parent):
        self.opened = True

    def getPeer(self):
        return self

    def focus_on(self, control, reason):
        before, self.focused = self.focused, control
        for listener in before.focus_listeners if before else ():
            listener.focusLost(SimpleNamespace(FocusFlags=reason))
        for listener in control.focus_listeners:
            listener.focusGained(SimpleNamespace(FocusFlags=reason))

    def execute(self):
        self.office.dialog = self
        self.office.user(self)
        self.closed = True
        return 0

    def endExecute(self):
        self.closed = True

    def dispose(self):
        assert not self.disposed
        self.disposed = True

    # Ce que fait l'utilisateur

    def shown(self, kind):
        return [control for control in self.controls.values()
                if control.visible and control.model.kind == kind]

    def button(self, label):
        """Le bouton qui porte `label`, ou None s'il n'est pas à l'écran."""
        return next((control for control in self.shown("Button")
                     if control.model.Label == label), None)

    def read(self):
        """Les textes et les boutons qu'annonce un lecteur d'écran."""
        return [(control.model.kind, control.model.Label)
                for control in self.controls.values() if control.visible and control.model.Label]

    def drawn(self, name=None):
        """Ce qui est dessiné dans le contrôle `name`, ou partout : les coordonnées
        sont alors celles de la fenêtre."""
        if name:
            return self.controls[name].drawing.content()
        found = []
        for control in self.controls.values():
            for item in control.drawing.content() if control.visible else ():
                item.x, item.y = item.x + control.area[0], item.y + control.area[1]
                found.append(item)
        return found

    def texts(self):
        return [item.text for item in self.drawn() if item.what == "text"]

    def click(self, label):
        """Un clic de souris sur le dessin du bouton `label`."""
        control = self.button(label)
        if control.usable:
            for event in ("mouseEntered", "mousePressed", "mouseReleased"):
                control.drawing.mouse(event)

    def double_click(self, label):
        """LibreOffice numérote les clics rapprochés au même endroit."""
        drawing = self.button(label).drawing
        for clicks in (1, 2):
            for event in ("mousePressed", "mouseReleased"):
                drawing.mouse(event, clicks=clicks)

    def press(self, label):
        """Espace ou Entrée sur le bouton `label`, une fois atteint par Tab."""
        control = self.button(label)
        if not control.usable:
            return
        self.focus_on(control, TAB)
        for listener in control.actions:
            listener.actionPerformed(SimpleNamespace(Source=control))
        if getattr(control.model, "PushButtonType", 0) == _CANCEL:
            self.closed = True

    def escape(self):
        """LibreOffice ferme alors un dialogue qui a un bouton d'annulation."""
        if any(getattr(control.model, "PushButtonType", 0) == _CANCEL
               for control in self.shown("Button")):
            self.closed = True

    def tab_order(self):
        buttons = [control for control in self.shown("Button")
                   if control.usable and getattr(control.model, "Tabstop", False)]
        return [control.model.Label
                for control in sorted(buttons, key=lambda control: control.model.TabIndex)]


class _Device:
    """L'écran : une lettre est large comme la moitié de sa hauteur."""

    def __init__(self, dpi, fonts):
        self._dpi, self._fonts = dpi, fonts

    def getInfo(self):
        return SimpleNamespace(PixelPerMeterX=self._dpi / 0.0254)

    def getFontDescriptors(self):
        return [SimpleNamespace(Name=name) for name in self._fonts]

    def getFont(self, font):
        return SimpleNamespace(getStringWidth=lambda text: round(len(text) * font.Height / 2))


class _Toolkit:
    def __init__(self, device):
        self._device = device

    def createScreenCompatibleDevice(self, _width, _height):
        return self._device

    def createWindow(self, descriptor):
        descriptor.Parent.drawing = _Drawing(descriptor.Parent)
        return descriptor.Parent.drawing


class FakeOffice:
    def __init__(self, dpi=96, fonts=("Arial",), user=lambda dialog: None, document_window=None):
        self.user, self.dialog = user, None
        self.loop = FakeAsyncCallback()
        self.toolkit = _Toolkit(_Device(dpi, fonts))
        # Sans fenêtre de document, il n'y a pas de cadre courant.
        frame = (None if document_window is None
                 else SimpleNamespace(getContainerWindow=lambda: document_window))
        self._services = {
            "com.sun.star.awt.Toolkit": lambda: self.toolkit,
            "com.sun.star.awt.AsyncCallback": lambda: self.loop,
            "com.sun.star.awt.UnoControlDialog": lambda: _Dialog(self),
            "com.sun.star.awt.UnoControlDialogModel": _DialogModel,
            "com.sun.star.frame.Desktop": lambda: SimpleNamespace(
                getCurrentFrame=lambda: frame, getCurrentComponent=lambda: None),
            "com.sun.star.graphic.GraphicProvider": lambda: SimpleNamespace(
                queryGraphic=lambda media: media[0].Value.decode()),
        }
        self.ctx = self

    def getServiceManager(self):
        return self

    def offers(self, name):
        return name in self._services

    def createInstanceWithContext(self, name, _ctx):
        return self._services[name]()

    def createInstanceWithArgumentsAndContext(self, name, arguments, _ctx):
        assert name == "com.sun.star.io.SequenceInputStream"
        return arguments[0]

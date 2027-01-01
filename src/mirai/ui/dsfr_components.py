"""Composants du DSFR dessinés dans un dialogue UNO.

LibreOffice ne sait pas afficher une feuille de style : les couleurs, les mesures et
les icônes sont celles de @gouvfr/dsfr 1.15.4 (licence Etalab 2.0), thème clair,
recopiées ici. Les mesures et les coordonnées sont en pixels CSS, 96 par pouce ;
`Page` les multiplie par la densité de l'écran.

Chaque composant est un vrai contrôle recouvert d'une fenêtre peinte : le clavier et
les lecteurs d'écran s'adressent au contrôle, la souris au dessin. Cette fenêtre est
la fille du contrôle, pas sa voisine : LibreOffice range une nouvelle venue sous les
voisines déjà là.
"""

from bisect import bisect_right
from typing import NamedTuple

import uno
import unohelper
from com.sun.star.awt import (
    FontDescriptor,
    Rectangle,
    WindowDescriptor,
    XActionListener,
    XFocusListener,
    XMouseListener,
    XPaintListener,
)
from com.sun.star.awt.WindowClass import SIMPLE
from com.sun.star.beans import PropertyValue

from . import dsfr

REGULAR, MEDIUM, BOLD = "regular", "medium", "bold"
_WEIGHTS = {REGULAR: 100.0, MEDIUM: 100.0, BOLD: 150.0}      # com.sun.star.awt.FontWeight


class Style(NamedTuple):
    size: int
    line: int
    weight: str
    colour: int


TITLE = Style(20, 28, BOLD, 0x161616)
BODY = Style(16, 24, REGULAR, 0x3A3A3A)
STRONG = Style(16, 24, BOLD, 0x3A3A3A)
MENTION = Style(16, 24, REGULAR, 0x666666)
SMALL_MENTION = Style(14, 24, REGULAR, 0x666666)
_MESSAGE = Style(12, 20, REGULAR, 0xCE0500)
_BADGE = Style(14, 24, BOLD, 0)
_BUTTON = Style(16, 24, MEDIUM, 0)

SUCCESS = ("M12 22C6.477 22 2 17.523 2 12S6.477 2 12 2s10 4.477 10 10-4.477 10-10 10zm-.997-6l7.07-"
           "7.071-1.414-1.414-5.656 5.657-2.829-2.829-1.414 1.414L11.003 16z")
WARNING = ("m12.866 3 9.526 16.5a1 1 0 0 1-.866 1.5H2.474a1 1 0 0 1-.866-1.5L11.134 3a1 1 0 0 1 "
           "1.732 0ZM11 16v2h2v-2h-2Zm0-7v5h2V9h-2Z")
ERROR = ("M17.5,2.5h-11L1,12l5.5,9.5h11L23,12L17.5,2.5z M16.2,14.8l-1.4,1.4L12,13.4l-2.8,2.8l-1.4-"
         "1.4l2.8-2.8L7.8,9.2l1.4-1.4l2.8,2.8l2.8-2.8l1.4,1.4L13.4,12L16.2,14.8z")
REFRESH = ("M5.46 4.43a10 10 0 0 1 14.73 13.3L17 12.01h3A8 8 0 0 0 6.46 6.23l-1-1.8zm13.08 15.14A10"
           " 10 0 0 1 3.8 6.27L7 11.99H4a8 8 0 0 0 13.54 5.77l1 1.8z")
_DISC = "M12 0a12 12 0 1 0 0 24 12 12 0 0 0 0-24z"


class _Level(NamedTuple):
    background: int
    colour: int
    icon: str


_LEVELS = {
    "success": _Level(0xB8FEC9, 0x18753C, SUCCESS),
    "info": _Level(0xE8EDFF, 0x0063CB, ""),
    "warning": _Level(0xFFE9E6, 0xB34000, WARNING),
    "error": _Level(0xFFE9E9, 0xCE0500, ERROR),
}


class _Kind(NamedTuple):
    """Un fond ou un contour à None n'est pas peint."""

    background: int | None
    hovered: int
    pressed: int
    disabled: int | None
    border: int | None
    disabled_border: int | None
    colour: int


_KINDS = {
    "primary": _Kind(0x000091, 0x1212FF, 0x2323FF, 0xE5E5E5, None, None, 0xF5F5FE),
    "secondary": _Kind(None, 0xF6F6F6, 0xEDEDED, None, 0x000091, 0xE5E5E5, 0x000091),
    "tertiary": _Kind(None, 0xF6F6F6, 0xEDEDED, None, 0xDDDDDD, 0xE5E5E5, 0x000091),
}
_DISABLED_TEXT = 0x929292
_RING = 0x0A76F6

_ICON = 16
LINE = 24
BUTTON_HEIGHT = 40
_BUTTON_PADDING = 16
# L'anneau de focus fait 2 pixels, à 2 pixels du bouton : il tient dans sa fenêtre.
_RING_WIDTH, _RING_ROOM = 2, 4
_RADIUS = 4

_FOCUS_BY_TAB = 1               # com.sun.star.awt.FocusChangeReason.TAB
_LEFT_BUTTON = 1                # com.sun.star.awt.MouseButton.LEFT
_CANCEL = 2                     # com.sun.star.awt.PushButtonType.CANCEL
_SIZE = 12                      # com.sun.star.awt.PosSize.SIZE


class Page:
    """Un dialogue blanc et ses composants. Ils se créent avant `open`, qui leur donne
    une fenêtre, et se montrent après."""

    def __init__(self, uno_ctx, toolkit, title, width):
        self.dialog, self.model = dsfr.make_dialog(uno_ctx, title, width, width)
        self.model.Sizeable = False
        self.width = width
        self._uno_ctx, self._toolkit = uno_ctx, toolkit
        self._device = toolkit.createScreenCompatibleDevice(0, 0)
        # Un entier de points par pouce : LibreOffice arrondit les pixels par mètre.
        self._scale = round(self._device.getInfo().PixelPerMeterX * 0.0254) / 96
        fonts = {font.Name for font in self._device.getFontDescriptors()}
        self._family = "Marianne" if "Marianne" in fonts else "Arial"
        medium = f"{self._family} Medium"
        self._medium = medium if medium in fonts else self._family
        self._components, self._icons = [], {}

    def text(self, name, style, lines=0):
        return Text(self, name, style, lines)

    def badge(self, name):
        return Badge(self, name)

    def message(self, name):
        return Message(self, name)

    def button(self, name, press, icon=""):
        return Button(self, name, press, icon)

    def open(self, parent):
        self.dialog.createPeer(self._toolkit, parent)
        for component in self._components:
            component.open(self._toolkit)

    def resize(self, height):
        self.dialog.setPosSize(0, 0, self.px(self.width), self.px(height), _SIZE)

    def add(self, component):
        self._components.append(component)
        return len(self._components)

    def px(self, length):
        return int(length * self._scale + 0.5)

    def thin(self):
        """Un pixel CSS : un navigateur l'arrondit vers le bas."""
        return max(1, int(self._scale))

    def font(self, style):
        font = FontDescriptor()
        font.Name = self._medium if style.weight == MEDIUM else self._family
        font.Height = self.px(style.size)
        font.Weight = _WEIGHTS[style.weight]
        return font

    def measure(self, text, style):
        return self._device.getFont(self.font(style)).getStringWidth(text) / self._scale

    def wrap(self, text, style, width, lines=0):
        """`text` en lignes de `width` au plus ; la dernière des `lines` est coupée."""
        words, wrapped = text.split(), []
        while words:
            if len(wrapped) + 1 == lines:
                return [*wrapped, self._cut(" ".join(words), style, width)]
            count = 1
            while (count < len(words)
                   and self.measure(" ".join(words[:count + 1]), style) <= width):
                count += 1
            wrapped.append(self._cut(" ".join(words[:count]), style, width))
            words = words[count:]
        return wrapped

    def _cut(self, text, style, width):
        if self.measure(text, style) <= width:
            return text
        kept = bisect_right(range(1, len(text) + 1), width,
                            key=lambda count: self.measure(text[:count] + "…", style))
        return text[:kept].rstrip() + "…"

    def icon(self, path, size, colour):
        """Dessinée à la taille affichée : LibreOffice en fait une image."""
        key = path, size, colour
        if key not in self._icons:
            svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="{size}" '
                   f'height="{size}"><path fill="#{colour:06x}" d="{path}"/></svg>')
            services = self._uno_ctx.getServiceManager()
            media = PropertyValue()
            media.Name = "InputStream"
            media.Value = services.createInstanceWithArgumentsAndContext(
                "com.sun.star.io.SequenceInputStream", (uno.ByteSequence(svg.encode()),),
                self._uno_ctx)
            self._icons[key] = services.createInstanceWithContext(
                "com.sun.star.graphic.GraphicProvider", self._uno_ctx).queryGraphic((media,))
        return self._icons[key]


class _Brush:
    """Peint en pixels CSS dans la fenêtre d'un composant."""

    def __init__(self, page, graphics):
        self._page, self._graphics = page, graphics

    def rect(self, x, y, width, height, colour):
        px = self._page.px
        self._fill(px(x), px(y), px(x + width) - px(x), px(y + height) - px(y), colour)

    def frame(self, x, y, width, height, thickness, colour):
        """Un contour intérieur de `thickness` pixels de l'écran."""
        px = self._page.px
        left, top = px(x), px(y)
        width, height = px(x + width) - left, px(y + height) - top
        self._fill(left, top, width, thickness, colour)
        self._fill(left, top + height - thickness, width, thickness, colour)
        self._fill(left, top, thickness, height, colour)
        self._fill(left + width - thickness, top, thickness, height, colour)

    def icon(self, path, x, y, size, colour):
        px = self._page.px
        self._graphics.drawImage(px(x), px(y), px(size), px(size), 0,
                                 self._page.icon(path, px(size), colour))

    def text(self, text, x, y, style, colour):
        """Une ligne, centrée dans sa hauteur de ligne."""
        px = self._page.px
        self._graphics.selectFont(self._page.font(style))
        self._graphics.setTextColor(colour)
        metric = self._graphics.getFontMetric()
        above = (px(style.line) - metric.Ascent - metric.Descent) // 2
        self._graphics.drawText(px(x), px(y) + above, text)

    def _fill(self, x, y, width, height, colour):
        self._graphics.setLineColor(colour)
        self._graphics.setFillColor(colour)
        self._graphics.drawRect(x, y, width, height)


class _Painter(unohelper.Base, XPaintListener):
    def __init__(self, page, window, paint):
        self._page, self._window, self._paint = page, window, paint

    def windowPaint(self, _event):
        self._paint(_Brush(self._page, self._window.createGraphics()))

    def disposing(self, _event):
        pass


class _Component:
    """Un contrôle, recouvert du dessin que fait `_paint`."""

    def __init__(self, page, name, kind, **properties):
        self._page, self._window, self._painter = page, None, None
        self._control, self._model = dsfr.add_control(
            page.dialog, page.model, name, kind, 0, 0, 1, 1, properties)
        self._rank = page.add(self)

    def open(self, toolkit):
        descriptor = WindowDescriptor()
        descriptor.Type = SIMPLE
        descriptor.WindowServiceName = "window"
        descriptor.Parent = self._control.getPeer()
        descriptor.ParentIndex = -1
        descriptor.Bounds = Rectangle(0, 0, 1, 1)
        descriptor.WindowAttributes = 1         # com.sun.star.awt.WindowAttribute.SHOW
        self._window = toolkit.createWindow(descriptor)
        self._window.setBackground(dsfr.TOKENS["bg"])
        # Gardé ici : UNO ne retient pas les listeners Python.
        self._painter = _Painter(self._page, self._window, self._paint)
        self._window.addPaintListener(self._painter)
        self.hide()

    def hide(self):
        self._control.setVisible(False)

    def _place(self, x, y, width, height):
        px = self._page.px
        size = px(x + width) - px(x), px(y + height) - px(y)
        self._control.setPosSize(px(x), px(y), *size, dsfr.POSSIZE)
        self._window.setPosSize(0, 0, *size, dsfr.POSSIZE)
        self._control.setVisible(True)
        self._repaint()

    def _repaint(self):
        if self._window is not None:
            self._window.invalidate(0)

    def _paint(self, brush):
        raise NotImplementedError


class Text(_Component):
    """Un texte, sur `lines` lignes au plus à l'écran (sans limite si 0) ; un lecteur
    d'écran le lit en entier."""

    _INDENT = 0

    def __init__(self, page, name, style, lines=0):
        super().__init__(page, name, "FixedText")
        self._style, self._limit, self._lines = style, lines, []

    def show(self, text, x, y, width, style=None):
        """Rend la hauteur occupée."""
        self._style = style or self._style
        self._model.Label = text
        self._lines = self._page.wrap(text, self._style, width - self._INDENT, self._limit)
        height = len(self._lines) * self._style.line
        if self._lines:
            self._place(x, y, width, height)
        else:
            self.hide()
        return height

    def _paint(self, brush):
        for rank, line in enumerate(self._lines):
            brush.text(line, self._INDENT, rank * self._style.line, self._style,
                       self._style.colour)


class Message(Text):
    """Le message d'erreur du DSFR : une icône, puis le texte."""

    _INDENT = _ICON + 4

    def __init__(self, page, name):
        super().__init__(page, name, _MESSAGE)

    def _paint(self, brush):
        brush.icon(ERROR, 0, 2, _ICON, self._style.colour)
        super()._paint(brush)


class Badge(_Component):
    _PADDING = 8

    def __init__(self, page, name):
        super().__init__(page, name, "FixedText")
        self._text, self._level, self._width = "", _LEVELS["info"], 0

    def show(self, text, level, x, y):
        """Rend la hauteur occupée."""
        self._model.Label = text
        self._text, self._level = text.upper(), _LEVELS[level]
        self._width = (self._text_start() + round(self._page.measure(self._text, _BADGE))
                       + self._PADDING)
        self._place(x, y, self._width, LINE)
        return LINE

    def _text_start(self):
        # L'icône déborde de 2 pixels dans la marge, et 4 la séparent du texte.
        return self._PADDING + (_ICON + 2 if self._level.icon else 0)

    def _paint(self, brush):
        background, colour, icon = self._level
        across, corner = self._width - 2 * _RADIUS, 2 * _RADIUS
        brush.rect(_RADIUS, 0, across, LINE, background)
        brush.rect(0, _RADIUS, self._width, LINE - corner, background)
        for y in (0, LINE - corner):
            for x in (0, self._width - corner):
                brush.icon(_DISC, x, y, corner, background)
        if icon:
            brush.icon(icon, self._PADDING - 2, (LINE - _ICON) // 2, _ICON, colour)
        brush.text(self._text, self._text_start(), 0, _BADGE, colour)


class Button(_Component):
    """Sans `press`, le bouton ferme le dialogue, comme la touche Échap."""

    def __init__(self, page, name, press, icon=""):
        closing = {} if press else {"PushButtonType": _CANCEL}
        super().__init__(page, name, "Button", Tabstop=True, **closing)
        self._model.TabIndex = self._rank
        self._press = press or page.dialog.endExecute
        self._icon, self._label, self._kind = icon, "", _KINDS["primary"]
        self._hovered = self._pressed = False
        self.focused = self.ringed = False
        self._enabled = True
        self._gestures = _Gestures(self)
        if press:
            self._control.addActionListener(self._gestures)
        self._control.addFocusListener(self._gestures)

    def open(self, toolkit):
        super().open(toolkit)
        self._window.addMouseListener(self._gestures)

    def width(self, label):
        return self._text_start() + round(self._page.measure(label, _BUTTON)) + _BUTTON_PADDING

    def show(self, label, kind, x, y):
        self._label, self._kind = label, _KINDS[kind]
        self._model.Label = label
        self._place(x - _RING_ROOM, y - _RING_ROOM, self.width(label) + 2 * _RING_ROOM,
                    BUTTON_HEIGHT + 2 * _RING_ROOM)

    def hide(self):
        # Rien ne dira que la souris quitte un bouton qui disparaît sous elle.
        self._hovered = self._pressed = False
        super().hide()

    def enable(self, enabled):
        self._model.Enabled = self._enabled = enabled
        if not enabled:
            self._hovered = self._pressed = False
        self._repaint()

    def focus(self, ringed=False):
        self._control.setFocus()
        if ringed:
            self.take_focus(True, ringed)

    def press(self):
        self._press()

    def hover(self, hovered):
        self._hovered, self._pressed = hovered, False
        self._repaint()

    def hold(self, held):
        self._pressed = held
        self._repaint()

    @property
    def held(self):
        return self._pressed

    def take_focus(self, focused, ringed):
        self.focused, self.ringed = focused, ringed
        self._repaint()

    def contains(self, x, y):
        size = self._window.getPosSize()
        return 0 <= x < size.Width and 0 <= y < size.Height

    def _text_start(self):
        return _BUTTON_PADDING + (_ICON + 6 if self._icon else 0)

    def _look(self):
        """(fond, contour, couleur du texte)."""
        kind = self._kind
        if not self._enabled:
            return kind.disabled, kind.disabled_border, _DISABLED_TEXT
        background = (kind.pressed if self._pressed
                      else kind.hovered if self._hovered else kind.background)
        return background, kind.border, kind.colour

    def _paint(self, brush):
        background, border, colour = self._look()
        left = top = _RING_ROOM
        width = self.width(self._label)
        if background is not None:
            brush.rect(left, top, width, BUTTON_HEIGHT, background)
        if border is not None:
            brush.frame(left, top, width, BUTTON_HEIGHT, self._page.thin(), border)
        if self.ringed:
            brush.frame(0, 0, width + 2 * _RING_ROOM, BUTTON_HEIGHT + 2 * _RING_ROOM,
                        self._page.px(_RING_WIDTH), _RING)
        if self._icon:
            brush.icon(self._icon, left + _BUTTON_PADDING - 2,
                       top + (BUTTON_HEIGHT - _ICON) // 2, _ICON, colour)
        brush.text(self._label, left + self._text_start(), top + (BUTTON_HEIGHT - LINE) // 2,
                   _BUTTON, colour)


class _Gestures(unohelper.Base, XActionListener, XFocusListener, XMouseListener):
    """La souris sur le dessin d'un bouton, le clavier et le focus sur son contrôle."""

    def __init__(self, button):
        self._button = button

    def actionPerformed(self, _event):
        self._button.press()

    def focusGained(self, event):
        # Comme :focus-visible dans un navigateur : ni la souris ni le programme ne
        # font apparaître l'anneau.
        self._button.take_focus(True, bool(event.FocusFlags & _FOCUS_BY_TAB))

    def focusLost(self, _event):
        self._button.take_focus(False, False)

    def mouseEntered(self, _event):
        self._button.hover(True)

    def mouseExited(self, _event):
        self._button.hover(False)

    def mousePressed(self, event):
        # Le second clic d'un double-clic tomberait sur un bouton qui vient peut-être de
        # changer de rôle.
        if event.Buttons == _LEFT_BUTTON and event.ClickCount == 1:
            self._button.hold(True)
            self._button.focus()

    def mouseReleased(self, event):
        held = self._button.held
        self._button.hold(False)
        if held and self._button.contains(event.X, event.Y):
            self._button.press()

    def disposing(self, _event):
        pass

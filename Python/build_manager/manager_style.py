# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Calm application look: surfaces and hairlines instead of nested frames.

The rules follow the Logistics/commonUtils surface conventions so both tools
read alike. Every colour is a palette role, so light, dark and accent changes
repaint without replacing this stylesheet. Row selection uses the palette's
Accent role, set here to a soft blend of the highlight into the base surface;
text selection keeps the full Highlight colour. ``tuned_roles`` fixes the
platform roles that read poorly here (translucent secondary text, the dimmed
dark-mode selection colour, faint dark hairlines) for each scheme.

Dynamic properties (set them before a widget is first shown):

- ``segmented`` on a QTabBar draws a segmented switch for second-level views.
- ``stageBar`` on a QTabBar draws the run steps as a quiet stepper.
- ``quiet`` on a QPushButton (or ``setFlat(True)``) draws a borderless command
  with a hover background, for secondary actions beside content.

Scroll bars are slim, rounded and have no step buttons. They are permanent:
the shared commonUtils Slate style, which adds macOS/Windows overlay bars, is
not in the pinned commonUtils yet. Once it is, install that style here and drop
the QScrollBar rules, because a stylesheet-styled QScrollBar cannot overlay.
"""
from pathlib import Path

from PySide6.QtCore import QObject, QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import QProxyStyle, QSplitter, QStyle

STYLESHEET = '''
QToolTip { color: palette(text); background: palette(base); border: 1px solid palette(mid); padding: 5px; }
QLineEdit, QTextEdit, QPlainTextEdit {
    background: palette(base); color: palette(text); border: 1px solid palette(mid); border-radius: 6px;
    selection-background-color: palette(highlight); selection-color: palette(highlighted-text); }
QLineEdit { padding: 2px 6px; }
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus { border: 1px solid palette(highlight); }
QAbstractItemView { background: palette(base); color: palette(text); border: none; outline: 0;
    selection-background-color: palette(highlight); selection-color: palette(highlighted-text); }
QTreeView, QListView, QTableView { border: 1px solid palette(mid); border-radius: 6px; }
QTreeView { show-decoration-selected: 1; }
QAbstractItemView::item { padding: 3px 6px; border: none; }
QAbstractItemView::item:hover { background: palette(midlight); }
QAbstractItemView::item:selected { background: palette(accent); color: palette(text); }
QHeaderView::section { background: palette(base); color: palette(placeholder-text); border: none;
    border-bottom: 1px solid palette(mid); padding: 5px 6px; font-weight: 600; }
QTextBrowser, QScrollArea, QGraphicsView { border: none; }
QPushButton { background: palette(base); color: palette(button-text); border: 1px solid palette(mid);
    border-radius: 6px; padding: 5px 12px; min-height: 18px; }
QPushButton:hover { background: palette(midlight); }
QPushButton:pressed, QPushButton:checked { background: palette(accent); border-color: palette(highlight); }
QPushButton:focus { border: 1px solid palette(highlight); }
QPushButton:disabled { color: palette(placeholder-text); background: transparent; }
QPushButton:flat, QPushButton[quiet="true"] { border: 1px solid transparent; background: transparent; padding: 5px 8px; }
QPushButton:flat:hover, QPushButton[quiet="true"]:hover { background: palette(midlight); }
QPushButton:flat:focus, QPushButton[quiet="true"]:focus { border: 1px solid palette(highlight); }
QPushButton:flat:checked, QPushButton[quiet="true"]:checked { background: palette(accent); }
QPushButton::menu-indicator { subcontrol-position: right center; right: 6px; }
QComboBox { background: palette(base); color: palette(text); border: 1px solid palette(mid);
    border-radius: 6px; padding: 3px 26px 3px 8px; min-height: 18px; }
QLineEdit[readOnly="true"], QLineEdit[readOnly="true"]:focus { background: transparent; border-color: transparent; }
QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: center right; width: 22px;
    border: none; background: transparent; }
QComboBox:hover { border-color: palette(highlight); }
QComboBox:focus { border: 1px solid palette(highlight); }
QComboBox:disabled { color: palette(placeholder-text); }
QComboBox QAbstractItemView { border: 1px solid palette(mid); border-radius: 6px; padding: 2px; }
QComboBox QLineEdit, QAbstractSpinBox QLineEdit { border: none; border-radius: 0px; padding: 0px; background: transparent; }
QToolButton { border: 1px solid transparent; border-radius: 6px; padding: 4px 8px; }
QToolButton:hover { background: palette(midlight); }
QToolButton:pressed, QToolButton:checked { background: palette(accent); }
QToolButton:focus { border: 1px solid palette(highlight); }
QToolButton[popupMode="1"] { padding-right: 18px; }
QToolButton::menu-button { border: none; width: 14px; }
QToolButton::menu-indicator { image: none; width: 0px; }
QGroupBox { background: palette(base); border: 1px solid palette(mid); border-radius: 8px;
    margin-top: 0px; padding: 30px 8px 8px 8px; }
QGroupBox::title { subcontrol-origin: padding; subcontrol-position: top left; left: 10px; top: 8px;
    padding: 0px; font-weight: 600; }
QGroupBox:flat { background: transparent; border: none; border-bottom: 1px solid palette(mid);
    border-radius: 0px; padding: 24px 0px 8px 0px; }
QTabWidget::pane { border: none; border-top: 1px solid palette(mid); }
QTabWidget::tab-bar { left: 0px; }
QTabBar::tab { background: transparent; color: palette(placeholder-text); padding: 7px 14px;
    border: none; border-bottom: 2px solid transparent; }
QTabBar::tab:hover { background: palette(midlight); color: palette(text); }
QTabBar::tab:selected { color: palette(text); border-bottom: 2px solid palette(highlight); font-weight: 600; }
QTabBar::tab:disabled { color: palette(mid); }
QTabBar[segmented="true"]::tab { color: palette(placeholder-text); border: 1px solid transparent;
    border-radius: 6px; padding: 4px 10px; margin: 4px 2px; font-weight: normal; }
QTabBar[segmented="true"]::tab:hover { background: palette(midlight); color: palette(text); }
QTabBar[segmented="true"]::tab:selected { background: palette(base); color: palette(text);
    border: 1px solid palette(mid); }
QTabBar[stageBar="true"]::tab { color: palette(placeholder-text); border: none; border-radius: 14px;
    padding: 5px 14px; margin: 2px 4px 2px 0px; font-weight: normal; }
QTabBar[stageBar="true"]::tab:hover { background: palette(midlight); color: palette(text); }
QTabBar[stageBar="true"]::tab:selected { background: palette(highlight); color: palette(highlighted-text);
    font-weight: normal; }
QTabBar[stageBar="true"]::tab:disabled { color: palette(mid); }
QProgressBar { border: none; background: palette(alternate-base); border-radius: 4px; min-height: 8px;
    text-align: center; color: palette(text); }
QProgressBar::chunk { background: palette(highlight); border-radius: 4px; }
QMenu { background: palette(base); color: palette(text); border: 1px solid palette(mid); border-radius: 8px; padding: 4px; }
QMenu::item { padding: 6px 22px; border-radius: 4px; }
QMenu::item:selected { background: palette(highlight); color: palette(highlighted-text); }
QMenu::separator { height: 1px; background: palette(mid); margin: 4px 8px; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px 1px; border: none; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 1px 2px; border: none; }
QScrollBar::handle { background: palette(mid); border-radius: 4px; }
QScrollBar::handle:vertical { min-height: 28px; margin: 0px 1px; }
QScrollBar::handle:horizontal { min-width: 28px; margin: 1px 0px; }
QScrollBar::handle:hover, QScrollBar::handle:pressed { background: palette(placeholder-text); }
QScrollBar::add-line, QScrollBar::sub-line { width: 0px; height: 0px; border: none; background: none; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }
QAbstractScrollArea::corner { background: transparent; border: none; }
'''


_CHEVRONS = {'down': 'M2 4 L6 8 L10 4', 'up': 'M2 8 L6 4 L10 8'}


def chevron_rules(directory, palette):
    """Chevron images for combo, spin-box and menu arrows in the current text colour.

    Stylesheet arrows need image files; a styled ::drop-down otherwise shows none
    and an unstyled one falls back to the legacy filled triangle.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    # SVG strokes take no #AARRGGBB; carry the placeholder's alpha as opacity.
    colours = {'': palette.color(QPalette.ColorRole.Text),
               '-disabled': palette.color(QPalette.ColorRole.PlaceholderText)}
    paths = {}
    for name, shape in _CHEVRONS.items():
        for suffix, colour in colours.items():
            opacity = round(colour.alphaF(), 2)
            path = directory / f'{name}{suffix}-{colour.name()[1:]}-{int(opacity * 100)}.svg'
            if not path.exists():
                path.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 12 12">'
                                f'<path d="{shape}" fill="none" stroke="{colour.name()}" stroke-opacity="{opacity}" '
                                'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>')
            paths[name + suffix] = path.as_posix()
    return f'''
QComboBox::down-arrow {{ image: url({paths['down']}); width: 12px; height: 12px; }}
QComboBox::down-arrow:disabled {{ image: url({paths['down-disabled']}); }}
QComboBox::down-arrow:on {{ image: url({paths['up']}); }}
QAbstractSpinBox {{ background: palette(base); color: palette(text); border: 1px solid palette(mid);
    border-radius: 6px; padding: 3px 20px 3px 8px; min-height: 18px; }}
QAbstractSpinBox:hover {{ border-color: palette(highlight); }}
QAbstractSpinBox:focus {{ border: 1px solid palette(highlight); }}
QAbstractSpinBox:disabled {{ color: palette(placeholder-text); }}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{ subcontrol-origin: border; width: 18px;
    border: none; background: transparent; }}
QAbstractSpinBox::up-button {{ subcontrol-position: top right; margin-top: 2px; }}
QAbstractSpinBox::down-button {{ subcontrol-position: bottom right; margin-bottom: 2px; }}
QAbstractSpinBox::up-button:hover, QAbstractSpinBox::down-button:hover {{ background: palette(midlight); border-radius: 4px; }}
QAbstractSpinBox::up-arrow {{ image: url({paths['up']}); width: 10px; height: 10px; }}
QAbstractSpinBox::down-arrow {{ image: url({paths['down']}); width: 10px; height: 10px; }}
QAbstractSpinBox::up-arrow:disabled, QAbstractSpinBox::up-arrow:off {{ image: url({paths['up-disabled']}); }}
QAbstractSpinBox::down-arrow:disabled, QAbstractSpinBox::down-arrow:off {{ image: url({paths['down-disabled']}); }}
QToolButton[popupMode="InstantPopup"] {{ padding-right: 16px; }}
QPushButton::menu-indicator, QToolButton::menu-indicator {{ image: url({paths['down']}); width: 10px; height: 10px;
    subcontrol-position: right center; subcontrol-origin: padding; }}
QPushButton::menu-indicator:disabled, QToolButton::menu-indicator:disabled {{ image: url({paths['down-disabled']}); }}
'''


def soft_selection(palette, highlight=None):
    """Blend the highlight into the base surface for calm row selection."""
    base = palette.color(QPalette.ColorRole.Base)
    accent = highlight or palette.color(QPalette.ColorRole.Highlight)
    amount = .3 if base.lightness() < 128 else .2
    return QColor(*(round(s * (1 - amount) + a * amount)
                    for s, a in zip(base.getRgb()[:3], accent.getRgb()[:3])))


_GRIP_STYLE = None


def _release_grip_style():
    global _GRIP_STYLE
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    if _GRIP_STYLE is not None and app is not None:
        app.setStyle('Fusion')
        app.setProperty('managerGripStyle', False)
    _GRIP_STYLE = None


class GripStyle(QProxyStyle):
    """Fusion with a quiet, grabbable grip on splitter handles and dock separators.

    A flat bar reads as a scrollbar. A short column of dots, centred on a
    transparent handle, says "drag me" the way dock separators already do.
    """

    DOTS = 5
    SPACING = 4.0
    RADIUS = 1.3

    def drawControl(self, element, option, painter, widget=None):
        if element == QStyle.ControlElement.CE_Splitter:
            self.draw_grip(option, painter, option.state & QStyle.StateFlag.State_Horizontal)
            return
        super().drawControl(element, option, painter, widget)

    def drawPrimitive(self, element, option, painter, widget=None):
        if element in self.ARROWS:
            self.draw_chevron(element, option, painter)
            return
        if element == QStyle.PrimitiveElement.PE_IndicatorDockWidgetResizeHandle:
            self.draw_grip(option, painter, option.state & QStyle.StateFlag.State_Horizontal)
            return
        super().drawPrimitive(element, option, painter, widget)

    def draw_grip(self, option, painter, horizontal):
        rect = option.rect
        palette = option.palette
        hovered = option.state & (QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_Sunken)
        colour = QColor(palette.color(QPalette.ColorRole.Text if hovered else QPalette.ColorRole.PlaceholderText))
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colour)
        centre = QPointF(rect.center()) + QPointF(.5, .5)
        span = (self.DOTS - 1) * self.SPACING
        for index in range(self.DOTS):
            offset = index * self.SPACING - span / 2
            # A handle between left and right panes is tall: stack dots vertically.
            point = centre + (QPointF(0, offset) if horizontal else QPointF(offset, 0))
            painter.drawEllipse(point, self.RADIUS, self.RADIUS)
        painter.restore()

    ARROWS = {QStyle.PrimitiveElement.PE_IndicatorArrowDown: (0, 1),
              QStyle.PrimitiveElement.PE_IndicatorArrowUp: (0, -1),
              QStyle.PrimitiveElement.PE_IndicatorArrowRight: (1, 0),
              QStyle.PrimitiveElement.PE_IndicatorArrowLeft: (-1, 0)}

    def draw_chevron(self, element, option, painter):
        """A thin rounded chevron instead of the legacy filled triangle."""
        dx, dy = self.ARROWS[element]
        rect = option.rect
        size = min(rect.width(), rect.height(), 10) * .5
        centre = QPointF(rect.center()) + QPointF(.5, .5)
        enabled = option.state & QStyle.StateFlag.State_Enabled
        colour = option.palette.color(QPalette.ColorRole.Text if enabled else QPalette.ColorRole.PlaceholderText)
        # Down: points at (-s, -s/2) (0, s/2) (s, -s/2); rotate for other directions.
        def point(across, along):
            return centre + QPointF(across * dy + along * dx, along * dy - across * dx) if dx or dy else centre
        path = QPainterPath(point(-size, -size / 2))
        path.lineTo(point(0, size / 2))
        path.lineTo(point(size, -size / 2))
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(colour, 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        painter.restore()

    HANDLE_WIDTH = 7

    def polish(self, target):
        # One Python method receives every polish overload (widget, palette,
        # application); only widgets need the splitter width.
        result = super().polish(target)
        if isinstance(target, QSplitter):
            self.widen_splitter(target)
        return result

    @classmethod
    def widen_splitter(cls, splitter):
        """Give a splitter the grip's handle width unless it chose its own.

        Done once per splitter when the style polishes it, rather than by overriding
        pixelMetric: a Python override runs on every metric query Qt makes,
        roughly doubling the cost of layout-heavy updates.
        """
        if splitter.handleWidth() == splitter.style().pixelMetric(QStyle.PixelMetric.PM_SplitterWidth, None, splitter):
            splitter.setHandleWidth(cls.HANDLE_WIDTH)


class ManagerStyle(QObject):
    """Keep the Accent tint in step with system light/dark changes."""

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        if not app.property('managerGripStyle'):
            # Install once per application: app.style() comes back as a plain
            # QCommonStyle wrapper, so a type check would replace a live style
            # under polished widgets. The module keeps the proxy alive.
            global _GRIP_STYLE
            _GRIP_STYLE = GripStyle('Fusion')
            app.setStyle(_GRIP_STYLE)
            app.setProperty('managerGripStyle', True)
            import atexit
            # Runs before PySide's own shutdown hook (registered earlier): hand
            # widgets back to plain Fusion while the Python proxy still exists.
            atexit.register(_release_grip_style)
            app.aboutToQuit.connect(_release_grip_style)
            for widget in app.allWidgets():  # Splitters polished before this style existed.
                if isinstance(widget, QSplitter):
                    GripStyle.widen_splitter(widget)
        import atexit, shutil, tempfile
        # Per-process chevron images; removed when the application exits.
        self.assets = tempfile.mkdtemp(prefix='build-manager-style-')
        atexit.register(shutil.rmtree, self.assets, True)
        self.update_accent()
        app.setProperty('softSelection', True)
        # A signal, not an application event filter: filtering every event in
        # Python slows layout and wraps unrelated widget errors.
        app.styleHints().colorSchemeChanged.connect(lambda _: QTimer.singleShot(0, self.update_accent))

    def update_accent(self):
        palette = self.source_palette()
        tuned = tuned_roles(palette)
        tuned[QPalette.ColorRole.Accent] = soft_selection(palette, tuned.get(QPalette.ColorRole.Highlight))
        # After a light/dark switch the platform can keep the old scheme's
        # alternate row colour (light grey rows under white text in dark mode).
        # Derive it from the current base so striping stays subtle in both.
        tuned[QPalette.ColorRole.AlternateBase] = alternate_rows(palette)
        if any(palette.color(role) != colour for role, colour in tuned.items()):
            for role, colour in tuned.items():
                palette.setColor(role, colour)
            self.app.setPalette(palette)
        self.applied = {role: QColor(colour) for role, colour in tuned.items()}
        sheet = STYLESHEET + chevron_rules(self.assets, palette)
        if self.app.styleSheet() != sheet:
            self.app.setStyleSheet(sheet)

    def source_palette(self):
        """The palette to tune: our earlier overrides dropped so the new scheme's own colours show.

        Roles set here stay set across a system light/dark switch, so they would
        keep the old scheme's tone. A role someone else changed since is theirs
        and is tuned from its new value instead.
        """
        palette = QPalette(self.app.palette())
        mask = palette.resolveMask()
        ours = 0
        for role, colour in getattr(self, 'applied', {}).items():
            if palette.color(role) == colour:
                ours |= _role_bits(role)
        if mask & ours:
            palette.setResolveMask(mask & ~ours)
            self.app.setPalette(palette)
            palette = QPalette(self.app.palette())
        return palette


def _role_bits(role):
    """Resolve-mask bits of a colour role in every colour group."""
    count = QPalette.ColorRole.NColorRoles.value
    return sum(1 << (role.value + count * group) for group in range(3))


def _luminance(colour):
    def channel(value):
        return value / 12.92 if value <= .03928 else ((value + .055) / 1.055) ** 2.4
    return .2126 * channel(colour.redF()) + .7152 * channel(colour.greenF()) + .0722 * channel(colour.blueF())


def contrast(first, second):
    """WCAG contrast ratio between two opaque colours."""
    low, high = sorted((_luminance(first), _luminance(second)))
    return (high + .05) / (low + .05)


def mix(first, second, amount):
    """`amount` of `second` over `first`, opaque."""
    return QColor(*(round(a + (b - a) * amount) for a, b in zip(first.getRgb()[:3], second.getRgb()[:3])))


def flatten(colour, surface):
    """A translucent colour as it shows on `surface`."""
    return mix(surface, QColor(colour.red(), colour.green(), colour.blue()), colour.alphaF())


def secondary_text(palette, minimum=4.5):
    """Grey for secondary text: the faintest mix of text into base readable on base and window.

    Platform placeholder text is a quarter-opacity text colour, under 2:1 on
    both light and dark surfaces; captions, paths and headers need 4.5:1.
    """
    base, window = palette.color(QPalette.ColorRole.Base), palette.color(QPalette.ColorRole.Window)
    text = flatten(palette.color(QPalette.ColorRole.Text), base)
    for step in range(40, 101, 2):
        grey = mix(base, text, step / 100)
        if contrast(grey, base) >= minimum and contrast(grey, window) >= minimum:
            return grey
    return text


def dark_highlight(palette, highlighted_text=None):
    """A clear accent for dark mode in the system accent's hue.

    macOS hands dark mode a dimmed, desaturated selection colour (orange turns
    brown). Keep the hue, give it some saturation back and take the lightest
    tone that still carries highlighted text at 4.5:1. A grey accent stays as it is.
    """
    highlight = palette.color(QPalette.ColorRole.Highlight)
    system = palette.color(QPalette.ColorRole.Accent)
    source = system if system.hslSaturationF() >= .2 else highlight
    hue, saturation = source.hslHueF(), source.hslSaturationF()
    if hue < 0 or saturation < .2:
        return highlight
    saturation = min(.62, saturation)
    label = highlighted_text or palette.color(QPalette.ColorRole.HighlightedText)
    for step in range(56, 29, -1):
        candidate = QColor.fromHslF(hue, saturation, step / 100)
        if contrast(flatten(label, candidate), candidate) >= 4.5:
            return candidate
    return QColor.fromHslF(hue, saturation, .3)


def tuned_roles(palette):
    """Palette roles the platform gets wrong for these surfaces, recomputed for its scheme."""
    role = QPalette.ColorRole
    base, window = palette.color(role.Base), palette.color(role.Window)
    text = flatten(palette.color(role.Text), base)
    dark = base.lightnessF() < .5
    tuned = {role.PlaceholderText: secondary_text(palette)}
    if dark:
        # macOS draws selected labels at 85% white; on an accent fill that
        # forces a muddier accent. Opaque white lets the accent stay bright.
        label = QColor(palette.color(role.HighlightedText))
        if label.lightnessF() > .5:
            label.setAlpha(255)
            tuned[role.HighlightedText] = label
        tuned[role.Highlight] = dark_highlight(palette, label)
        # macOS dark hairlines sit below the window colour and vanish on base;
        # hover sits two steps from the window and vanishes on quiet buttons.
        if contrast(palette.color(role.Mid), base) < 1.6:
            tuned[role.Mid] = mix(base, text, .2)
        if contrast(palette.color(role.Midlight), window) < 1.15:
            tuned[role.Midlight] = mix(window, text, .1)
    return tuned


def alternate_rows(palette):
    """A stripe a few steps from the base colour, lighter in dark mode."""
    base, text = palette.color(QPalette.ColorRole.Base), palette.color(QPalette.ColorRole.Text)
    amount = 0.06 if base.lightnessF() < 0.5 else 0.035
    mix = lambda a, b: round(a + (b - a) * amount)
    return QColor(mix(base.red(), text.red()), mix(base.green(), text.green()), mix(base.blue(), text.blue()))


def soft_selection_active():
    """Whether selected rows keep normal text colour (custom delegates follow)."""
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    return bool(app is not None and app.property('softSelection'))


def install_manager_style(app):
    controller = getattr(app, '_manager_style', None)
    if controller is None:
        controller = ManagerStyle(app)
        app._manager_style = controller
    return controller

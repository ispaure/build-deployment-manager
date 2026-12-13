# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Application look: palette-driven soft selection, quiet commands and robust wrapping."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

from build_manager.app import ManagerWindow
from build_manager.manager_style import install_manager_style, soft_selection, soft_selection_active
from build_manager.palette_ui import install_palette_refresh
from build_manager.registry import Registry
from build_manager.ui_components import WrappingLayout, style_button


class ManagerStyleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.palette = QPalette(self.app.palette())
        self.sheet = self.app.styleSheet()

    def tearDown(self):
        # Other UI tests share this application; leave it as it was.
        self.app.setStyleSheet(self.sheet)
        self.app.setPalette(self.palette)
        self.app.setProperty('softSelection', None)
        if hasattr(self.app, '_manager_style'):
            self.app._manager_style.deleteLater()
            del self.app._manager_style

    def test_selection_tint_blends_highlight_into_base(self):
        palette = QPalette()
        palette.setColor(QPalette.ColorRole.Base, QColor('#ffffff'))
        palette.setColor(QPalette.ColorRole.Highlight, QColor('#0050a0'))
        light = soft_selection(palette)
        self.assertEqual(light.name(), QColor(204, 220, 236).name())
        palette.setColor(QPalette.ColorRole.Base, QColor('#202020'))
        dark = soft_selection(palette)
        # Dark surfaces take more of the accent so the row stays visible.
        self.assertGreater(dark.blue(), QColor('#202020').blue())
        self.assertLess(dark.lightness(), 128)

    def test_install_sets_palette_accent_and_stylesheet_once(self):
        self.assertFalse(soft_selection_active())
        first = install_manager_style(self.app)
        self.assertIs(install_manager_style(self.app), first)
        self.assertTrue(soft_selection_active())
        self.assertIn('palette(accent)', self.app.styleSheet())
        self.assertEqual(self.app.palette().color(QPalette.ColorRole.Accent),
                         soft_selection(self.app.palette()))

    def test_manager_settings_and_help_follow_live_palette_changes(self):
        role = QPalette.ColorRole
        light, dark = QPalette(self.palette), QPalette(self.palette)
        for palette, background, foreground in ((light, '#e0e0e0', '#000000'), (dark, '#333333', '#ffffff')):
            for surface in (role.Window, role.Button, role.Base):
                palette.setColor(surface, QColor(background))
            for text in (role.WindowText, role.ButtonText, role.Text):
                palette.setColor(text, QColor(foreground))
        self.app.setPalette(light)
        install_manager_style(self.app)
        install_palette_refresh(self.app)
        with TemporaryDirectory() as directory:
            window = ManagerWindow(Registry(Path(directory)))
            try:
                window.show()
                for palette in (light, dark, light):
                    self.app.setPalette(palette)
                    self.app.processEvents()
                    self.app.processEvents()
                    for button in (window.manager_settings_button, window.help_button):
                        expected = palette.color(role.ButtonText)
                        with self.subTest(button=button.text(), foreground=expected.name()):
                            self.assertEqual(button.palette().color(role.ButtonText), expected)
            finally:
                window.close()

    @staticmethod
    def native_palette(dark):
        """The macOS palettes for an orange accent: translucent labels, dimmed dark selection."""
        role, palette = QPalette.ColorRole, QPalette()
        values = ({role.Window: '#323232', role.Base: '#171717', role.Text: '#d8ffffff', role.Mid: '#242424',
                   role.Midlight: '#343434', role.Highlight: '#755337', role.HighlightedText: '#d8ffffff'}
                  if dark else
                  {role.Window: '#ececec', role.Base: '#ffffff', role.Text: '#d8000000', role.Mid: '#a9a9a9',
                   role.Midlight: '#f5f5f5', role.Highlight: '#fcd2ad', role.HighlightedText: '#d8000000'})
        values.update({role.PlaceholderText: '#3fffffff' if dark else '#3f000000', role.Accent: '#f26d17'})
        for colour_role, value in values.items():
            palette.setColor(colour_role, QColor.fromString(value))
        return palette

    def test_secondary_text_is_readable_grey_in_light_and_dark(self):
        from build_manager.manager_style import contrast, tuned_roles
        role = QPalette.ColorRole
        for dark in (False, True):
            palette = self.native_palette(dark)
            grey = tuned_roles(palette)[role.PlaceholderText]
            with self.subTest(dark=dark):
                self.assertEqual(grey.alpha(), 255)
                self.assertAlmostEqual(grey.hslSaturationF(), 0, places=2)
                for surface in (role.Base, role.Window):
                    self.assertGreaterEqual(contrast(grey, palette.color(surface)), 4.5)
                # Still secondary: clearly fainter than body text.
                text = palette.color(role.Text)
                self.assertLess(abs(grey.lightness() - palette.color(role.Base).lightness()),
                                abs(QColor(text.red(), text.green(), text.blue()).lightness()
                                    - palette.color(role.Base).lightness()))

    def test_dark_accent_keeps_system_hue_without_turning_brown(self):
        from build_manager.manager_style import contrast, tuned_roles
        role = QPalette.ColorRole
        tuned = tuned_roles(self.native_palette(True))
        accent = tuned[role.Highlight]
        self.assertLess(abs(accent.hslHueF() - QColor('#f26d17').hslHueF()), .03)
        self.assertGreater(accent.hslSaturationF(), QColor('#755337').hslSaturationF() + .2)
        self.assertGreater(accent.lightness(), QColor('#755337').lightness())
        self.assertEqual(tuned[role.HighlightedText], QColor('#ffffff'))
        self.assertGreaterEqual(contrast(accent, tuned[role.HighlightedText]), 4.5)
        self.assertGreaterEqual(contrast(accent, QColor('#171717')), 3)
        # Dark hairlines and hover show on their surfaces.
        self.assertGreater(contrast(tuned[role.Mid], QColor('#171717')), 1.6)
        self.assertGreater(contrast(tuned[role.Midlight], QColor('#323232')), 1.15)
        # Light mode keeps the platform accent; a grey accent is left alone in dark mode.
        self.assertNotIn(role.Highlight, tuned_roles(self.native_palette(False)))
        graphite = self.native_palette(True)
        graphite.setColor(role.Accent, QColor('#8c8c8c'))
        graphite.setColor(role.Highlight, QColor('#5a5a5a'))
        self.assertEqual(tuned_roles(graphite)[role.Highlight], QColor('#5a5a5a'))

    def test_theme_switch_retunes_instead_of_keeping_old_overrides(self):
        from build_manager.manager_style import contrast
        role = QPalette.ColorRole
        self.app.setPalette(self.native_palette(True))
        controller = install_manager_style(self.app)
        dark = QPalette(self.app.palette())
        self.assertNotEqual(dark.color(role.Highlight), QColor('#755337'))
        # The platform's next scheme replaces the roles it owns; ours must follow it.
        self.app.setPalette(self.native_palette(False))
        controller.update_accent()
        light = self.app.palette()
        self.assertEqual(light.color(role.Highlight), QColor('#fcd2ad'))
        self.assertGreaterEqual(contrast(light.color(role.PlaceholderText), light.color(role.Window)), 4.5)
        self.assertEqual(light.color(role.Accent), soft_selection(light))
        self.app.setPalette(self.native_palette(True))
        controller.update_accent()
        self.assertEqual(self.app.palette().color(role.Highlight), dark.color(role.Highlight))
        self.assertEqual(self.app.palette().color(role.PlaceholderText), dark.color(role.PlaceholderText))

    def test_splitters_get_grip_width_unless_they_choose_one(self):
        from PySide6.QtWidgets import QLabel, QSplitter
        install_manager_style(self.app)
        default, chosen = QSplitter(), QSplitter()
        chosen.setHandleWidth(3)
        for splitter in (default, chosen):
            self.addCleanup(splitter.close)
            splitter.addWidget(QLabel('left'))
            splitter.addWidget(QLabel('right'))
            splitter.show()
        self.app.processEvents()
        self.assertEqual(default.handleWidth(), 7)
        self.assertEqual(chosen.handleWidth(), 3)

    def test_home_divider_is_thin_and_outcome_chip_follows_theme(self):
        from build_manager.home_ui import HomeView
        from build_manager.ui_components import status_colors
        self.app.setPalette(self.native_palette(False))
        with TemporaryDirectory() as directory:
            home = HomeView(Registry(Path(directory)))
            self.addCleanup(home.stop)
            self.addCleanup(home.deleteLater)
            self.assertEqual(home.splitter.handleWidth(), 5)
            self.assertEqual(home.details.layout().contentsMargins().left(), 0)
            home.update_latest([dict(status='passed', started_at='', operation='Build')])
            self.assertIn(status_colors(home, 'passed')[0], home.chip.styleSheet())
            self.assertNotIn('white', home.chip.styleSheet())
            for dark in (True, False):
                self.app.setPalette(self.native_palette(dark))
                self.app.processEvents()
                with self.subTest(dark=dark):
                    self.assertIn(status_colors(home, 'passed')[0], home.chip.styleSheet())
            self.assertIn('#e6f5f0', home.chip.styleSheet())

    def test_quiet_role_is_borderless_and_reversible(self):
        button = style_button(QPushButton('View logs'), 'quiet')
        self.assertEqual(button.property('actionRole'), 'quiet')
        self.assertTrue(button.property('quiet'))
        self.assertIn('border: 1px solid transparent', button.styleSheet())
        self.assertFalse(button.autoDefault())
        style_button(button, 'primary')
        self.assertEqual(button.property('actionRole'), 'primary')
        self.assertIn('palette(highlight)', button.styleSheet())

    def test_wrapping_layout_skips_items_deleted_with_their_widget(self):
        host = QWidget()
        layout = WrappingLayout(host)
        kept, removed = QLabel('kept'), QLabel('removed')
        layout.addWidget(kept)
        layout.addWidget(removed)
        host.resize(300, 100)
        removed.setParent(None)
        del removed  # Qt deletes the child item; the Python list still holds it.
        self.assertGreaterEqual(layout.heightForWidth(300), kept.sizeHint().height())
        self.assertEqual(layout.count(), 1)
        host.deleteLater()


    def test_error_dialog_shows_traceback_and_replaces_older_popup(self):
        from PySide6.QtWidgets import QWidget
        from build_manager.ui_components import ErrorDialog, error_details, show_error
        from build_manager.preparation_ui import failure_text
        try:
            raise RuntimeError('Adapter exploded')
        except RuntimeError as caught:
            error = caught
            carried = failure_text(caught)
        self.assertIn('Traceback', error_details(error))
        self.assertEqual(str(carried), 'Adapter exploded')
        self.assertIn('RuntimeError: Adapter exploded', carried.details)
        parent = QWidget(); self.addCleanup(parent.close)
        first = show_error(parent, 'Plan preparation failed', 'Could not prepare.', error_details(error))
        self.assertIsInstance(first, ErrorDialog)
        self.assertTrue(first.isVisible())
        self.assertTrue(first.details.isVisible())
        self.assertIn('RuntimeError', first.details.toPlainText())
        second = show_error(parent, 'Run could not start', 'No interpreter.')
        self.addCleanup(second.close)
        self.assertFalse(first.isVisible())
        self.assertIs(parent._error_dialog, second)
        # A message with nothing more to show keeps the popup short.
        self.assertFalse(second.details.isVisible())


if __name__ == '__main__':
    unittest.main()

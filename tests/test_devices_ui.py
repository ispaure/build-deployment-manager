# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""The Devices page: platform tabs, source glyphs, right-click installs and the Transfers tab."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock

from PySide6.QtWidgets import QApplication, QMessageBox

from build_manager.devices_ui import DevicesView
from build_manager.home_ui import headline, last_run_state, live_count, with_live_runs
from build_manager.transfers_ui import elapsed_text, install_arguments, size_text
from build_manager.workflow_icons import device_icon, install_source

DUO, PAD, BOOX = 'duo-id', 'ipad-id', 'boox-id'


class DevicesPageTests(unittest.TestCase):
    def setUp(self):
        QApplication.instance() or QApplication([])
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.package = Path(folder.name) / 'App.ipa'
        self.package.write_bytes(b'x')
        self.view = DevicesView(SimpleNamespace(directory=Path(folder.name), read=lambda: {'projects': {}}))
        self.addCleanup(self.view.deleteLater)
        self.view.loading = False
        self.view.devices = [dict(id=DUO, label='iPhone Duo', platform='ios', opens=False),
                             dict(id=PAD, label='Living room iPad', platform='ios', opens=False),
                             dict(id=BOOX, label='BOOX', platform='android', opens=False)]

    def row(self, app, *, status='source_differs', kept=True, source='Development'):
        path = str(self.package) if kept else '/gone/App.ipa'
        return dict(app=app, project=app.title(), platform='ios', build_status=status, source=source, version='1',
                    build='1', installer='manager', newer=None, operation='', sha256='a', installed_at='2026-12-20T08:00:00+00:00',
                    latest_build=dict(sha256='b', paths=[path], built_at='2026-12-22T08:00:00+00:00'))

    def show(self, *rows):
        self.view.device_builds = lambda device: list(rows)

    def menu(self, menu):
        self.addCleanup(menu.deleteLater)
        return [(action.text(), action.isEnabled()) for action in menu.actions()]

    def test_apple_and_android_have_tabs_only_when_both_exist(self):
        self.assertEqual([row['id'] for row in self.view.shown_devices()], [DUO, PAD])
        self.view.family.setCurrentIndex(1)
        self.assertEqual([row['id'] for row in self.view.shown_devices()], [BOOX])
        self.assertEqual(self.view.family.tabText(0), 'Apple (2)')
        self.view.devices = self.view.devices[:2]
        self.assertEqual(len(self.view.shown_devices()), 2)
        self.assertTrue(self.view.family.isHidden())

    def test_a_device_offers_every_newer_kept_build_and_names_the_others(self):
        self.show(self.row('one'), self.row('two'), self.row('lost', kept=False), self.row('done', status='latest'),
                  self.row('beta', source='TestFlight'))
        entries = self.menu(self.view.device_menu(DUO))
        self.assertEqual(entries[0], ('Install 2 newer builds', True))
        self.assertEqual(entries[1], ('Newer build no longer kept, build again: Lost', False))
        self.show(self.row('done', status='latest'))
        self.assertEqual(self.menu(self.view.device_menu(DUO)), [('No newer builds to install', False)])

    def test_an_app_offers_its_latest_build_unless_current_gone_or_on_its_way(self):
        def first(row):
            return self.menu(self.view.build_menu(DUO, row))[0]
        text, enabled = first(self.row('one'))
        self.assertTrue(enabled and text.startswith('Install latest build'))
        self.assertEqual(first(self.row('one', status='latest')), ('Already the latest build', False))
        self.assertEqual(first(self.row('one', kept=False)), ('Install latest build', False))
        self.view.transfers.rows = [dict(live=True, device=DUO, app='one')]
        self.assertEqual(first(self.row('one')), ('Already being sent', False))

    def test_the_grid_shows_every_app_on_every_device_and_sends_to_an_empty_cell(self):
        have = dict(self.row('one'), project_key='example')
        have['latest_build'].update(step='build', run='/run/result.json')
        self.view.installs = [have]
        self.view.device_builds = lambda device: [have] if device == DUO else []
        self.view.tabs.setCurrentIndex(2)
        self.view.show_grid()
        item = self.view.grid.topLevelItem(0)
        self.assertEqual([item.text(column) for column in range(3)], ['One', 'Older', '—'])
        menu = self.view.cell_menu(PAD, 'one')
        self.assertEqual(self.menu(menu), [('Install latest build', True)])
        with mock.patch.object(self.view, 'send_build') as send:
            menu.actions()[0].trigger()
        self.assertEqual((send.call_args.args[0], send.call_args.args[3]), ('example', [PAD]))
        have['latest_build']['paths'] = ['/gone/App.ipa']
        self.assertFalse(any(enabled for _, enabled in self.menu(self.view.cell_menu(PAD, 'one'))))

    def test_a_copy_about_to_stop_opening_says_so(self):
        from datetime import datetime, timedelta, timezone
        self.show(self.row('one'))
        self.view.expiries = {'a': (datetime.now(timezone.utc) + timedelta(days=5, hours=1)).isoformat()}
        self.view.update_list()
        self.view.list.setCurrentItem(self.view.list.topLevelItem(0))
        self.assertIn('expires in 5 days', self.view.builds.topLevelItem(0).text(3))

    def test_only_a_direct_transfer_offers_cancel(self):
        view = self.view.transfers
        live = dict(id='1', live=True, state='copying', device=DUO, app='one', started_at='2026-12-20T08:00:00+00:00')
        self.assertEqual(self.menu(view.build_menu(live)), [('Part of a run: cancel it from the run', False)])
        self.assertEqual(self.menu(view.build_menu(dict(live, request='1'))), [('Cancel transfer', True)])

    def test_replacing_a_store_copy_asks_first(self):
        with mock.patch.object(self.view, 'install_latest') as send, \
                mock.patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Cancel):
            self.view.request_install(DUO, self.row('one', source='TestFlight'))
            send.assert_not_called()
            self.view.request_install(DUO, self.row('one'))
            send.assert_called_once_with(DUO, ['one'])

    def test_a_second_request_for_the_same_app_is_ignored_until_the_first_ends(self):
        with mock.patch('build_manager.transfers_ui.InstallJob') as job, mock.patch.object(self.view, 'refresh'), \
                mock.patch.object(self.view.transfers, 'refresh'):
            self.view.install_latest(DUO, ['one'])
            self.view.install_latest(DUO, ['one'])
            self.assertEqual(job.call_count, 1)
            self.assertEqual(self.view.tabs.currentIndex(), 1)
            self.view.install_finished(DUO, '')
            self.view.install_latest(DUO, ['one'])
            self.assertEqual(job.call_count, 2)

    def test_transfers_show_their_state_and_reason_and_report_an_ending(self):
        view, ended = self.view.transfers, []
        view.settled.connect(lambda: ended.append(1))
        live = dict(id='1', live=True, state='copying', device=DUO, device_name='Duo', project='One', app='one',
                    size=812_000_000, started_at='2026-12-20T08:00:00+00:00')
        view.set_rows([live])
        self.assertEqual(self.view.tabs.tabText(1), 'Transfers (1)')
        self.assertEqual(view.list.topLevelItem(0).text(2), 'Copying and installing')
        view.set_rows([dict(live, live=False, state='failed', detail='Not signed for Duo.',
                            finished_at='2026-12-20T08:01:05+00:00')])
        view.list.setCurrentItem(view.list.topLevelItem(0))
        self.assertIn('Not signed for Duo.', view.detail.text())
        self.assertEqual((view.list.topLevelItem(0).text(3), ended), ('1:05', [1]))
        self.assertIn('Send the latest build again', [text for text, _ in self.menu(view.build_menu(view.current()))])

    def test_words_for_sizes_times_and_the_command(self):
        self.assertEqual([size_text(0), size_text(31e6), size_text(1.25e9)], ['', '31 MB', '1.2 GB'])
        self.assertEqual(elapsed_text(dict(started_at='2026-12-20T08:00:00+00:00', live=False)), '')
        self.assertIn('--all', install_arguments('/config', DUO, None))
        self.assertEqual(install_arguments('/config', DUO, ['a', 'b']).count('--app'), 2)


class SendBuildTests(unittest.TestCase):
    PACKAGE = dict(app='com.example', title='Example', name='App.ipa', sha256='new', platform='ios', version='2')

    def dialog(self):
        from build_manager.send_build_ui import SendBuildDialog
        QApplication.instance() or QApplication([])
        with mock.patch('build_manager.latest_install.device_packages', return_value=[self.PACKAGE]):
            dialog = SendBuildDialog(None, 'example', '/run/result.json', start=False)
        self.addCleanup(dialog.deleteLater)
        dialog.loading = False
        dialog.devices = [dict(id=name, label=name, platform='ios') for name in ('has-it', 'other', 'fresh', 'unsigned')]
        dialog.installs = [dict(device=device, app='com.example', platform='ios', sha256=sha, version='1', build='1',
                                installed_at='2026-12-20T08:00:00+00:00') for device, sha in (('has-it', 'new'), ('other', 'old'))]
        dialog.issues = {('new', 'unsigned'): 'Not signed for this device.'}
        dialog.show_devices()
        return dialog

    def test_devices_without_the_app_come_first_and_unsigned_ones_cannot_be_picked(self):
        from PySide6.QtCore import Qt
        dialog = self.dialog()
        self.assertEqual([row[0]['id'] for row in dialog.rows()], ['fresh', 'other', 'has-it', 'unsigned'])
        self.assertFalse(dialog.send.isEnabled())
        for index in (0, 1):
            dialog.list.topLevelItem(index).setCheckState(0, Qt.CheckState.Checked)
        self.assertEqual((dialog.chosen(), dialog.send.text()), (['fresh', 'other'], 'Send to 2 devices'))
        self.assertTrue(dialog.list.topLevelItem(3).isDisabled())
        dialog.marked.add('unsigned')
        self.assertNotIn('unsigned', dialog.chosen())

    def test_a_store_copy_on_the_device_is_seen_and_confirmed(self):
        dialog = self.dialog()
        dialog.observed['fresh'] = {'com.example': dict(app='com.example', version='1.2', build='9', source='TestFlight')}
        dialog.marked.add('fresh')
        self.assertIn('TestFlight 1.2', [row[2] for row in dialog.rows()])
        with mock.patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Cancel) as ask:
            dialog.confirm()
        ask.assert_called_once()
        self.assertEqual(dialog.result(), 0)


class GlyphTests(unittest.TestCase):
    def test_a_device_glyph_follows_its_platform_model_then_name(self):
        self.assertEqual([device_icon('tvos'), device_icon('watchos'), device_icon('android')],
                         ['device-tv', 'device-watch', 'device-android'])
        self.assertEqual(device_icon('ios', 'iPad Pro (M4)', 'Work'), 'device-ipad')
        self.assertEqual(device_icon('ios', '', "Mom's iPad"), 'device-ipad')
        self.assertEqual(device_icon('ios', 'iPhone', 'iPhone Duo'), 'device-duo')
        self.assertEqual(device_icon('ios', 'iPhone 15 Pro Max', ''), 'device-iphone')

    def test_a_development_copy_with_a_receipt_is_build_managers(self):
        self.assertEqual(install_source(dict(source='Development', installed_at='2026')), 'Build Manager')
        self.assertEqual(install_source(dict(source='Development', installed_at='')), 'Development')
        self.assertEqual(install_source(dict(source='TestFlight', installed_at='2026')), 'TestFlight')

    def test_every_named_glyph_is_bundled(self):
        from build_manager.workflow_icons import SOURCES, svg_data
        for name in [glyph for glyph, _ in SOURCES.values()] + ['device-iphone', 'device-duo', 'device-ipad', 'device-tv',
                                                                'device-watch', 'device-android']:
            self.assertIn(b'<svg', svg_data(name))


class LiveRunTests(unittest.TestCase):
    PROJECT = dict(name='Example', root='/work/example')

    def test_a_run_started_elsewhere_leads_and_a_dead_one_does_not(self):
        rows = [dict(path='/r/new/result.json', status='passed', started_at='2026-12-20T10:00:00+00:00'),
                dict(path='/r/old/result.json', status='running', started_at='2026-12-20T08:00:00+00:00')]
        with mock.patch('build_manager.activity.run_alive', return_value=True):
            shown = with_live_runs(rows, [], self.PROJECT)
        self.assertEqual((headline(shown)['path'], live_count(shown)), ('/r/old/result.json', 1))
        with mock.patch('build_manager.activity.run_alive', return_value=False):
            shown = with_live_runs(rows, [], self.PROJECT)
        self.assertEqual((last_run_state(shown), live_count(shown)), ('passed', 0))

    def test_a_run_being_prepared_shows_only_under_its_own_checkout(self):
        record = dict(state='preparing', checkout='/work/example', operation='Nightly', started_at='2026-12-20T08:00:00+00:00')
        self.assertTrue(headline(with_live_runs([], [record], self.PROJECT))['preparing'])
        self.assertEqual(with_live_runs([], [dict(record, checkout='/work/other')], self.PROJECT), [])


if __name__ == '__main__':
    unittest.main()

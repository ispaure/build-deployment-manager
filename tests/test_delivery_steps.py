# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""A run whose build and checks passed but whose delivery fell short reads as Passed*, not failed.

The fixture has the shape of a saved build-and-install run: set-up and code checks (inspect),
tests, builds, a delivery tool set-up step shown under delivery but with effect build, and per
device a ready check (inspect, kind connection) before its install. Nothing runs: plans and
results are written as saved records.
"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock

from build_manager import Phase, Plan
from build_manager.delivery_steps import PARTIAL, build_passed, delivery_steps, display, succeeded

IPAD, DUO = '00008027-001511563611002E', '00008160-001E79182260000A'
INSTALL = ('python', '-m', 'build_manager.device_install', 'install', 'ios')


def plan(root='/tmp/fixture'):
    root = str(root)
    phases = [Phase('test-structure', ('true',), root, effect='inspect', kind='setup'),
              Phase('portable.unit', ('true',), root, effect='test', kind='test'),
              Phase('verify-retail', ('true',), root, effect='inspect', kind='inspect'),
              Phase('build-device', ('true',), root, effect='build', kind='build'),
              Phase('delivery-tool', ('true',), root, effect='build', kind='setup', label='Set up the upload tool'),
              Phase('upload', ('true',), root, effect='upload', kind='upload', dependencies=('build-device', 'portable.unit'),
                    label='Upload to testers')]
    for index, (device, name) in enumerate(((DUO, 'iPhone Duo'), (IPAD, 'YAGI-IPAD')), 1):
        phases += [Phase(f'ready-{index}', ('true', '--device', device), root, effect='inspect', kind='connection',
                         dependencies=('build-device',), label='Connect to ' + name),
                   Phase(f'install-{index}', (*INSTALL, '--device', device), root, effect='deploy', kind='device',
                         dependencies=('build-device', 'portable.unit', f'ready-{index}'), label='Install on ' + name)]
    journey = dict(schema=1, goal='deliver', platforms=dict(ios=['portable.unit']), destinations={
        'ios-device': dict(identity='Development devices', platforms=['ios'], steps=['install-1', 'install-2'],
                           recipients={DUO: dict(label='iPhone Duo', steps=['ready-1', 'install-1']),
                                       IPAD: dict(label='YAGI-IPAD', steps=['ready-2', 'install-2'])}),
        'testers': dict(identity='Testers', platforms=['ios'], steps=['upload'])})
    return Plan('Fixture', 'Build and install', {}, tuple(phases), root + '/workspace', effect='deploy', journey=journey)


def rows(**changes):
    """Every step passed, then ``changes`` ({step: status or (status, exit_code)})."""
    found = []
    for phase in plan().phases:
        value = changes.get(phase.id.replace('-', '_').replace('.', '_'), 'passed')
        status, code = value if isinstance(value, tuple) else (value, 0 if value == 'passed' else None)
        found.append(dict(id=phase.id, status=status, required=True, exit_code=code))
    return found


# The example run: everything passed but the iPad was away (its ready check exited 75).
AWAY = dict(ready_2=('failed', 75), install_2='skipped')


class DefinitionTests(unittest.TestCase):
    def test_delivery_steps_are_deliveries_connections_and_journey_steps(self):
        steps = delivery_steps(plan().data())
        self.assertEqual(steps, {'upload', 'ready-1', 'install-1', 'ready-2', 'install-2'})
        self.assertEqual(delivery_steps(plan()), steps)  # a Plan or its saved data
        # A step a destination lists is a delivery whatever its effect.
        data = plan().data()
        data['journey']['destinations']['testers']['steps'].append('verify-retail')
        self.assertIn('verify-retail', delivery_steps(data))

    def test_an_away_device_leaves_the_build_passed(self):
        self.assertTrue(build_passed(plan().data(), rows(**AWAY)))
        self.assertTrue(build_passed(plan().data(), rows(upload='failed')))

    def test_a_failed_code_check_still_fails_the_build(self):
        # A real inspect step that failed is part of the build, unlike the ready check beside it.
        self.assertFalse(build_passed(plan().data(), rows(verify_retail='failed', **AWAY)))
        self.assertFalse(build_passed(plan().data(), rows(test_structure='failed')))

    def test_a_failed_delivery_tool_set_up_fails_the_build(self):
        # Review shows it under delivery, but its effect is build, so the build did not pass.
        self.assertFalse(build_passed(plan().data(), rows(delivery_tool='failed')))
        self.assertEqual(display(plan().data(), rows(delivery_tool='failed'), 'failed')['display_status'], 'failed')

    def test_a_failed_hosted_check_launch_fails_the_build(self):
        # dispatch launches hosted checks: those are tests, not a delivery.
        data = plan().data()
        data['phases'] = [*data['phases'], dict(id='hosted-checks', effect='dispatch', kind='test')]
        self.assertNotIn('hosted-checks', delivery_steps(data))
        self.assertFalse(build_passed(data, rows() + [dict(id='hosted-checks', status='failed', required=True)]))

    def test_no_build_steps_is_no_passed_build(self):
        self.assertFalse(build_passed(plan().data(), [row for row in rows() if row['id'] in delivery_steps(plan())]))


class DisplayTests(unittest.TestCase):
    def test_all_passed_reads_passed(self):
        self.assertEqual(display(plan().data(), rows(), 'passed'),
                         dict(build_passed=True, display_status='passed', display_note=''))

    def test_a_missed_device_reads_passed_star_with_what_was_not_installed(self):
        shown = display(plan().data(), rows(**AWAY), 'failed')
        self.assertEqual(shown, dict(build_passed=True, display_status=PARTIAL,
                                     display_note='Not installed on YAGI-IPAD (unreachable); install pending'))
        shown = display(plan(), rows(upload='failed'), 'failed')
        self.assertEqual((shown['display_status'], shown['display_note']), (PARTIAL, 'Upload to testers failed'))
        # A ready check that failed for another reason is not a pending install, but still only a delivery.
        shown = display(plan().data(), rows(ready_2=('failed', 1), install_2='skipped'), 'failed')
        self.assertEqual((shown['display_status'], shown['display_note']), (PARTIAL, 'Connect to YAGI-IPAD failed'))

    def test_a_real_failure_reads_failed(self):
        for failure in (dict(portable_unit='failed', install_1='skipped', install_2='skipped'),
                        dict(verify_retail='failed', **AWAY), dict(build_device='timeout')):
            shown = display(plan().data(), rows(**failure), 'failed')
            self.assertEqual((shown['build_passed'], shown['display_status'], shown['display_note']),
                             (False, 'failed', ''))

    def test_unknown_cancelled_and_awaiting_review_are_never_passed_star(self):
        for status in ('unknown', 'cancelled', 'awaiting_review'):
            self.assertEqual(display(plan().data(), rows(**AWAY), status)['display_status'], status)
        # A delivery whose outcome is open keeps the run failed: check it before calling it delivered.
        self.assertEqual(display(plan().data(), rows(upload='unknown'), 'failed')['display_status'], 'failed')


class SavedRunTests(unittest.TestCase):
    """The example run's records, saved before reports recorded pending installs."""

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.run = Path(folder.name) / 'run'
        self.run.mkdir()
        self.save(rows(**AWAY))

    def save(self, phases, status='failed'):
        (self.run / 'plan.json').write_text(json.dumps(plan(self.run.parent).data()))
        (self.run / 'result.json').write_text(json.dumps(dict(
            schema=1, project='Fixture', operation='Build and install', status=status, plan_identity='i',
            started_at='2026-12-30T23:53:38+00:00', phases=phases)))

    def test_saved_run_says_the_build_passed_and_its_installs_are_pending(self):
        from build_manager.retained_delivery import saved_run
        self.assertEqual(saved_run(self.run), dict(status='failed', outcome='install_pending', build_passed=True,
                                                   failed_steps=['ready-2'], plan_identity='i'))
        self.save(rows(verify_retail='failed', **AWAY))
        facts = saved_run(self.run)
        self.assertEqual((facts['build_passed'], facts['outcome']), (False, ''))

    def test_history_status_and_activity_read_passed_star(self):
        from build_manager.api import summarize_run_report
        from build_manager.history import progress, saved_row
        from build_manager.run_activity import describe
        report = json.loads((self.run / 'result.json').read_text())
        facts = progress(report, self.run)
        self.assertEqual({key: facts[key] for key in ('pending_installs', 'outcome', 'build_passed', 'display_status',
                                                      'display_note')},
                         dict(pending_installs=['YAGI-IPAD'], outcome='install_pending', build_passed=True,
                              display_status=PARTIAL,
                              display_note='Not installed on YAGI-IPAD (unreachable); install pending'))
        text, detail = describe(dict(status='failed', **facts))
        self.assertEqual(text, 'Completed* · install pending · YAGI-IPAD')
        self.assertEqual(detail, 'The build passed. Not installed on YAGI-IPAD (unreachable); install pending. '
                                 'Run build-manager install-pending --confirm once it is unlocked.')
        summary = summarize_run_report(report, self.run)
        self.assertEqual({key: summary[key] for key in ('status', 'outcome', 'build_passed', 'display_status')},
                         dict(status='failed', outcome='install_pending', build_passed=True, display_status=PARTIAL))
        self.assertTrue(succeeded(saved_row(self.run / 'result.json')))
        self.save(rows(portable_unit='failed', install_1='skipped', install_2='skipped'))
        report = json.loads((self.run / 'result.json').read_text())
        self.assertEqual(progress(report, self.run)['display_status'], 'failed')
        self.assertTrue(describe(dict(status='failed', **progress(report, self.run)))[0].startswith('Failed'))
        self.assertEqual(summarize_run_report(report, self.run)['display_status'], 'failed')

    def test_install_latest_takes_packages_from_a_run_whose_build_passed(self):
        from build_manager import latest_install
        package = dict(app='io.example.walk', platform='ios', file='Walk.ipa', sha256='s', name='Walk.ipa')
        registry = SimpleNamespace(read=lambda: dict(projects=dict(walk=dict(name='Walk'))))
        entry = dict(id=IPAD, label='YAGI-IPAD', platform='ios')
        runs = [dict(path='broken/result.json', status='failed', build_passed=False),
                dict(path='partial/result.json', status='failed', build_passed=True)]
        with mock.patch.object(latest_install, 'device_packages', return_value=[package]) as packages, \
                mock.patch.object(latest_install, 'signing_issue', return_value=''), \
                mock.patch('build_manager.device_inventory.install_history', return_value=[]):
            row = latest_install.kept_row(registry, entry, 'io.example.walk', keys=['walk'], runs=lambda r, k: runs)
        self.assertEqual([call.args[0] for call in packages.call_args_list], ['partial/result.json'])
        self.assertEqual(row['kept_run'], 'partial')


class ViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        QApplication.instance() or QApplication([])

    def test_home_counts_passed_star_as_a_success(self):
        from build_manager.home_ui import RESULT_ORDER, last_run_state, last_run_text, last_success, success_rate
        partial = dict(status='failed', display_status=PARTIAL, started_at='2026-12-30T23:53:38+00:00')
        failed = dict(status='failed', display_status='failed', started_at='2026-12-30T22:00:00+00:00')
        rows = [partial, failed]
        self.assertEqual(last_run_text(last_run_state(rows), rows), 'Completed*')
        self.assertIs(last_success(rows), partial)
        from datetime import datetime, timezone
        self.assertEqual(success_rate(rows, now=datetime(2026, 12, 31, tzinfo=timezone.utc)), (2, 1))
        self.assertLess(RESULT_ORDER['failed'], RESULT_ORDER[PARTIAL])
        self.assertLess(RESULT_ORDER[PARTIAL], RESULT_ORDER['passed'])

    def test_history_lists_passed_star_as_completed_with_its_note(self):
        from build_manager.history_ui import RunHistoryView
        view = RunHistoryView()
        self.addCleanup(view.deleteLater)
        view.set_rows([dict(path='/runs/a/result.json', status='failed', display_status=PARTIAL,
                            display_note='Not installed on YAGI-IPAD (unreachable); install pending'),
                       dict(path='/runs/b/result.json', status='failed', display_status='failed')])
        items = {view.tree.topLevelItem(i).text(2): view.tree.topLevelItem(i) for i in range(2)}
        self.assertEqual(set(items), {'Completed*', 'Failed'})
        self.assertEqual(items['Completed*'].text(4), 'Finish delivery')
        self.assertIn('Not installed on YAGI-IPAD', items['Completed*'].toolTip(2))
        view.filter.setCurrentIndex(view.filter.findData('completed'))
        self.assertEqual([item.isHidden() for item in (items['Completed*'], items['Failed'])], [False, True])

    def test_run_summary_badge_reads_passed_star_passed_or_failed(self):
        from build_manager.run_summary_ui import RunSummaryView
        view = RunSummaryView()
        self.addCleanup(view.deleteLater)
        fixture = plan()

        def show(outcome, **changes):
            facts = {row['id']: row for row in rows(**changes)}
            view.present(fixture, facts, outcome=outcome, cancelling=False, run_timing='', total_steps=len(facts))
            return view.badge.text(), view.workflow_action.text()

        badge, action = show('failed', **AWAY)
        self.assertEqual(badge, 'Passed*')
        self.assertIn('Not installed on YAGI-IPAD (unreachable); install pending', action)
        self.assertIn('build-manager install-pending --confirm', action)
        self.assertIn('Development devices: partly delivered', view.destinations.text())
        self.assertEqual(show('passed')[0], 'Passed')
        badge, action = show('failed', verify_retail='failed', **AWAY)
        self.assertEqual(badge, 'Failed')
        self.assertTrue(action.startswith('This run did not finish successfully'))


class SummaryTests(unittest.TestCase):
    def test_a_destination_with_some_installs_done_is_partial(self):
        from build_manager.journeys import outcomes
        self.assertEqual(dict(outcomes(plan(), rows(**AWAY))),
                         {'ios': 'passed', 'Development devices': 'partial', 'Testers': 'passed'})
        self.assertEqual(dict(outcomes(plan(), rows(install_1='skipped', **AWAY)))['Development devices'], 'skipped')
        self.assertEqual(dict(outcomes(plan(), rows(install_1='unknown', **AWAY)))['Development devices'], 'unknown')

    def test_fleet_reads_passed_star_when_only_deliveries_fell_short(self):
        from build_manager.fleet import fleet_display, fleet_status
        results = [dict(status='passed'), dict(status='failed', display_status=PARTIAL)]
        self.assertEqual((fleet_status(results), fleet_display(results)), ('failed', PARTIAL))
        results.append(dict(status='failed', display_status='failed'))
        self.assertEqual(fleet_display(results), 'failed')
        self.assertEqual(fleet_display([dict(status='passed')]), 'passed')


if __name__ == '__main__':
    unittest.main()

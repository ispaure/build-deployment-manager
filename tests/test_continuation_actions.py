# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Partial delivery guidance keeps failed and unknown branches explicit."""
from copy import deepcopy
import unittest

from build_manager.continuation_actions import continuation_guidance, continuation_label


class ContinuationActionTests(unittest.TestCase):
    def report(self):
        return dict(status='failed', plan_identity='a' * 64, phases=[
            dict(id='android-check', status='failed', effect='test'),
            dict(id='android-delivery', status='skipped', effect='upload'),
            dict(id='ios-ready', status='awaiting_review', effect='upload'),
            dict(id='other-delivered', status='passed', effect='deploy')])

    def test_partial_delivery_is_visible_without_changing_aggregate_or_inputs(self):
        report = self.report(); before = deepcopy(report)
        guidance = continuation_guidance(report, '/tmp/retained run')
        self.assertEqual(guidance['completed_actions'], ['other-delivered'])
        self.assertEqual(guidance['pending_actions'], ['ios-ready'])
        self.assertEqual(guidance['failed_steps'], ['android-check', 'android-delivery'])
        self.assertEqual(continuation_label(report), 'Continue ready delivery…')
        action = next(row for row in guidance['next_actions'] if row['id'] == 'continue-ready')
        self.assertEqual(action['argv'][-2:], ['--approve-step', 'ios-ready'])
        self.assertIn('--no-retry-failed', action['argv'])
        self.assertNotIn('android-delivery', action['argv'])
        self.assertEqual(report, before)

    def test_a_paused_run_offers_retiring_it_with_its_project_id_and_exact_path(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from build_manager.continuation_actions import retire_argv
        with TemporaryDirectory() as temp:
            output = Path(temp) / 'paused run'
            output.mkdir()
            report = dict(self.report(), project='Display Name')
            retire = next(row for row in continuation_guidance(report, output)['next_actions'] if row['id'] == 'retire')
            self.assertEqual(retire['argv'], ['build-manager', 'storage', '--project', 'Display Name',
                                              '--retire-workflow', str(output.resolve()), '--confirm'])
            (output / 'plan.json').write_text(json.dumps(dict(adapter=dict(project_id='org.example.game'))))
            self.assertEqual(retire_argv(report, output)[2:4], ['--project', 'org.example.game'])
            # A run with nothing pending, or already retired, offers no retirement here.
            done = dict(report, phases=[dict(id='x', status='failed', effect='test')])
            self.assertFalse(any(row['id'] == 'retire' for row in continuation_guidance(done, output)['next_actions']))
            retired = dict(report, retirement=dict(at='t', reason='r'))
            self.assertEqual(continuation_guidance(retired, output)['next_actions'], [])

    def test_unknown_action_is_never_suggested_for_approval(self):
        report = self.report(); report['phases'][0]['status'] = 'unknown'
        report['status'] = 'unknown'
        self.assertEqual(continuation_label(report), 'Continue independent steps…')
        guidance = continuation_guidance(report, '/tmp/run')
        self.assertEqual(guidance['unknown_steps'], ['android-check'])
        self.assertIn('reconciliation', guidance['warning'])
        self.assertTrue(all('android-check' not in row['argv'] for row in guidance['next_actions']))

    def test_retired_and_active_runs_offer_no_execution_actions(self):
        for changes in [dict(retirement={'reason': 'retired'}), dict(status='running'), dict(status='queued')]:
            report = self.report(); report.update(changes)
            self.assertEqual(continuation_guidance(report, '/tmp/run')['next_actions'], [])


class ApprovalFormTests(unittest.TestCase):
    def test_naming_a_step_in_both_approval_forms_says_which_form_to_use(self):
        import sys
        from tempfile import TemporaryDirectory
        from build_manager.api import run_plan
        from build_manager.models import Phase, Plan
        with TemporaryDirectory() as temp:
            plan = Plan('Approval fixture', 'test', {}, (Phase('ios-ready', (sys.executable, '-c', 'pass'), temp),),
                        temp + '/workspace')
            with self.assertRaises(ValueError) as refused:
                run_plan(plan, temp + '/run', resume=True, confirmed=True,
                         approval_identities={'ios-ready': 'a' * 64}, approve_steps=['ios-ready'])
        message = str(refused.exception)
        self.assertIn('ios-ready is named by both --approve-step and --approval-identity', message)
        self.assertIn('Use --approve-step STEP', message)
        self.assertIn('the form status lists in next_actions', message)
        self.assertIn('--approval-identity STEP=SHA256', message)

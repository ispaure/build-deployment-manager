# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""A step that does not allow skips fails when a test skips, so a gate never passes with checks unrun."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from build_manager import Executor, Phase, Plan
from build_manager.test_route import validate

JUNIT = ('<testsuite name="games"><testcase classname="games" name="renders"/>'
         '<testcase classname="games" name="cat swap"><skipped message="Node is not installed"/></testcase>'
         '</testsuite>')


class SkippedTestsTests(unittest.TestCase):
    def run_step(self, policy, expected=()):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            report = root / 'games.xml'
            script = f'from pathlib import Path; Path({str(report)!r}).write_text({JUNIT!r})'
            phase = Phase('games', (sys.executable, '-B', '-c', script), str(root), artifacts=(str(report),),
                          artifact_types={str(report): 'junit'}, skipped_tests=policy,
                          expected_skips=tuple(expected))
            plan = Plan('Fixture', 'Test', {}, (phase,), str(root / 'workspace'))
            return Executor().run(plan, root / 'run')

    def test_a_skip_fails_a_step_that_does_not_allow_skips(self):
        allowed = self.run_step('allow')
        self.assertEqual(allowed['status'], 'passed')
        refused = self.run_step('fail')
        self.assertEqual(refused['status'], 'failed')
        self.assertIn('1 test(s) skipped', refused['phases'][0]['error'])
        self.assertIn('Node is not installed', refused['phases'][0]['error'])

    def test_expected_skips_do_not_count_and_any_other_skip_still_fails(self):
        self.assertEqual(self.run_step('fail', [r'not a git checkout', r'Node is not \w+'])['status'], 'passed')
        refused = self.run_step('fail', [r'not a git checkout'])
        self.assertEqual(refused['status'], 'failed')
        self.assertIn('does not allow these skips: Node is not installed', refused['phases'][0]['error'])
        with self.assertRaisesRegex(ValueError, 'only when skipped tests fail'):
            Phase('games', ('python',), '.', expected_skips=('git',))
        with self.assertRaisesRegex(ValueError, 'not a regular expression'):
            Phase('games', ('python',), '.', skipped_tests='fail', expected_skips=('(',))
        phase = Phase('games', ('python',), '.', skipped_tests='fail', expected_skips=('git',))
        plan = Plan('Fixture', 'Test', {}, (phase,), '.')
        self.assertEqual(Plan.from_data(plan.data()).phases[0].expected_skips, ('git',))
        self.assertNotIn('expected_skips', Plan('Fixture', 'Test', {}, (Phase('a', ('python',), '.'),), '.').data()['phases'][0])
        route = dict(group='all', runner=['python', '{directory}'], report_args=['--junit', '{junit}'],
                     interpreters={'python': 'python3'}, source=['tests'], skipped_tests='fail',
                     expected_skips=['requires a git checkout'])
        capabilities = dict(platforms=['host'], operations=['Test'])
        self.assertEqual(validate(dict(test_route=route), capabilities)['expected_skips'], ['requires a git checkout'])
        with self.assertRaisesRegex(ValueError, 'test_route.expected_skips'):
            validate(dict(test_route=dict(route, skipped_tests='allow')), capabilities)

    def test_the_policy_is_declared_by_the_route_and_omitted_from_older_plan_data(self):
        with self.assertRaisesRegex(ValueError, 'allow or fail'):
            Phase('games', ('python',), '.', skipped_tests='sometimes')
        phase = Phase('games', ('python',), '.')
        plan = Plan('Fixture', 'Test', {}, (phase,), '.')
        self.assertNotIn('skipped_tests', plan.data()['phases'][0])
        route = dict(group='all', runner=['python', '{directory}'], report_args=['--junit', '{junit}'],
                     interpreters={'python': 'python3'}, source=['tests'])
        capabilities = dict(platforms=['host'], operations=['Test'])
        self.assertEqual(validate(dict(test_route=route), capabilities)['skipped_tests'], 'allow')
        self.assertEqual(validate(dict(test_route=dict(route, skipped_tests='fail')), capabilities)['skipped_tests'], 'fail')
        with self.assertRaisesRegex(ValueError, 'skipped_tests'):
            validate(dict(test_route=dict(route, skipped_tests='warn')), capabilities)


if __name__ == '__main__':
    unittest.main()

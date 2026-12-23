# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Actual Qt-to-CLI execution for a harmless second project, without Logistics."""
import json
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import sys
import subprocess
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication, QMessageBox

from build_manager import Phase, Plan
from build_manager.ui import ManagerPanel


class OtherProject:
    platforms = ('example',)
    operations = ('Test',)
    description = 'Synthetic second-project adapter; no cloud dependencies'
    interpreter = sys.executable
    runner_directory = Path(__file__).resolve().parents[1]

    def __init__(self, root, *, effect='test', code='print("real UI subprocess")'):
        self.results_directory = root / 'results'
        self.root, self.effect, self.code = root, effect, code

    def backend_options(self, target, operation='Test'):
        return ('Local fixture',)

    def make_plan(self, *args, **kwargs):
        return Plan('Other project', 'Test', {'revision': 'fixture'},
                    (Phase('example', (sys.executable, '-c', self.code), str(self.root)),),
                    str(self.root / 'workspace'), effect=self.effect)


class ManagerUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = TemporaryDirectory(prefix='manager-ui-')
        self.addCleanup(temporary.cleanup)
        # Closing a panel cancels its asynchronous history reads; completion
        # arrives later. Windows forbids deleting result.json while a reader
        # still owns it, unlike POSIX unlink. Finish readers before the fixture.
        self.addCleanup(lambda: self.assertTrue(QThreadPool.globalInstance().waitForDone(5000)))
        self.root = Path(temporary.name).resolve()  # macOS temp folders sit under a symlink

    def test_idle_panel_and_application_shutdown_exit_cleanly(self):
        code = '''from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from PySide6.QtWidgets import QApplication
from build_manager.ui import ManagerPanel
app=QApplication([])
with TemporaryDirectory() as folder:
 project=SimpleNamespace(platforms=('fixture',),operations=('Test',),description='Fixture',
  runner_directory=Path.cwd(),results_directory=Path(folder),backend_options=lambda *_:('Local',))
 panel=ManagerPanel(project)
 panel.close()
 app.processEvents()
 app.shutdown()
'''
        result = subprocess.run([sys.executable, '-c', code], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def inspect(self, panel):
        panel.request_plan_preparation()
        deadline = time.monotonic()+5
        while panel.preparing:
            self.app.processEvents()
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.005)

    def finish(self, panel):
        deadline = time.monotonic() + 10
        while not (panel.result and panel.result.is_file()
                   and panel.process.state() == panel.process.ProcessState.NotRunning):
            self.app.processEvents()
            if time.monotonic() > deadline:
                panel.process.kill()
                panel.process.waitForFinished(1000)
                self.fail('UI did not complete its real subprocess')
            time.sleep(.01)
        return json.loads(panel.result.read_text())

    def test_ui_runs_reviewed_second_project_plan_and_shows_actual_result(self):
        panel = ManagerPanel(OtherProject(self.root))
        self.inspect(panel)
        self.assertTrue(panel.start.isEnabled())
        panel.run_plan()
        report = self.finish(panel)
        self.assertEqual(report['status'], 'passed')
        self.assertIn('real UI subprocess', panel.preview.toPlainText())
        self.assertIn('passed', panel.status.text())
        panel.close()

    def test_registered_tmp_layout_writes_gui_run_and_command_snapshot_together(self):
        from build_manager.bridge import ProjectBridge
        from build_manager.onboarding import scaffold
        from build_manager.registry import Registry
        checkout = self.root / 'consumer'
        checkout.mkdir()
        scaffold(checkout, 'Consumer', 'fixture.layout', [sys.executable, '-c', "print('GUI fixture log')"])
        registry = Registry(self.root / 'registry')
        key = registry.add(checkout)
        registry.set_results_layout(key, 'tmp')
        panel = ManagerPanel(ProjectBridge(registry, key))
        self.addCleanup(panel.close)
        self.inspect(panel)
        self.assertTrue(panel.start.isEnabled(), panel.status.text())
        directory = checkout.resolve() / 'tmp/build-manager/runs'
        self.assertEqual(Path(panel.plan.workspace).parent, directory)
        panel.run_plan()
        self.assertEqual(self.finish(panel)['status'], 'passed')
        self.assertEqual(panel.result.parent.parent, directory)
        self.assertRegex(panel.result.parent.name, r'^\d{8}-\d{6}-[a-z0-9-]+-[0-9a-f]{8}$')
        self.assertTrue((checkout / 'tmp/build-manager/README.md').is_file())
        # Only run and source-capture folders are visible; the staged plan is hidden.
        self.assertTrue(all(item.is_dir() for item in directory.iterdir() if not item.name.startswith('.')))
        self.assertIn('GUI fixture log', panel.preview.toPlainText())
        self.assertFalse((checkout / 'test-results').exists())

    def test_compact_runner_shows_live_case_in_the_results_model(self):
        code = '''
from pathlib import Path
import time
from build_manager.test_progress import emit_test_progress
emit_test_progress('test_finished', name='observed', classname='Fixture',
                   file='fixture.py', status='passed', seconds=.125)
deadline = time.monotonic() + 6
while not Path('continue').exists():
    assert time.monotonic() < deadline, 'UI did not receive the live case'
    time.sleep(.01)
'''
        panel = ManagerPanel(OtherProject(self.root, code=code))
        self.addCleanup(panel.close)
        self.inspect(panel)
        panel.run_plan()
        cases = ()
        deadline = time.monotonic() + 5
        while not cases:
            self.app.processEvents()
            cases = panel.run_view.facts['example'].get('live_tests', ())
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        self.assertEqual(panel.run_view.facts['example']['status'], 'running')
        self.assertEqual(cases[0]['name'], 'observed')
        self.assertEqual(cases[0]['seconds'], .125)
        (self.root / 'continue').touch()
        self.assertEqual(self.finish(panel)['status'], 'passed')

    def test_runner_imports_pinned_dependency_without_pythonpath(self):
        source = (Path(__file__).resolve().parents[1] / 'src')
        code = ('from pathlib import Path; import sys; '
                f'assert Path.cwd().resolve() == Path({str(self.root)!r}).resolve(); '
                'assert "commonUtils" not in sys.modules; '
                'print("isolated fixture phase")')
        panel = ManagerPanel(OtherProject(self.root, code=code))
        self.addCleanup(panel.close)
        self.inspect(panel)
        from PySide6.QtCore import QProcessEnvironment
        environment = QProcessEnvironment.systemEnvironment()
        environment.remove('PYTHONPATH')
        environment.remove('PYTHONHOME')
        panel.process.setProcessEnvironment(environment)
        self.assertEqual(Path(panel.process.workingDirectory()), source)
        panel.run_plan()
        report = self.finish(panel)
        self.assertEqual(report['status'], 'passed', panel.preview.toPlainText())
        from build_manager.identity import checkout_identity
        self.assertEqual(report['engine']['commonUtils'], checkout_identity(source.parent / 'vendor' / 'commonUtils'))
        self.assertIn('isolated fixture phase', panel.preview.toPlainText())

    def test_startup_traceback_is_visible_and_redacted_without_running_a_step(self):
        from build_manager.redaction import Redactor
        panel = ManagerPanel(OtherProject(self.root, code='raise AssertionError("must not run")'))
        self.addCleanup(panel.close)
        self.inspect(panel)
        # Fail at module import, before CLI parsing or any phase execution.
        package = self.root / 'build_manager'
        package.mkdir()
        (package / '__init__.py').write_text('raise RuntimeError("startup fixture private-token-value")\n')
        panel.process.setWorkingDirectory(str(self.root))
        panel.redact = Redactor(['private-token-value'])
        panel.run_plan()
        deadline = time.monotonic() + 10
        while panel.cancel.isEnabled():
            self.app.processEvents()
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        self.assertFalse(panel.result.parent.exists())
        self.assertIn('RuntimeError: startup fixture', panel.run_view.outcome_view.message.text())
        self.assertIn('Traceback', panel.preview.toPlainText())
        self.assertNotIn('private-token-value', panel.preview.toPlainText())
        self.assertNotIn('private-token-value', panel.run_view.outcome_view.message.text())
        self.assertTrue(all(fact['status'] == 'queued' for fact in panel.run_view.facts.values()))

    def test_finished_drains_pending_stderr_before_reporting_missing_result(self):
        panel = ManagerPanel(OtherProject(self.root))
        self.addCleanup(panel.close)
        panel.result = self.root / 'missing' / 'result.json'
        with patch.object(panel.process, 'readAllStandardError',
                          return_value=b'ModuleNotFoundError: synthetic missing dependency\n'):
            panel.finished(1)
        self.assertIn('ModuleNotFoundError: synthetic missing dependency', panel.run_view.outcome_view.message.text())

    def test_new_launch_clears_previous_startup_stderr(self):
        panel = ManagerPanel(OtherProject(self.root))
        self.addCleanup(panel.close)
        self.inspect(panel)
        panel.session.stderr = 'old startup failure'
        panel.run_plan()
        self.assertEqual(panel.session.stderr, '')
        self.assertEqual(self.finish(panel)['status'], 'passed')

    def test_declined_confirmation_launches_nothing(self):
        panel = ManagerPanel(OtherProject(self.root, effect='upload'))
        panel.goal.setCurrentIndex(panel.goal.findData('advanced'))
        self.inspect(panel)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.No):
            panel.run_plan()
        self.assertIsNone(panel.result)
        self.assertFalse((self.root / 'results').exists())
        panel.close()

    def test_ui_cancellation_propagates_to_child_and_retains_cancelled_result(self):
        panel = ManagerPanel(OtherProject(self.root, code='import time; time.sleep(30)'))
        self.inspect(panel)
        panel.run_plan()
        deadline = time.monotonic() + 5
        while panel.process.state() == panel.process.ProcessState.Starting:
            self.app.processEvents()
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        # Wait for the generic CLI's signal handlers and first report.
        while not panel.result.is_file():
            self.app.processEvents()
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        panel.cancel_operation()
        self.assertEqual(self.finish(panel)['status'], 'cancelled')
        panel.close()


    def test_preflight_process_error_is_visible_without_starting_work(self):
        import subprocess
        panel=ManagerPanel(OtherProject(self.root))
        with patch.object(panel.project,'make_plan',side_effect=subprocess.CalledProcessError(3,['synthetic-read-only-preflight'])):
            self.inspect(panel)
        self.assertIsNone(panel.plan)
        self.assertFalse(panel.start.isEnabled())
        self.assertIn('synthetic-read-only-preflight',panel.status.text())

    def test_project_supplied_option_reaches_actual_cli_and_results_opening(self):
        from PySide6.QtGui import QDesktopServices
        project = OtherProject(self.root)
        project.run_options = {'extra_probe': dict(label='Synthetic extra probe', default=True)}
        original = project.make_plan
        def make_plan(*args, **kwargs):
            self.assertNotIn('include_ipad', kwargs)
            project.code = 'print("extra enabled")' if kwargs['extra_probe'] else 'raise SystemExit(2)'
            return original(*args, **kwargs)
        project.make_plan = make_plan
        panel = ManagerPanel(project)
        self.inspect(panel)
        panel.run_plan()
        self.assertEqual(self.finish(panel)['status'], 'passed')
        self.assertIn('extra enabled', panel.preview.toPlainText())
        with patch.object(QDesktopServices, 'openUrl', return_value=True) as opened:
            panel.open_results.click()
            self.assertEqual(Path(opened.call_args.args[0].toLocalFile()), panel.result.parent)
        panel.close()

    def test_custom_secret_environment_redacts_review_before_execution(self):
        project=OtherProject(self.root)
        project.secret_environment=('SECOND_PROJECT_SECRET',)
        original=project.make_plan
        def make_plan(*args,**kwargs):
            from dataclasses import replace
            plan=original(*args,**kwargs)
            return replace(plan, source={'synthetic':os.environ['SECOND_PROJECT_SECRET']},secret_environment=project.secret_environment)
        project.make_plan=make_plan
        with patch.dict(os.environ,{'SECOND_PROJECT_SECRET':'synthetic-private-example'}):
            panel=ManagerPanel(project)
            self.inspect(panel)
            self.assertNotIn('synthetic-private-example',panel.preview.toPlainText())
            self.assertTrue(panel.start.isEnabled())
            panel.close()

    def test_plan_preparation_keeps_event_loop_responsive_and_rejects_stale_selection(self):
        from PySide6.QtCore import QTimer
        from threading import Event
        project=OtherProject(self.root)
        original=project.make_plan
        release = Event()
        entered = Event()
        def slow(*args,**kwargs):
            entered.set()
            if not release.wait(5):
                raise RuntimeError('Test did not release the planning worker.')
            return original(*args,**kwargs)
        project.make_plan=slow
        panel=ManagerPanel(project)
        ticks=[]
        timer=QTimer();timer.setInterval(10);timer.timeout.connect(lambda:ticks.append(True));timer.start()
        try:
            panel.request_plan_preparation()
            self.assertTrue(panel.preparing)
            admission_deadline = time.monotonic() + 3
            while not entered.is_set():
                self.app.processEvents()
                self.assertLess(time.monotonic(), admission_deadline)
                time.sleep(.005)
            # Programmatic changes cannot install a plan for the previous selection.
            panel.revision.setText('different revision')
            deadline=time.monotonic()+3
            # Hold the worker until the UI proves responsive, rather than race
            # a short sleep against layout/font initialization on a busy host.
            while len(ticks) <= 3:
                self.app.processEvents()
                self.assertTrue(panel.preparing)
                self.assertLess(time.monotonic(),deadline)
                time.sleep(.005)
            release.set()
            while panel.preparing:
                self.app.processEvents();self.assertLess(time.monotonic(),deadline);time.sleep(.005)
            self.assertGreater(len(ticks),3)
            self.assertIsNone(panel.plan)
            self.assertFalse(panel.start.isEnabled())
            self.assertIn('Choices or settings changed',panel.status.text())
        finally:
            release.set()
            timer.stop()
            panel.close()

    def test_invalid_or_missing_result_and_nonzero_exit_cannot_show_success(self):
        cases=[None, '{broken', '[]', '{"status":"passed","phases":[]}', '{"status":"passed","phases":[null]}']
        for index,contents in enumerate(cases):
            with self.subTest(contents=contents):
                panel=ManagerPanel(OtherProject(self.root))
                panel.result=self.root/('result'+str(index)+'.json')
                if contents is not None:panel.result.write_text(contents)
                panel.finished(2)
                self.assertTrue(panel.status.text().startswith('failed;'))
                self.assertIn('could not be verified',panel.preview.toPlainText())
                panel.close()

    def test_invalid_project_result_is_a_preparation_error(self):
        project=OtherProject(self.root)
        project.make_plan=lambda *a,**k:None
        panel=ManagerPanel(project)
        self.inspect(panel)
        self.assertIsNone(panel.plan)
        self.assertIn('did not return an operation plan',panel.status.text())
        self.assertFalse(panel.start.isEnabled())
        panel.close()

    def test_abnormal_exit_cannot_display_a_passing_report(self):
        from PySide6.QtCore import QProcess
        panel=ManagerPanel(OtherProject(self.root))
        panel.result=self.root/'crashed.json'
        panel.result.write_text('{"status":"passed","phases":[]}')
        panel.finished(0,QProcess.ExitStatus.CrashExit)
        self.assertTrue(panel.status.text().startswith('failed;'))
        self.assertIn('crashed',panel.preview.toPlainText())
        panel.close()

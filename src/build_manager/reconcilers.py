# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Settle unknown outcomes of Manager-owned steps whose effect can be checked or safely repeated.

A step whose outcome is unknown is never repeated automatically. For the Manager's own
device installs (``python -m build_manager.device_install install ...``), repeating is safe:
the same bytes are installed in place and the app keeps its data. Their reconciler reads the
device and returns ``passed`` with proof, or ``not-performed`` so the install runs again.
Steps with no reconciler here (provider uploads, project commands) still need their provider
checked by hand. ``resume --reconcile`` and the History continuation use this module.
"""
from dataclasses import dataclass

MODULE = 'build_manager.device_install'


@dataclass(frozen=True)
class DeviceInstall:
    platform: str
    device: str
    package: str
    receipt: str
    identity: str | None

    def __call__(self):
        from . import device_install
        return device_install.reconcile(self.platform, self.device, self.package, self.receipt, self.identity)


def step_reconciler(phase):
    """The reconciler for one planned step, or None when the Manager cannot settle it."""
    argv = list(phase.argv)
    for index in range(len(argv) - 2):
        if argv[index] == '-m' and argv[index + 1] == MODULE and argv[index + 2] == 'install':
            from .device_install import arguments_parser
            try:
                args = arguments_parser().parse_args(argv[index + 2:])
            except SystemExit:
                return None
            if not args.package or not args.receipt:
                return None
            identity = args.package_name if args.platform == 'android' else args.bundle_id
            return DeviceInstall(args.platform, args.device, str(args.package), str(args.receipt), identity)
    return None


def reconcilable(plan, steps):
    """Of these step IDs, those the Manager can reconcile."""
    phases = {phase.id: phase for phase in plan.phases}
    return [step for step in steps if step in phases and step_reconciler(phases[step]) is not None]


def reconciler(plan):
    """A ``reconcile(step_id, row)`` callback for ``run_plan`` and ``Executor.run``."""
    phases = {phase.id: phase for phase in plan.phases}

    def reconcile(step, row):
        handler = step_reconciler(phases[step]) if step in phases else None
        if handler is None:
            raise ValueError(step + ': the Manager cannot check this step\'s outcome. Check its provider by hand, '
                             'then retire the run or start a new one.')
        receipt = handler()
        return dict(receipt, reconciler='device-install')

    return reconcile

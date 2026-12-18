# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Maintenance requires a trusted registration and a plan made by its current adapter."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from build_manager.api import ManagerAPI


class StorageMaintenanceIdentityTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(root='/fixture/project', project_id='fixture', descriptor='a' * 64, trusted=True)
        self.bridge = Mock(row=dict(self.row))
        self.bridge.supports_action.return_value = True
        self.bridge.call.return_value = dict(status='passed')
        self.api = ManagerAPI.__new__(ManagerAPI)
        self.api.registry = Mock()
        self.api.registry.read.return_value = dict(projects={'registration-id': self.row})
        self.plan = SimpleNamespace(adapter=dict(checkout=self.row['root'], project_id='fixture', descriptor_sha256='a' * 64))
        self.patch = patch('build_manager.bridge.ProjectBridge', return_value=self.bridge)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_descriptor_edit_after_trust_keeps_maintenance_for_plans_of_the_current_adapter(self):
        # Runs accept descriptor edits after trust; cleanup after those runs must too.
        self.row['descriptor'] = 'b' * 64
        self.assertEqual(self.api.storage_maintenance(self.plan), dict(status='passed'))
        self.bridge.call.assert_called_once_with('storage_maintenance', timeout=600)
        self.api.registry.trust.assert_not_called()
        self.assertEqual(self.row['descriptor'], 'b' * 64)

    def test_explicitly_refreshed_original_identity_allows_declared_maintenance(self):
        self.assertEqual(self.api.storage_maintenance(self.plan), dict(status='passed'))
        self.bridge.call.assert_called_once_with('storage_maintenance', timeout=600)

    def test_matching_digest_with_untrusted_registration_or_relocated_checkout_is_refused(self):
        self.row['trusted'] = False
        with self.assertRaisesRegex(ValueError, 'saved registration differs'):
            self.api.storage_maintenance(self.plan)
        self.row['trusted'] = True
        self.bridge.row['root'] = '/another/checkout'
        with self.assertRaisesRegex(ValueError, 'current adapter differs'):
            self.api.storage_maintenance(self.plan)
        self.bridge.call.assert_not_called()

    def test_current_adapter_change_is_rejected_even_if_saved_registration_matches_plan(self):
        for field in ('descriptor', 'project_id'):
            with self.subTest(field=field):
                self.bridge.row = dict(self.row, **{field: 'changed'})
                with self.assertRaisesRegex(ValueError, 'current adapter differs.*saved plan'):
                    self.api.storage_maintenance(self.plan)
        self.bridge.call.assert_not_called()
        self.api.registry.trust.assert_not_called()

    def test_refreshed_changed_identity_cannot_authorize_old_plan(self):
        self.row['descriptor'] = 'b' * 64
        self.bridge.row = dict(self.row)
        with self.assertRaisesRegex(ValueError, 'Refreshing registration cannot authorize'):
            self.api.storage_maintenance(self.plan)
        self.bridge.call.assert_not_called()

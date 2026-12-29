"""Tests for the History tab default of new accounts."""

from unittest import mock

from django.contrib.auth.models import User

from common.models import InvenTreeUserSetting
from InvenTree.unit_test import InvenTreeTestCase
from plugin import registry

from inventree_batch_actions.new_users import HISTORY_SETTING


class NewUserTests(InvenTreeTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # The plugin tables do not exist yet when the test process starts.
        registry.reload_plugins(full_reload=True, force_reload=True, collect=True)

    def setUp(self):
        super().setUp()
        registry.set_plugin_state('batch-actions', True)

    def shown(self, user):
        return InvenTreeUserSetting.get_setting(HISTORY_SETTING, user=user, cache=False)

    def test_new_account_shows_history(self):
        user = User.objects.create_user('new')
        self.assertTrue(self.shown(user))
        # InvenTree fills in the missing settings at sign-in and keeps this one.
        InvenTreeUserSetting.build_default_values(user=user)
        self.assertTrue(self.shown(user))

    def test_user_can_turn_it_off(self):
        user = User.objects.create_user('new')
        InvenTreeUserSetting.set_setting(HISTORY_SETTING, False, None, user=user)
        user.first_name = 'New'
        user.save()
        self.assertFalse(self.shown(user))

    def test_inactive_plugin_does_nothing(self):
        registry.set_plugin_state('batch-actions', False)
        self.assertFalse(self.shown(User.objects.create_user('new')))

    def test_failure_does_not_stop_the_account(self):
        with mock.patch.object(InvenTreeUserSetting, 'set_setting', side_effect=RuntimeError):
            user = User.objects.create_user('new')
        self.assertTrue(User.objects.filter(pk=user.pk).exists())

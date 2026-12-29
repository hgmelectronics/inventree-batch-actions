"""Turn on the History tab for each new account.

A unit's History tab lists its installation and process steps. InvenTree shows
the tab only to a user whose "Show Change History" setting is on, and has no
way to change the setting's default. The user can turn it off again.
"""

import logging

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

logger = logging.getLogger('inventree')

HISTORY_SETTING = 'DISPLAY_HISTORY_TAB'


@receiver(post_save, sender=get_user_model(), dispatch_uid='batch_actions_show_history')
def show_history(sender, instance, created, raw=False, **kwargs):
    """Turn on "Show Change History" for an account that was just created."""
    if not created or raw:
        return

    from common.models import InvenTreeUserSetting
    from plugin import registry

    # A failure here must not stop the account from being created.
    try:
        if not registry.get_plugin('batch-actions', active=True):
            return
        with transaction.atomic():
            InvenTreeUserSetting.set_setting(HISTORY_SETTING, True, None, user=instance)
    except Exception:
        logger.exception('Batch Actions could not turn on the History tab for a new account')

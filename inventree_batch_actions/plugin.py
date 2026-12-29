"""Batch Actions plugin: one action applied to a whole list of serial numbers."""

from django.urls import path

from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from plugin import InvenTreePlugin
from plugin.mixins import UrlsMixin, UserInterfaceMixin

from . import actions, new_users  # noqa: F401 (new_users connects its signal)

SLUG = 'batch-actions'


class OptionsView(APIView):
    """The signed-in user, what they may do, and what the page offers."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(actions.options(request))


class CheckView(APIView):
    """Check one serial number for an action. Read only."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not actions.can_view_stock(request):
            raise PermissionDenied()
        try:
            action = actions.Action(request.query_params)
        except actions.ActionError as exc:
            return Response({'detail': str(exc)}, status=400)
        return Response(actions.check_serial(action, request.query_params.get('serial'), request))


class RecordView(APIView):
    """Apply one action to every serial number in the list, all or nothing.

    "saved" in the answer is there only when the server looked for an earlier save
    with the same id, so the page can tell that from a refusal at the door.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request):
        try:
            answer = actions.record(request, request.data)
        except actions.ActionError as exc:
            return Response({'saved': False, 'detail': str(exc)}, status=400)
        except PermissionDenied as exc:
            return Response({'saved': False, 'detail': str(exc.detail)}, status=403)
        return Response(answer, status=200 if answer['saved'] else 400)


class BatchActionsPlugin(UrlsMixin, UserInterfaceMixin, InvenTreePlugin):
    NAME = 'BatchActions'
    SLUG = SLUG
    TITLE = 'Batch Actions'
    DESCRIPTION = 'Apply one action to a list of serial numbers: create or complete build outputs, record tests, convert to a variant'
    VERSION = '0.2.0'
    AUTHOR = 'HGM Automotive Electronics'

    def setup_urls(self):
        return [
            path('options/', OptionsView.as_view(), name='options'),
            path('check/', CheckView.as_view(), name='check'),
            path('record/', RecordView.as_view(), name='record'),
        ]

    def get_ui_navigation_items(self, request, context, **kwargs):
        return [{
            'key': 'batch-actions',
            'title': 'Batch Actions',
            'icon': 'ti:list-check:outline',
            'options': {'url': f'/plugin/{SLUG}/'},
        }]

    def get_ui_routes(self, request, context, **kwargs):
        return [{
            'key': 'batch-actions-page',
            'title': 'Batch Actions',
            'options': {'path': ''},
            'source': self.plugin_static_file('batch_actions.js:renderBatchActions'),
        }]

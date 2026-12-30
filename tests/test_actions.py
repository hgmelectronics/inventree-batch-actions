"""Tests for the batch actions, through the plugin's own web addresses."""

import threading
import uuid
from pathlib import Path
from unittest import mock

from django.contrib.auth.models import User
from django.db import connections
from django.test import Client, TransactionTestCase, skipUnlessDBFeature

from audit.models import AuditLogEntry
from build.models import Build, BuildItem
from build.status_codes import BuildStatus
from common.models import InvenTreeSetting
from InvenTree.api_version import INVENTREE_API_VERSION
from InvenTree.unit_test import InvenTreeAPITestCase
from part.models import BomItem, Part, PartTestTemplate
from plugin import registry
from stock.models import StockItem, StockItemTestResult, StockLocation
from stock.status_codes import StockHistoryCode, StockStatus

from inventree_batch_actions import actions, plugin

BASE = '/plugin/batch-actions/'


def make_data(cls):
    """A template with two variants and two tests, and a build order for each variant."""
    cls.shelf = StockLocation.objects.create(name='Shelf')
    cls.cabinet = StockLocation.objects.create(name='Cabinet', structural=True)
    cls.tcm = Part.objects.create(
        name='TCM', description='Template', is_template=True, trackable=True,
        testable=True, assembly=True, default_location=cls.shelf,
    )
    cls.sport, cls.pro = [
        Part.objects.create(
            name=name, description=name, variant_of=cls.tcm, trackable=True,
            testable=True, assembly=True,
        )
        for name in ('Sport', 'Pro')
    ]
    cls.tcm.refresh_from_db()
    # Made in this order, which is not alphabetical
    cls.window = PartTestTemplate.objects.create(part=cls.tcm, test_name='Window', required=False)
    cls.flash = PartTestTemplate.objects.create(part=cls.tcm, test_name='Flash', required=True)
    cls.off = PartTestTemplate.objects.create(part=cls.tcm, test_name='Off', enabled=False)
    cls.build_sport = Build.objects.create(
        reference='BO-9001', part=cls.sport, quantity=2, title='Tray'
    )
    cls.build_pro = Build.objects.create(reference='BO-9002', part=cls.pro, quantity=5)


class ActionTests(InvenTreeAPITestCase):
    roles = ['build.view', 'build.add', 'stock.view', 'stock.add', 'stock.change', 'stock_location.view']

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # The plugin tables do not exist yet when the test process starts.
        registry.reload_plugins(full_reload=True, force_reload=True, collect=True)
        InvenTreeSetting.set_setting(
            'PREVENT_BUILD_COMPLETION_HAVING_INCOMPLETED_TESTS', True, None
        )
        make_data(cls)

    def setUp(self):
        super().setUp()
        registry.set_plugin_state('batch-actions', True)

    # Helpers

    def send(self, serials, expect=200, id=None, **params):
        data = {'part': self.tcm.pk, 'id': id or uuid.uuid4().hex, 'serials': serials, **params}
        answer = self.client.post(BASE + 'record/', data, format='json')
        self.assertEqual(answer.status_code, expect, answer.content)
        return answer.json()

    def check(self, serial, **params):
        answer = self.client.get(BASE + 'check/', {'part': self.tcm.pk, 'serial': serial, **params})
        self.assertEqual(answer.status_code, 200, answer.content)
        return answer.json()

    def outputs(self, build, *serials):
        build.create_build_output(len(serials), serials=list(serials), location=None)
        return [StockItem.objects.get(serial=s) for s in serials]

    def passed(self, *items):
        for item in items:
            StockItemTestResult.objects.create(stock_item=item, template=self.flash, result=True)

    def complete(self, serials, expect=200, **params):
        params = {'location': self.shelf.pk, **params}
        return self.send(serials, expect, action='complete', **params)

    def event(self, item, code):
        return AuditLogEntry.objects.get(
            content_type__model='stockitem', object_pk=str(item.pk), event_type=code
        )

    # The code under test

    def test_version(self):
        self.assertEqual(plugin.BatchActionsPlugin.VERSION, '0.2.0')
        # InvenTree runs this copy of the plugin, not one installed on the server
        self.assertEqual(registry.get_plugin('batch-actions').VERSION, '0.2.0')
        self.assertEqual(
            Path(registry.get_plugin('batch-actions').file()).parent.parent,
            Path(__file__).parent.parent,
        )

    # Options

    def test_options(self):
        Build.objects.create(reference='BO-9003', part=self.pro, quantity=1, status=BuildStatus.COMPLETE)
        Build.objects.create(reference='BO-9004', part=self.pro, quantity=1, status=BuildStatus.CANCELLED)
        data = self.client.get(BASE + 'options/').json()
        tcm = next(d for d in data['device_types'] if d['pk'] == self.tcm.pk)
        self.assertEqual([t['name'] for t in tcm['tests']], ['Window', 'Flash'])
        self.assertEqual([t['required'] for t in tcm['tests']], [False, True])
        self.assertEqual(
            [b['label'] for b in tcm['builds']],
            ['BO-9001 · Sport · Tray · 0 of 2 completed', 'BO-9002 · Pro · 0 of 5 completed'],
        )
        self.assertEqual(tcm['default_location'], self.shelf.pk)
        self.assertEqual([x['label'] for x in data['locations']], ['Shelf'])
        self.assertEqual(set(data['can'].values()), {True})

    # Create build output

    def test_create_exact_serials(self):
        """Hyphens, plus signs and ranges are part of the serial number."""
        serials = ['CS3-10700', 'CS3-10701', '10-20', '5+3', '7+', 'cs3-10700', 'A-1-B']
        for serial in serials:
            line = self.check(serial, action='create', build=self.build_sport.pk)
            self.assertEqual((line['status'], line['part']), ('new', self.sport.full_name))
        self.assertFalse(StockItem.objects.exists())

        # More units than the build order's quantity of 2: InvenTree allows it
        answer = self.send(serials, action='create', build=self.build_sport.pk)
        self.assertTrue(answer['saved'])
        made = StockItem.objects.filter(build=self.build_sport)
        self.assertEqual(sorted(made.values_list('serial', flat=True)), sorted(serials))
        for item in made:
            self.assertTrue(item.is_building)
            self.assertEqual((item.part, item.quantity), (self.sport, 1))
        for line in answer['lines']:
            self.assertEqual(StockItem.objects.get(pk=line['item']).serial, line['serial'])
        self.build_sport.refresh_from_db()
        self.assertEqual(self.build_sport.status, BuildStatus.PRODUCTION)
        event = self.event(made.first(), StockHistoryCode.BUILD_OUTPUT_CREATED)
        self.assertEqual(event.actor, self.user)

    def test_create_one_serial(self):
        self.send(['CS3-10700'], action='create', build=self.build_sport.pk)
        self.assertEqual(StockItem.objects.get().serial, 'CS3-10700')

    def test_create_refuses_what_inventree_would_change(self):
        for serial in ('A,B', 'A B', '~'):
            line = self.check(serial, action='create', build=self.build_sport.pk)
            self.assertEqual(line['status'], 'refused', serial)
            answer = self.send(
                ['CS3-1', serial], 400, action='create', build=self.build_sport.pk
            )
            self.assertFalse(answer['saved'])
        self.assertFalse(StockItem.objects.exists())

    def test_create_rolls_back_other_serials(self):
        """What InvenTree created is compared with what was sent."""
        real = Build.create_build_output

        def other(build, quantity, **kwargs):
            kwargs['serials'] = ['X' + s for s in kwargs['serials']]
            return real(build, quantity, **kwargs)

        with mock.patch.object(Build, 'create_build_output', other):
            answer = self.send(['CS3-1'], 400, action='create', build=self.build_sport.pk)
        self.assertIn('other serial numbers', answer['reason'])
        self.assertFalse(StockItem.objects.exists())

    def test_create_all_or_nothing(self):
        self.outputs(self.build_pro, 'CS3-2')
        answer = self.send(
            ['CS3-1', 'CS3-2', 'CS3-3'], 400, action='create', build=self.build_sport.pk
        )
        self.assertEqual([x['status'] for x in answer['lines']], ['new', 'refused', 'new'])
        self.assertIn('already exists', answer['lines'][1]['reason'])
        self.assertEqual(StockItem.objects.count(), 1)

    def test_create_uses_batch_code_and_destination(self):
        Build.objects.filter(pk=self.build_sport.pk).update(batch='B7', destination=self.shelf)
        self.send(['CS3-1'], action='create', build=self.build_sport.pk)
        item = StockItem.objects.get()
        self.assertEqual((item.batch, item.location), ('B7', self.shelf))

    def test_create_needs_open_build_of_device_type(self):
        other = Part.objects.create(
            name='Other', description='Other', trackable=True, assembly=True
        )
        wrong = Build.objects.create(reference='BO-9005', part=other, quantity=1)
        Build.objects.filter(pk=self.build_pro.pk).update(status=BuildStatus.COMPLETE)
        for build in (wrong, self.build_pro):
            answer = self.send(['CS3-1'], 400, action='create', build=build.pk)
            self.assertIn('Choose an open build order', answer['detail'])

    # Tests

    def test_several_tests_on_several_units(self):
        items = self.outputs(self.build_sport, 'CS3-1', 'CS3-2')
        tests = f'{self.flash.pk},{self.window.pk}'
        answer = self.send(['CS3-1', 'CS3-2'], action='test_pass', tests=tests, note=' ok ')
        self.assertEqual(answer['lines'][0]['done_text'], 'Window passed, Flash passed')
        for item in items:
            results = item.test_results.order_by('template__pk')
            self.assertEqual([r.template for r in results], [self.window, self.flash])
            for r in results:
                self.assertEqual((r.result, r.notes, r.user), (True, 'ok', self.user))

        line = self.check('CS3-1', action='test_fail', tests=self.flash.pk)
        self.assertEqual(line['status'], 'known')
        self.assertEqual([(d['test'], d['result'], d['count']) for d in line['done']], [('Flash', True, 1)])
        self.send(['CS3-1'], action='test_fail', tests=self.flash.pk)
        self.assertEqual(items[0].test_results.filter(template=self.flash).count(), 2)
        self.assertFalse(items[0].passedAllRequiredTests())

    def test_tests_all_or_nothing(self):
        self.outputs(self.build_sport, 'CS3-1')
        answer = self.send(['CS3-1', 'CS3-404'], 400, action='test_pass', tests=self.flash.pk)
        self.assertEqual(answer['lines'][1]['reason'], 'Serial number not found')
        self.assertFalse(StockItemTestResult.objects.exists())

    def test_inventree_refuses_a_test_that_needs_a_value(self):
        self.outputs(self.build_sport, 'CS3-1')
        volts = PartTestTemplate.objects.create(
            part=self.tcm, test_name='Volts', requires_value=True
        )
        tests = f'{self.flash.pk},{volts.pk}'
        reason = self.check('CS3-1', action='test_pass', tests=tests)['reason']
        self.assertEqual(reason, 'Volts: Value must be provided for this test')
        self.send(['CS3-1'], 400, action='test_pass', tests=tests)
        self.assertFalse(StockItemTestResult.objects.exists())

    def test_disabled_or_no_test(self):
        for tests in ('', str(self.off.pk), f'{self.flash.pk},{self.off.pk}', 'x'):
            self.send(['CS3-1'], 400, action='test_pass', tests=tests)

    def test_long_note(self):
        self.outputs(self.build_sport, 'CS3-1')
        answer = self.send(['CS3-1'], 400, action='test_pass', tests=self.flash.pk, note='x' * 501)
        self.assertIn('500 characters', answer['lines'][0]['reason'])

    # Complete build outputs

    def test_complete_needs_tests(self):
        one, two = self.outputs(self.build_sport, 'CS3-1', 'CS3-2')
        self.passed(one)
        params = {'action': 'complete', 'location': self.shelf.pk}
        self.assertEqual(self.check('CS3-1', **params)['status'], 'known')
        reason = 'Build output has not passed all required tests'
        self.assertEqual(self.check('CS3-2', **params)['reason'], reason)
        answer = self.complete(['CS3-1', 'CS3-2'], 400)
        self.assertEqual(answer['lines'][1]['reason'], reason)
        one.refresh_from_db()
        self.assertTrue(one.is_building)

        self.passed(two)
        answer = self.complete(['CS3-1', 'CS3-2'])
        self.assertEqual(answer['lines'][0]['done_text'], 'Completed on BO-9001 to Shelf')
        for item in (one, two):
            item.refresh_from_db()
            self.assertFalse(item.is_building)
            self.assertEqual((item.location, item.status), (self.shelf, StockStatus.OK))
            event = self.event(item, StockHistoryCode.BUILD_OUTPUT_COMPLETED)
            self.assertEqual(event.actor, self.user)
        self.build_sport.refresh_from_db()
        self.assertEqual(self.build_sport.completed, 2)

        reason = 'This build output has already been completed'
        self.assertEqual(self.check('CS3-1', **params)['reason'], reason)

    def make_allocated_build(self):
        """A build order whose BOM has a tracked board and untracked screws."""
        board = Part.objects.create(name='Board', description='B', trackable=True, component=True)
        screw = Part.objects.create(name='Screw', description='S', component=True)
        BomItem.objects.create(part=self.sport, sub_part=board, quantity=1)
        BomItem.objects.create(part=self.sport, sub_part=screw, quantity=4)
        build = Build.objects.create(reference='BO-9010', part=self.sport, quantity=1)
        build.create_build_line_items()
        (item,) = self.outputs(build, 'CS3-1')
        self.passed(item)
        return build, item, board, screw

    def test_complete_with_allocations(self):
        build, item, board, screw = self.make_allocated_build()
        params = {'action': 'complete', 'location': self.shelf.pk}
        reason = 'This build output is not fully allocated'
        screws = StockItem.objects.create(part=screw, quantity=100)
        BuildItem.objects.create(
            build_line=build.build_lines.get(bom_item__sub_part=screw), stock_item=screws, quantity=4
        )
        # The untracked screws are allocated, the tracked board is not
        self.assertEqual(self.check('CS3-1', **params)['reason'], reason)
        self.complete(['CS3-1'], 400)

        pcb = StockItem.objects.create(part=board, quantity=1, serial='PCB-1')
        BuildItem.objects.create(
            build_line=build.build_lines.get(bom_item__sub_part=board), stock_item=pcb,
            quantity=1, install_into=item,
        )
        self.complete(['CS3-1'])
        item.refresh_from_db()
        pcb.refresh_from_db()
        self.assertFalse(item.is_building)
        self.assertEqual(pcb.belongs_to, item)

    def test_accept_incomplete_allocation(self):
        _build, item, _board, _screw = self.make_allocated_build()
        params = {'action': 'complete', 'location': self.shelf.pk}
        line = self.check('CS3-1', accept_incomplete_allocation='true', **params)
        self.assertEqual(line['status'], 'known')
        self.complete(['CS3-1'], 400, accept_incomplete_allocation=False)
        self.complete(['CS3-1'], accept_incomplete_allocation=True)
        item.refresh_from_db()
        self.assertFalse(item.is_building)

    def test_complete_different_build_orders(self):
        items = [*self.outputs(self.build_sport, 'CS3-1', 'CS3-3'), *self.outputs(self.build_pro, 'CS3-2')]
        self.passed(*items[:2])
        self.complete(['CS3-1', 'CS3-2', 'CS3-3'], 400)
        self.assertEqual(StockItem.objects.filter(is_building=True).count(), 3)

        self.passed(items[2])
        answer = self.complete(['CS3-1', 'CS3-2', 'CS3-3'])
        self.assertEqual(
            [x['done_text'] for x in answer['lines']],
            [f'Completed on {b} to Shelf' for b in ('BO-9001', 'BO-9002', 'BO-9001')],
        )
        self.build_sport.refresh_from_db()
        self.build_pro.refresh_from_db()
        self.assertEqual((self.build_sport.completed, self.build_pro.completed), (2, 1))

    def test_complete_reports_a_unit_the_task_passed_over(self):
        self.passed(*self.outputs(self.build_sport, 'CS3-1'))
        with mock.patch('build.tasks.complete_build_outputs'):
            answer = self.complete(['CS3-1'], 400)
        self.assertEqual(answer['lines'][0]['reason'], 'InvenTree did not complete this unit')

    def test_refusal_during_the_save_rolls_back(self):
        """A failure in the second build order undoes the first one."""
        self.passed(*self.outputs(self.build_sport, 'CS3-1'), *self.outputs(self.build_pro, 'CS3-2'))
        real = Build.complete_build_output

        def fail(build, *args, **kwargs):
            if build == self.build_pro:
                raise actions.DjangoValidationError('Late refusal')
            return real(build, *args, **kwargs)

        with mock.patch.object(Build, 'complete_build_output', fail):
            answer = self.complete(['CS3-1', 'CS3-2'], 400)
        self.assertEqual(answer['reason'], 'Late refusal')
        self.assertEqual({x['status'] for x in answer['lines']}, {'not_saved'})
        self.assertEqual(StockItem.objects.filter(is_building=True).count(), 2)

    def test_complete_needs_location(self):
        self.passed(*self.outputs(self.build_sport, 'CS3-1'))
        for location in ('', self.cabinet.pk):
            answer = self.complete(['CS3-1'], 400, location=location)
            self.assertEqual(answer['detail'], 'Choose a location')

    def test_complete_unit_without_build(self):
        StockItem.objects.create(part=self.sport, serial='CS3-1', quantity=1)
        self.complete(['CS3-1'], 400)

    # Convert

    def test_convert_after_completion(self):
        (one, two) = self.outputs(self.build_sport, 'CS3-1', 'CS3-2')
        self.passed(one, two)
        self.complete(['CS3-1'])
        answer = self.send(['CS3-1'], action='convert', variant=self.pro.pk)
        self.assertEqual(answer['lines'][0]['done_text'], f'Converted to {self.pro.full_name}')
        one.refresh_from_db()
        self.assertEqual((one.part, one.serial), (self.pro, 'CS3-1'))
        self.assertEqual(one.test_results.count(), 1)
        event = self.event(one, StockHistoryCode.CONVERTED_TO_VARIANT)
        self.assertEqual(event.actor, self.user)

        reason = 'Selected part is not a valid option for conversion'
        line = self.check('CS3-1', action='convert', variant=self.pro.pk)
        self.assertEqual(line['reason'], reason)

        # Converted first, a unit no longer matches its build order
        self.send(['CS3-2'], action='convert', variant=self.pro.pk)
        answer = self.complete(['CS3-2'], 400)
        self.assertEqual(
            answer['lines'][0]['reason'], 'Output part does not match BuildOrder part'
        )

    # The list

    def test_duplicates(self):
        (item,) = self.outputs(self.build_sport, 'CS3-1')
        # The second spelling finds the same unit
        for twin in ('CS3-1', 'cs3-1'):
            answer = self.send(['CS3-1', twin], 400, action='test_pass', tests=self.flash.pk)
            self.assertEqual(answer['lines'][1]['reason'], 'Duplicate in the list')
        self.assertFalse(item.test_results.exists())
        answer = self.send(['N1', 'N1'], 400, action='create', build=self.build_sport.pk)
        self.assertEqual(answer['lines'][1]['reason'], 'Duplicate in the list')
        self.assertEqual(StockItem.objects.count(), 1)

    def test_lower_case(self):
        self.outputs(self.build_sport, 'CS3-1', 'CS3-10')
        line = self.check('cs3-1', action='test_pass', tests=self.flash.pk)
        self.assertEqual((line['status'], line['unit']), ('known', 'CS3-1'))
        # The whole serial number must match, not a part of it
        line = self.check('cs3', action='test_pass', tests=self.flash.pk)
        self.assertEqual(line['reason'], 'Serial number not found')
        # Exact text comes first
        (lower,) = self.outputs(self.build_sport, 'cs3-1')
        line = self.check('cs3-1', action='test_pass', tests=self.flash.pk)
        self.assertEqual(line['item'], lower.pk)

    def test_other_device_type(self):
        other = Part.objects.create(name='Other', description='Other', trackable=True)
        StockItem.objects.create(part=other, serial='X-1', quantity=1)
        for params in (
            {'action': 'test_pass', 'tests': self.flash.pk},
            {'action': 'complete', 'location': self.shelf.pk},
            {'action': 'convert', 'variant': self.pro.pk},
        ):
            answer = self.send(['X-1'], 400, **params)
            self.assertIn('not a TCM', answer['lines'][0]['reason'])
        self.assertFalse(StockItemTestResult.objects.exists())

    def test_removed_action(self):
        self.assertEqual(self.send(['X'], 400, action='add')['detail'], 'Choose an action')

    # Permissions

    def can(self, *roles):
        self.clearRoles()
        for role in roles:
            self.assignRole(role)
        # The permissions follow the roles through a signal; sign in again to drop cached ones
        self.client.logout()
        self.login()
        return self.client.get(BASE + 'options/').json()['can']

    def test_permissions_match_inventree(self):
        """Each action is allowed exactly when InvenTree's API allows it."""
        (item,) = self.outputs(self.build_sport, 'CS3-1')
        build, test, convert = {'create', 'complete'}, {'test_pass', 'test_fail'}, {'convert'}
        # From API version 586 InvenTree asks for the role action each endpoint names;
        # before that, it also asks for 'add'
        by_action = INVENTREE_API_VERSION >= 586
        for roles, allowed in (
            ([], set()),
            (['stock.view'], set()),
            (['stock.change'], convert if by_action else set()),
            (['stock.add'], test | convert),  # InvenTree turns on "change" with "add"
            (['build.view'], set()),
            (['build.change'], {'complete'} if by_action else set()),
            (['build.add'], build),
            (['stock.change', 'build.add'], build | convert),
        ):
            can = self.can(*roles)
            self.assertEqual({kind for kind in can if can[kind]}, allowed, roles)
            for kind, url in (
                ('create', f'/api/build/{self.build_sport.pk}/create-output/'),
                ('complete', f'/api/build/{self.build_sport.pk}/complete/'),
                ('test_pass', '/api/stock/test/'),
                ('convert', f'/api/stock/{item.pk}/convert/'),
            ):
                # An empty request: refused for its content, or for the permission
                code = self.client.post(url, {}, format='json').status_code
                self.assertIn(code, (400, 403), url)
                self.assertEqual(can[kind], code != 403, (roles, kind))

    def test_no_permission(self):
        self.outputs(self.build_sport, 'CS3-1')
        self.can('stock.view', 'build.view')
        for params in (
            {'action': 'create', 'build': self.build_sport.pk},
            {'action': 'test_pass', 'tests': self.flash.pk},
            {'action': 'complete', 'location': self.shelf.pk},
            {'action': 'convert', 'variant': self.pro.pk},
        ):
            answer = self.send(['CS3-1'], 403, **params)
            self.assertFalse(answer['saved'])
            self.assertIn('permission', answer['detail'])
        self.assertFalse(StockItemTestResult.objects.exists())
        self.can()
        answer = self.client.get(BASE + 'check/', {'serial': 'CS3-1'})
        self.assertEqual(answer.status_code, 403)

    # The Record id

    def test_repeat_saves_once(self):
        (item,) = self.outputs(self.build_sport, 'CS3-1')
        params = {'action': 'test_pass', 'tests': self.flash.pk, 'id': uuid.uuid4().hex}
        first = self.send(['CS3-1'], **params)
        second = self.send(['CS3-1'], **params)
        self.assertEqual(second, {**first, 'repeat': True})
        # Also when the page asks for something else with the id of a saved list
        third = self.send(['CS3-404'], action='x', id=params['id'])
        self.assertEqual(third, second)
        self.assertEqual(item.test_results.count(), 1)
        self.send(['CS3-1'], **{**params, 'id': uuid.uuid4().hex})
        self.assertEqual(item.test_results.count(), 2)

    def test_refused_list_can_use_its_id_again(self):
        (item,) = self.outputs(self.build_sport, 'CS3-1')
        params = {'action': 'test_pass', 'tests': self.flash.pk, 'id': uuid.uuid4().hex}
        self.send(['CS3-1', 'CS3-404'], 400, **params)
        self.assertNotIn('repeat', self.send(['CS3-1'], **params))
        self.assertEqual(item.test_results.count(), 1)

    def test_id_is_needed_and_belongs_to_the_worker(self):
        self.outputs(self.build_sport, 'CS3-1')
        params = {'action': 'test_pass', 'tests': self.flash.pk}
        self.send(['CS3-1'], 400, id='short', **params)
        id = uuid.uuid4().hex
        self.send(['CS3-1'], id=id, **params)
        other = User.objects.create_superuser('other', password='x')
        self.client.force_login(other)
        self.assertNotIn('repeat', self.send(['CS3-1'], id=id, **params))

    def test_other_metadata_is_kept_and_old_answers_go(self):
        self.outputs(self.build_sport, 'CS3-1')
        profile = self.user.profile
        profile.metadata = {'other': 1}
        profile.save()
        for _ in range(actions.ANSWERS_KEPT + 2):
            self.send(['CS3-1'], action='test_pass', tests=self.flash.pk)
        profile.refresh_from_db()
        self.assertEqual(profile.metadata['other'], 1)
        self.assertEqual(
            len(profile.metadata[actions.METADATA_KEY]['answers']), actions.ANSWERS_KEPT
        )


@skipUnlessDBFeature('has_select_for_update')
class SimultaneousTests(TransactionTestCase):
    """Two requests at the same moment, each with its own database connection."""

    def setUp(self):
        registry.reload_plugins(full_reload=True, force_reload=True, collect=True)
        registry.set_plugin_state('batch-actions', True)
        make_data(self)
        self.build_sport.create_build_output(1, serials=['CS3-1'])
        self.user = User.objects.create_superuser('worker', password='x')

    def post_together(self, bodies):
        clients = []
        for _ in bodies:
            client = Client()
            client.force_login(self.user)
            clients.append(client)
        barrier = threading.Barrier(len(bodies))
        answers = [None] * len(bodies)

        def run(n):
            try:
                barrier.wait()
                answers[n] = clients[n].post(
                    BASE + 'record/', bodies[n], content_type='application/json'
                ).json()
            finally:
                connections.close_all()

        threads = [threading.Thread(target=run, args=(n,)) for n in range(len(bodies))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        return answers

    def test_same_id_at_the_same_moment(self):
        body = {
            'part': self.tcm.pk, 'action': 'test_pass', 'tests': str(self.flash.pk),
            'serials': ['CS3-1'],
        }
        for n in range(1, 6):
            answers = self.post_together([{**body, 'id': uuid.uuid4().hex}] * 4)
            self.assertTrue(all(a['saved'] for a in answers), answers)
            self.assertEqual(sum(1 for a in answers if a.get('repeat')), 3)
            self.assertEqual(StockItemTestResult.objects.count(), n)

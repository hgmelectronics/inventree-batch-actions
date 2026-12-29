"""Checking and recording batch actions on serial-numbered units.

Each action is InvenTree's own single action applied to a list of units. The
checks and the saves go through the serializers of InvenTree's own web API, set
up by the API views themselves, and the permissions are those the API views ask
for. This page adds no rule of its own about what may be recorded: it only finds
the unit for each serial number and holds the list to the chosen device type.
"""

import re

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Q
from django.http import QueryDict

from rest_framework.exceptions import PermissionDenied
from rest_framework.exceptions import ValidationError as ApiValidationError

CREATE = 'create'
TEST_PASS = 'test_pass'
TEST_FAIL = 'test_fail'
COMPLETE = 'complete'
CONVERT = 'convert'
TESTS = (TEST_PASS, TEST_FAIL)
ACTIONS = (CREATE, TEST_PASS, TEST_FAIL, COMPLETE, CONVERT)

# Line states returned to the page
NEW = 'new'  # A serial number InvenTree accepts for a new build output
KNOWN = 'known'  # A unit in InvenTree, ready for the action
REFUSED = 'refused'  # Record is held until the line is fixed or deleted
SAVED = 'saved'
NOT_SAVED = 'not_saved'

INVALID = (ApiValidationError, DjangoValidationError)

RECORD_ID = re.compile(r'[0-9A-Za-z-]{16,64}')
METADATA_KEY = 'batch-actions'  # in the metadata of the worker's user profile
ANSWERS_KEPT = 20  # saved Records remembered for each worker


class ActionError(Exception):
    """The action itself (not one line) cannot be carried out."""


# --- InvenTree's own API views ---------------------------------------------


class ApiRequest:
    """The worker's request, as InvenTree's API view would get it: a POST of `data`.

    InvenTree's serializers read the user and the submitted data from the request,
    and its permission classes read the user and the method.
    """

    def __init__(self, request, data=None, method='POST'):
        self._request = request
        self.data = data or {}
        self.method = method
        self.query_params = QueryDict()

    def __getattr__(self, name):
        return getattr(self._request, name)


def api_view(view_class, request, data=None, method='POST', **kwargs):
    """An InvenTree API view, ready to give its serializer and permissions."""
    view = view_class()
    view.request = ApiRequest(request, data, method)
    view.args = ()
    view.kwargs = kwargs
    view.format_kwarg = None
    return view


def permitted(request, view_class, method='POST'):
    """Whether InvenTree lets this worker send this request to its API view."""
    view = api_view(view_class, request, method=method)
    return all(p.has_permission(view.request, view) for p in view.get_permissions())


def action_view(kind):
    """The InvenTree API view that carries out an action on one unit."""
    from build.api import BuildOutputComplete, BuildOutputCreate
    from stock.api import StockItemConvert, StockItemTestResultList

    return {
        CREATE: BuildOutputCreate,
        TEST_PASS: StockItemTestResultList,
        TEST_FAIL: StockItemTestResultList,
        COMPLETE: BuildOutputComplete,
        CONVERT: StockItemConvert,
    }[kind]


def can_view_stock(request):
    from stock.api import StockList

    return permitted(request, StockList, 'GET')


def messages(detail):
    """The text of InvenTree's refusal, from a serializer's errors or an exception."""
    if isinstance(detail, ApiValidationError):
        detail = detail.detail
    elif isinstance(detail, DjangoValidationError):
        detail = detail.message_dict if hasattr(detail, 'error_dict') else detail.messages

    found = []

    def walk(value):
        if isinstance(value, dict):
            for v in value.values():
                walk(v)
        elif isinstance(value, (list, tuple)):
            for v in value:
                walk(v)
        elif str(value) and str(value) not in found:
            found.append(str(value))

    walk(detail)
    return '; '.join(found) or 'Not valid'


# --- What the page offers --------------------------------------------------


def device_types():
    """Trackable parts that are templates or have test templates."""
    from part.models import Part

    return (
        Part.objects.filter(trackable=True)
        .filter(Q(is_template=True) | Q(test_templates__isnull=False))
        .distinct()
        .order_by('name', 'IPN')
    )


def device_tests(part):
    """The enabled tests of a device type, inherited ones first, as they were made.

    InvenTree keeps no order of its own for test templates.
    """
    return part.getTestTemplates(enabled=True).order_by('part__level', 'pk')


def device_builds(part):
    """The open build orders for a device type or one of its variants.

    InvenTree's API creates an output on a build order of any status, and its web
    page offers it on every build order that is not external. Open is InvenTree's
    own group of status codes: pending, in production or on hold.
    """
    from build.models import Build
    from build.status_codes import BuildStatusGroups

    return (
        Build.objects.filter(
            part__in=part.get_descendants(include_self=True),
            status__in=BuildStatusGroups.ACTIVE_CODES,
            external=False,
        )
        .select_related('part')
        .order_by('reference_int', 'reference')
    )


def stock_locations():
    """The locations InvenTree accepts for completed outputs."""
    from stock.models import StockLocation

    return StockLocation.objects.filter(structural=False).order_by('pathstring', 'pk')


def user_label(user):
    """The name shown for a worker."""
    if user is None:
        return ''
    return user.get_full_name() or user.username


def part_label(part):
    return f'{part.IPN} {part.name}' if part.IPN else part.name


def build_label(build):
    parts = [build.reference, part_label(build.part), build.title]
    parts.append(f'{build.completed} of {build.quantity} completed')
    return ' · '.join(p for p in parts if p)


def device_type_info(part, with_builds):
    """A device type with its tests, variants, open build orders and default location."""
    location = part.get_default_location()
    return {
        'pk': part.pk,
        'name': part.name,
        'IPN': part.IPN or '',
        'tests': [
            {'pk': t.pk, 'name': t.test_name, 'required': t.required} for t in device_tests(part)
        ],
        'variants': [
            {'pk': v.pk, 'label': part_label(v)}
            for v in part.get_descendants(include_self=False).order_by('IPN', 'name')
        ],
        'builds': [
            {'pk': b.pk, 'label': build_label(b)} for b in (device_builds(part) if with_builds else [])
        ],
        'default_location': location.pk if location else None,
    }


def options(request):
    """The signed-in user, what InvenTree lets them do, and what the page offers."""
    from build.api import BuildList
    from stock.api import StockLocationList

    with_builds = permitted(request, BuildList, 'GET')
    locations = stock_locations() if permitted(request, StockLocationList, 'GET') else []
    return {
        'user': user_label(request.user),
        'can': {kind: permitted(request, action_view(kind)) for kind in ACTIONS},
        'locations': [{'pk': x.pk, 'label': x.pathstring or x.name} for x in locations],
        'device_types': [device_type_info(p, with_builds) for p in device_types()],
    }


# --- One batch action ------------------------------------------------------


def _choice(queryset, value):
    try:
        return queryset.filter(pk=int(value)).first()
    except (TypeError, ValueError):
        return None


class Action:
    """One batch action, resolved from the page's request parameters."""

    def __init__(self, params):
        self.kind = str(params.get('action') or '')
        if self.kind not in ACTIONS:
            raise ActionError('Choose an action')

        self.part = _choice(device_types(), params.get('part'))
        if self.part is None:
            raise ActionError('Choose a device type')

        self.build = self.location = self.variant = None
        self.tests = []
        self.note = str(params.get('note') or '')
        self.accept_incomplete = params.get('accept_incomplete_allocation') or False

        if self.kind == CREATE:
            self.build = _choice(device_builds(self.part), params.get('build'))
            if self.build is None:
                raise ActionError(f'Choose an open build order for {self.part.full_name}')
            self.title = f'Create build output on {self.build.reference}'

        elif self.kind in TESTS:
            wanted = {x for x in str(params.get('tests') or '').split(',') if x}
            self.tests = [t for t in device_tests(self.part) if str(t.pk) in wanted]
            if not wanted or len(self.tests) != len(wanted):
                raise ActionError(f'Choose at least one test of {self.part.full_name}')
            word = 'passed' if self.kind == TEST_PASS else 'failed'
            self.title = f'Record test {word}: ' + ', '.join(t.test_name for t in self.tests)

        elif self.kind == COMPLETE:
            self.location = _choice(stock_locations(), params.get('location'))
            if self.location is None:
                raise ActionError('Choose a location')
            self.title = f'Complete build outputs to {self.location.pathstring}'

        else:
            self.variant = _choice(
                self.part.get_descendants(include_self=False), params.get('variant')
            )
            if self.variant is None:
                raise ActionError(f'Choose a variant of {self.part.full_name}')
            self.title = f'Convert to {self.variant.full_name}'

        self.family = set(self.part.get_descendants(include_self=True).values_list('pk', flat=True))


class Line:
    """One serial number of the list."""

    def __init__(self, serial):
        self.out = {'serial': serial}
        self.item = None
        self.ready = []  # (view, valid serializer) for each save this line needs

    @property
    def serial(self):
        return self.out['serial']

    @property
    def refused(self):
        return self.out.get('status') == REFUSED

    def refuse(self, reason):
        self.out['status'] = REFUSED
        self.out['reason'] = reason


class NotSaved(Exception):
    """Something was refused during the save, so the whole list is rolled back."""

    def __init__(self, reason, line=None):
        super().__init__(reason)
        self.reason = reason
        self.line = line


def find_unit(action, line, lock=False):
    """Find the unit with this serial number, among the units of the device type.

    InvenTree's search box ignores upper and lower case, so this does too; a unit
    with exactly the text of the line comes first. The whole serial must match.
    """
    from stock.models import StockItem

    found = list(StockItem.objects.filter(serial__iexact=line.serial).select_related('part'))
    if not found:
        return line.refuse('Serial number not found')
    mine = [i for i in found if i.part_id in action.family]
    if not mine:
        return line.refuse(f'This is a {found[0].part.full_name}, not a {action.part.full_name}')
    mine = [i for i in mine if i.serial == line.serial] or mine
    if len(mine) > 1:
        return line.refuse('More than one unit has this serial number')

    line.item = mine[0]
    if lock:
        # Held to the end of the save, so that what the checks see stays true
        line.item = StockItem.objects.select_for_update().get(pk=line.item.pk)
    line.out['item'] = line.item.pk
    line.out['part'] = line.item.part.full_name
    if line.item.serial != line.serial:
        line.out['unit'] = line.item.serial


def output_data(build, serials):
    """What InvenTree's "Add Build Output" form sends for these serial numbers."""
    data = {'quantity': len(serials), 'serial_numbers': ','.join(serials)}
    if build.batch:
        # The form fills in the build order's batch code; without one,
        # the serializer generates InvenTree's default
        data['batch_code'] = build.batch
    return data


def output_serializer(action, serials, request):
    data = output_data(action.build, serials)
    view = api_view(action_view(CREATE), request, data, pk=action.build.pk)
    return view.get_serializer(data=data)


def check_new(action, line, request):
    """Check a serial number for a new build output, on its own."""
    serial = line.serial
    serializer = output_serializer(action, [serial], request)
    if not serializer.is_valid():
        reason = messages(serializer.errors)
        try:
            # InvenTree's list of refused serial numbers does not say why; this does
            action.build.part.validate_serial_number(serial, raise_error=True)
        except DjangoValidationError as exc:
            reason = messages(exc)
        return line.refuse(reason)
    if serializer.serials != [serial]:
        # InvenTree reads commas, spaces and "~" in a list of serial numbers as
        # its own notation, so it cannot create a unit with exactly this text
        read = ', '.join(serializer.serials)
        return line.refuse(f'InvenTree reads this as {read}')
    line.out['status'] = NEW
    line.out['part'] = action.build.part.full_name


def check_tests(action, line, request):
    line.out['done'] = []
    refusals = []
    for test in action.tests:
        view = api_view(action_view(action.kind), request)
        data = view.clean_data({
            'stock_item': line.item.pk,
            'template': test.pk,
            'result': action.kind == TEST_PASS,
            'notes': action.note,
        })
        view.request.data = data
        serializer = view.get_serializer(data=data)
        if serializer.is_valid():
            line.ready.append((view, serializer))
        else:
            refusals.append(f'{test.test_name}: {messages(serializer.errors)}')

        results = line.item.test_results.filter(template=test)
        latest = results.select_related('user').order_by('-date', '-pk').first()
        if latest is not None:
            line.out['done'].append({
                'test': test.test_name,
                'date': latest.date.isoformat() if latest.date else '',
                'user': user_label(latest.user),
                'result': latest.result,
                'count': results.count(),
            })
    if refusals:
        line.refuse('; '.join(refusals))


def completion(action, build, items, request):
    """InvenTree's completion serializer for units of one build order."""
    data = {
        # As InvenTree's form sends them. The status is left to the serializer,
        # whose default is OK.
        'outputs': [{'output': i.pk, 'quantity': i.quantity} for i in items],
        'location': action.location.pk,
        'accept_incomplete_allocation': action.accept_incomplete,
    }
    view = api_view(action_view(COMPLETE), request, data, pk=build.pk)
    return view.get_serializer(data=data)


def check_complete(action, line, request):
    if line.item.build is None:
        # InvenTree completes a unit only through its build order
        return line.refuse('This unit has no build order')
    serializer = completion(action, line.item.build, [line.item], request)
    if not serializer.is_valid():
        line.refuse(messages(serializer.errors))


def check_convert(action, line, request):
    view = api_view(action_view(CONVERT), request, pk=line.item.pk)
    data = view.clean_data({'part': action.variant.pk})
    view.request.data = data
    serializer = view.get_serializer(data=data)
    if serializer.is_valid():
        line.ready.append((view, serializer))
    else:
        line.refuse(messages(serializer.errors))


def check_line(action, line, request, lock=False):
    """Check one line with InvenTree's own validation. Saves nothing."""
    if not line.serial:
        return line.refuse('Empty line')
    if action.kind != CREATE:
        find_unit(action, line, lock)
        if line.refused:
            return None
        line.out['status'] = KNOWN
    check = {CREATE: check_new, COMPLETE: check_complete, CONVERT: check_convert}.get(
        action.kind, check_tests
    )
    try:
        return check(action, line, request)
    except INVALID as exc:
        return line.refuse(messages(exc))


def check_serial(action, serial, request):
    """Check one serial number for the page. Read only."""
    line = Line(str(serial or '').strip())
    check_line(action, line, request)
    return line.out


def check_list(action, serials, request):
    """Check every line, including the same serial number or unit twice in the list."""
    lines = []
    seen = set()
    for serial in serials:
        line = Line(serial)
        lines.append(line)
        if serial in seen:
            line.refuse('Duplicate in the list')
            continue
        seen.add(serial)
        check_line(action, line, request, lock=True)
        if line.item is not None:
            if line.item.pk in seen:
                line.refuse('Duplicate in the list')
            seen.add(line.item.pk)
    return lines


# --- Saving ----------------------------------------------------------------


def save_new(action, lines, request):
    serials = [line.serial for line in lines]
    serializer = output_serializer(action, serials, request)
    serializer.is_valid(raise_exception=True)
    if serializer.serials != serials:
        raise NotSaved('InvenTree read the list as other serial numbers')
    created = {item.serial: item.pk for item in serializer.save()}
    if sorted(created) != sorted(serials):
        raise NotSaved('InvenTree created other serial numbers than those in the list')
    for line in lines:
        line.out['item'] = created[line.serial]
        line.out['done_text'] = f'Build output created on {action.build.reference}'


def save_ready(action, lines):
    """Save test results and conversions the way InvenTree's API views do."""
    for line in lines:
        try:
            for view, serializer in line.ready:
                view.perform_create(serializer)
        except INVALID as exc:
            raise NotSaved(messages(exc), line)
        if action.kind == CONVERT:
            line.out['done_text'] = f'Converted to {action.variant.full_name}'
        else:
            word = 'passed' if action.kind == TEST_PASS else 'failed'
            line.out['done_text'] = ', '.join(f'{t.test_name} {word}' for t in action.tests)


def save_complete(action, lines, request):
    """Complete the units, each group on its own build order.

    InvenTree's API view validates with the serializer, then hands the work to a
    background task and answers with the task's id, before anything is completed.
    Here the same task function runs at once, inside this transaction, with the
    arguments the view gives it. The answer to the worker is then the true result,
    and a refusal undoes the whole list.
    """
    from build.tasks import complete_build_outputs
    from stock.models import StockItem

    groups = {}
    for line in lines:
        groups.setdefault(line.item.build_id, []).append(line)

    for group in groups.values():
        build = group[0].item.build
        serializer = completion(action, build, [line.item for line in group], request)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        complete_build_outputs(
            build.pk,
            outputs=[
                {'output_id': o['output'].pk, 'quantity': float(o['quantity'])}
                for o in data['outputs']
            ],
            location_id=data['location'].pk,
            status=data['status_custom_key'],
            notes=data.get('notes', ''),
            user_id=request.user.pk,
        )
        # The task passes over a unit it cannot complete without saying so
        done = set(
            StockItem.objects.filter(
                pk__in=[line.item.pk for line in group], is_building=False
            ).values_list('pk', flat=True)
        )
        for line in group:
            if line.item.pk not in done:
                raise NotSaved('InvenTree did not complete this unit', line)
            line.out['done_text'] = (
                f'Completed on {build.reference} to {action.location.pathstring}'
            )


def save(action, lines, request):
    try:
        if action.kind == CREATE:
            save_new(action, lines, request)
        elif action.kind == COMPLETE:
            save_complete(action, lines, request)
        else:
            save_ready(action, lines)
    except INVALID as exc:
        raise NotSaved(messages(exc))


def record(request, params):
    """Apply the action to every serial number in one transaction: all or nothing.

    Each Record carries an id made by the page, and the page keeps the id until it
    has the answer to a save. The answer is stored in the metadata of the worker's
    user profile, in the same transaction as the save, so both are there or neither
    is. The profile is locked first: a repeat that arrives during the save waits
    for it, then gets the stored answer and saves nothing.

    Returns the answer for the page. When anything is refused, nothing is saved.
    """
    from users.models import UserProfile

    record_id = str(params.get('id') or '')
    if not RECORD_ID.fullmatch(record_id):
        raise ActionError('The request has no id')

    lines = []
    try:
        with transaction.atomic():
            UserProfile.objects.get_or_create(user=request.user)
            profile = UserProfile.objects.select_for_update().get(user=request.user)
            metadata = profile.metadata or {}
            answers = (metadata.get(METADATA_KEY) or {}).get('answers') or []
            for entry in answers:
                if entry['id'] == record_id:
                    return {**entry['answer'], 'repeat': True}

            action = Action(params)
            if not permitted(request, action_view(action.kind)):
                raise PermissionDenied()
            serials = params.get('serials')
            if not isinstance(serials, list):
                raise ActionError('serials must be a list')
            serials = [s for s in (str(x or '').strip() for x in serials) if s]
            if not serials:
                raise ActionError('No serial numbers')

            lines = check_list(action, serials, request)
            if any(line.refused for line in lines):
                return {'saved': False, 'title': action.title, 'lines': [x.out for x in lines]}

            save(action, lines, request)
            for line in lines:
                line.out['status'] = SAVED
                line.out.pop('done', None)

            answer = {'saved': True, 'title': action.title, 'lines': [x.out for x in lines]}
            answers = [*answers, {'id': record_id, 'answer': answer}][-ANSWERS_KEPT:]
            # update() writes this one field and nothing else of the profile
            UserProfile.objects.filter(pk=profile.pk).update(
                metadata={**metadata, METADATA_KEY: {'answers': answers}}
            )
            return answer
    except NotSaved as failed:
        # The transaction was rolled back: nothing is saved
        for line in lines:
            line.out.pop('done_text', None)
            if line.item is None:
                line.out.pop('item', None)
            line.out['status'] = NOT_SAVED
            if line is failed.line:
                line.refuse(failed.reason)
        return {
            'saved': False,
            'title': action.title,
            'reason': '' if failed.line else failed.reason,
            'lines': [x.out for x in lines],
        }

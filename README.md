# inventree-batch-actions

An InvenTree plugin that adds a **Batch Actions** page: scan or paste a list of
serial numbers, such as a tray of 12 boards, and apply one action to every unit
in the list.

The page is inside InvenTree's web app, at `/web/plugin/batch-actions/`, with a
"Batch Actions" link in the navigation bar.

Each batch action is InvenTree's own single action applied to the list, through
the same serializers and permission checks as InvenTree's own web API. The page
adds no rule about what may be recorded: what InvenTree allows for one unit, the
page allows, and what InvenTree refuses, the page refuses with InvenTree's own
message.

## The list

- One serial number field, one serial per line. A barcode scanner types each
  serial and Enter; a list can also be typed or pasted. The field keeps the
  focus.
- Each line is checked as it lands, without saving anything, and marked beside
  it: ready, or refused with the reason, such as "Serial number not found",
  another device type, a duplicate in the list, or InvenTree's own refusal, such
  as "This build output is not fully allocated". When the server does not answer
  a check, the line reads "Not checked" and is checked again every 3 seconds.
- A serial number is found in upper or lower case, as in InvenTree's search box,
  but the whole serial must match. A unit with exactly the text of the line comes
  first. A new unit gets exactly the text of the line.
- **Record** stays off until every line is ready. It sends the whole list at
  once; the server checks every line again and saves them all in one database
  transaction, or nothing. The field empties at once, so scanning can go on
  during the save, and a line-by-line summary shows afterward. A list that was
  not saved goes back into the field ahead of newer scans, with the refused
  lines marked. There is no undo.
- When the server does not answer a Record, the list may have been saved: it goes
  back into the field and every line is checked again. Pressing Record again is
  safe. Every Record carries an id that the page keeps until it learns that a
  list was saved, and the server saves only once for an id: a repeat gets the
  first answer. The page forgets the id when it is closed or reloaded.

## The actions

For a chosen device type:

- **Create build output** makes one build output for each serial number, on a
  build order chosen from the open ones (pending, in production or on hold) for
  the device type or one of its variants. A single one is chosen already.
  External build orders are not listed, because InvenTree's page does not offer
  the action on them. The output gets the build order's batch code, and its
  destination or else the part's default location. InvenTree sets a pending build
  order to production. More outputs than the build order's quantity are allowed,
  as in InvenTree. A serial number with a comma, a space or "~" is refused,
  because InvenTree reads those as its own notation for lists.
- **Record test passed** / **Record test failed** for one or more of the device
  type's enabled tests, with an optional note: one test result for each unit and
  test, with the signed-in user and the server's time. Required tests are
  marked. A test already recorded is shown with the date, the worker and the
  result, and is recorded again.
- **Complete build outputs** completes each unit on its own build order; a list
  can hold units of several build orders. It needs a location, and starts with
  the device type's default location. "Accept Incomplete Allocation" is
  InvenTree's own choice, off unless ticked, and goes off again after each save.
  Completed units have the status OK.
- **Convert to** one of the device type's variants: the unit keeps its serial and
  test results. Complete a unit before converting it: InvenTree does not complete
  a unit whose part differs from its build order's part.

Stock history records who did each of them. Device types are the trackable parts
that are templates or have tests.

## Permissions

The worker recorded is whoever is signed in. For each action the plugin runs the
permission checks of InvenTree's own API view:

| Action | InvenTree's API view | Role permissions that allow it |
| --- | --- | --- |
| Create build output | `BuildOutputCreate` | Build "add" |
| Record test | `StockItemTestResultList` | Stock "add" |
| Complete build outputs | `BuildOutputComplete` | Build "add" |
| Convert | `StockItemConvert` | Stock "add", or Stock "change" with Build "add" |

InvenTree turns on "change" and "view" together with "add".

## How it works

- InvenTree completes build outputs in a background task, after its web API has
  answered. The plugin validates with the same serializer, then runs the same
  task function at once, inside its own transaction, so the answer on the page is
  the true result.
- The answer to each saved Record is kept under its id in the metadata of the
  worker's user profile, under `batch-actions`, for the worker's last 20 saves.
  It is written in the same transaction as the save, with the profile locked, so
  a repeat that arrives during the save waits and saves nothing. The plugin has
  no database tables of its own.

The design will be on the Confluence page "HGM Batch Actions Plugin".

It uses InvenTree's plugin system (UrlsMixin, UserInterfaceMixin) and changes
no InvenTree code. Tested with InvenTree 1.7.6.

## New accounts

The plugin turns on "Show Change History" for each new account, because a
unit's History tab lists its installation and process steps and InvenTree hides
the tab by default. Accounts that already exist are not changed, and a user can
turn it off in User Settings, Display Options.

## Install

Add this line to InvenTree's `plugins.txt`, with the version you want:

    inventree-batch-actions @ git+https://github.com/hgmelectronics/inventree-batch-actions@v0.2.0

Then:

1. Restart InvenTree's server and worker, so they install the plugin.
2. In the plugin settings, turn on "Enable URL integration" and "Enable
   interface integration".
3. Activate the plugin "Batch Actions".
4. Copy its page script into the static files, in the server container:
   `python manage.py collectplugins` (in `/home/inventree/src/backend/InvenTree`).

## Changing the page

The page's source is `frontend/src/batch_actions.js`. Vite builds it into
`inventree_batch_actions/static/`, under a file name that changes with its
contents, so browsers never reuse an old copy. After a change, with Node.js
installed:

    cd frontend
    npm ci
    npm run build

Commit the built files with the source: the install does not run Node.js.

## Tests

The tests are in `tests/`. They need an InvenTree 1.7.6 source tree with this
plugin installed. From `src/backend/InvenTree`, with
`INVENTREE_PLUGINS_ENABLED`, `INVENTREE_PLUGIN_TESTING` and
`INVENTREE_PLUGIN_TESTING_SETUP` set to `True`, and this repository first on
`PYTHONPATH`:

    python manage.py test --testrunner=django.test.runner.DiscoverRunner tests.test_actions tests.test_new_users

Django makes a separate test database, named `test_` and the value of
`INVENTREE_DB_NAME`. On a server with real data, set `INVENTREE_DB_NAME` to a
name that does not exist, so that nothing can reach the real database, and point
`INVENTREE_PLUGIN_FILE`, `INVENTREE_PLUGIN_DIR`, `INVENTREE_STATIC_ROOT` and
`INVENTREE_MEDIA_ROOT` at an empty folder. The test of simultaneous repeats needs
PostgreSQL and is skipped on SQLite.

## License

MIT. See LICENSE.

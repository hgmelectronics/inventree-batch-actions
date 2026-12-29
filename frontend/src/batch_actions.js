/**
 * "Batch Actions" page: one serial number field, one action applied to every
 * line. Each line is checked as it lands, and Record stays off until every
 * line is ready. Record takes the whole list out of the field and sends it
 * once; the server saves it all or nothing and answers line by line. A list
 * that was not saved goes back into the field, ahead of newer scans.
 *
 * Every Record carries an id, kept until the server answers that a list was
 * saved. The server saves only once for an id, so when an answer is lost,
 * pressing Record again gets that first answer and saves nothing twice.
 *
 * InvenTree calls renderBatchActions(target, context) again whenever its own
 * context changes and empties the target first, so the page is built once and
 * kept here, and re-attached to the new target, with what was typed intact.
 */

const BASE = '/plugin/batch-actions/';
const LINE_HEIGHT = 22; // px, shared by the field and the marks beside it
const IDLE_MS = 500; // a last line with no Enter is checked after this pause
const RETRY_MS = 3000; // a check the server did not answer is sent again after this pause
const MAX_CHECKS = 6; // check requests at a time

const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const errText = (err) => err?.response?.data?.detail || err?.message || String(err);
// A 4xx answer is the server's refusal; no response or a 5xx says nothing about the request
const isRefusal = (err) => err?.response?.status >= 400 && err.response.status < 500;

const COLORS = {
    pending: '#868e96',
    known: '#2b8a3e',
    new: '#1c7ed6',
    done: '#e67700',
    refused: '#c92a2a',
    unchecked: '#9c36b5',
};

const S = {
    api: null,
    options: null, // answer of options/
    cache: new Map(), // serial in the field -> its check {serial, params, answer, error}, for the chosen action
    queue: [], // checks waiting for a request
    active: 0, // check requests under way
    idleTimer: null,
    saving: 0, // serial numbers sent by Record and not yet answered
    recordId: newId(), // the id of the next save, sent with every Record until one is saved
    unanswered: null, // parameters of a Record that got no answer, so may have been saved
    el: {}, // DOM elements
};

// crypto.randomUUID is missing on a page opened over plain http
function newId() {
    return Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, '0')).join('');
}

let root = null;

export function renderBatchActions(target, context) {
    if (!target) return;
    S.api = context.api;
    if (!root) root = build();
    loadOptions();
    target.appendChild(root);
    S.el.field.focus();
}

function build() {
    const div = document.createElement('div');
    div.style.cssText = 'padding:8px 0;max-width:1100px';
    const sel = 'style="padding:4px 6px;min-width:220px"';
    const lab = 'style="display:flex;flex-direction:column;gap:2px;font-size:0.9em"';
    const pane = `font-family:monospace;font-size:14px;line-height:${LINE_HEIGHT}px;padding:6px 8px;border:1px solid #adb5bd;border-radius:4px;height:${LINE_HEIGHT * 16 + 14}px;box-sizing:border-box;margin:0`;
    div.innerHTML = `
      <h2 style="margin:0 0 4px">Batch Actions</h2>
      <p style="margin:0 0 12px">Signed in as <b data-x="user">…</b></p>
      <div style="display:flex;flex-wrap:wrap;gap:12px;align-items:flex-end;margin-bottom:8px">
        <label ${lab}>Device type<select data-x="device" ${sel}></select></label>
        <label ${lab}>Action<select data-x="action" ${sel}></select></label>
        <label ${lab} data-x="buildBox">Build order<select data-x="build" ${sel}></select></label>
        <label ${lab} data-x="locationBox">Location<select data-x="location" ${sel}></select></label>
        <label data-x="acceptBox" style="display:flex;gap:6px;align-items:center;padding:4px 0"><input data-x="accept" type="checkbox">Accept Incomplete Allocation</label>
        <label ${lab} data-x="noteBox">Note (optional)<input data-x="note" type="text" maxlength="500" style="padding:4px 6px;min-width:260px"></label>
      </div>
      <div data-x="testBox" style="margin-bottom:8px;font-size:0.9em">Tests
        <div data-x="tests" style="display:flex;flex-wrap:wrap;gap:4px 18px;margin-top:2px"></div>
      </div>
      <p data-x="message" style="margin:4px 0 8px;color:${COLORS.refused}"></p>
      <div style="display:flex;gap:8px;align-items:flex-start">
        <textarea data-x="field" spellcheck="false" autocomplete="off" wrap="off" placeholder="Scan or type serial numbers, one per line"
          style="${pane};width:16em;resize:none;overflow:auto;white-space:pre"></textarea>
        <div data-x="marks" style="${pane};flex:1;overflow:hidden;border-color:transparent;font-family:inherit"></div>
      </div>
      <div style="display:flex;gap:12px;align-items:center;margin:10px 0">
        <button data-x="record" type="button" disabled style="padding:6px 18px;font-size:1em">Record</button>
        <span data-x="count"></span>
      </div>
      <div data-x="summary"></div>`;
    for (const node of div.querySelectorAll('[data-x]')) S.el[node.dataset.x] = node;

    const {field, marks, device, action, build: order, location, accept, tests, note, record} = S.el;
    field.addEventListener('input', onInput);
    field.addEventListener('scroll', () => { marks.scrollTop = field.scrollTop; });
    device.addEventListener('change', () => { accept.checked = false; fillActions(); fillInputs(true); contextChanged(); });
    action.addEventListener('change', () => { accept.checked = false; showInputs(); contextChanged(); });
    for (const input of [order, location, accept, tests]) input.addEventListener('change', contextChanged);
    note.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); field.focus(); } });
    record.addEventListener('click', doRecord);
    return div;
}

// Read when the page opens and after each save: build orders open and fill while it stays open.
// What was chosen stays chosen, and the checks stay valid unless the choice changed.
async function loadOptions() {
    const before = S.options && contextKey();
    let options;
    try {
        options = (await S.api.get(BASE + 'options/')).data;
    } catch (err) {
        if (!S.options) S.el.message.textContent = `Could not load the page: ${errText(err)}`;
        return;
    }
    S.options = options;
    S.el.user.textContent = options.user;
    const device = S.el.device.value;
    fillSelect(S.el.device, options.device_types.map((d) => [d.pk, d.name + (d.IPN ? ` (${d.IPN})` : '')]));
    fillActions();
    fillInputs(device !== S.el.device.value);
    if (before !== contextKey()) contextChanged();
    else { showMessage(); onInput(); }
}

function deviceType() {
    const pk = Number(S.el.device.value);
    return S.options?.device_types.find((d) => d.pk === pk);
}

// Fill a list with [value, text] pairs, keeping the choice when it is still there
function fillSelect(select, choices) {
    const keep = select.value;
    select.innerHTML = choices.map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join('');
    if (choices.some(([v]) => String(v) === keep)) select.value = keep;
}

function fillActions() {
    const d = deviceType();
    fillSelect(S.el.action, !d ? [] : [
        ['create', 'Create build output'],
        ['test_pass', 'Record test passed'],
        ['test_fail', 'Record test failed'],
        ['complete', 'Complete build outputs'],
        ...d.variants.map((v) => [`convert:${v.pk}`, `Convert to ${v.label}`]),
    ]);
}

// The build orders, tests and locations of the device type
function fillInputs(newDevice) {
    const d = deviceType();
    const {build: order, location, tests} = S.el;
    const builds = (d?.builds || []).map((b) => [b.pk, b.label]);
    // A single build order is chosen already; among several the worker chooses
    fillSelect(order, builds.length === 1 ? builds : [['', builds.length ? 'Choose a build order' : 'None open'], ...builds]);
    fillSelect(location, [['', 'Choose a location'], ...(S.options?.locations || []).map((l) => [l.pk, l.label])]);
    if (newDevice) {
        location.value = String(d?.default_location ?? '');
        if (location.selectedIndex < 0) location.value = ''; // the default location is structural
    }
    const ticked = new Set(chosenTests());
    tests.innerHTML = (d?.tests || []).map((t) => `<label style="display:flex;gap:6px;align-items:center">
        <input type="checkbox" value="${t.pk}"${ticked.has(String(t.pk)) ? ' checked' : ''}>${esc(t.name)}${t.required ? ' <b>(required)</b>' : ''}</label>`).join('');
    showInputs();
}

const chosenTests = () => [...S.el.tests.querySelectorAll('input:checked')].map((i) => i.value);

const isTest = () => S.el.action.value.startsWith('test_');

function showInputs() {
    const a = S.el.action.value;
    S.el.buildBox.style.display = a === 'create' ? 'flex' : 'none';
    S.el.locationBox.style.display = a === 'complete' ? 'flex' : 'none';
    S.el.acceptBox.style.display = a === 'complete' ? 'flex' : 'none';
    S.el.testBox.style.display = isTest() ? '' : 'none';
    S.el.noteBox.style.display = isTest() ? 'flex' : 'none';
}

// The request parameters of the chosen action
function params() {
    const a = S.el.action.value;
    const p = {part: S.el.device.value, action: a};
    if (a.startsWith('convert:')) [p.action, p.variant] = a.split(':');
    if (a === 'create') p.build = S.el.build.value;
    if (a === 'complete') {
        p.location = S.el.location.value;
        p.accept_incomplete_allocation = S.el.accept.checked;
    }
    if (isTest()) p.tests = chosenTests().join(',');
    return p;
}

const contextKey = () => JSON.stringify(params());

// Why nothing can be checked or recorded with what is chosen, or ''
function notReady() {
    if (!S.options) return 'Loading…';
    const d = deviceType();
    if (!d) return 'There is no device type: no trackable part is a template or has tests.';
    const p = params();
    if (!S.options.can[p.action]) return 'You do not have permission for this action. Nothing will be saved.';
    if (p.action === 'create' && !d.builds.length) return `There is no open build order for ${d.name}.`;
    if (p.action === 'create' && !p.build) return 'Choose a build order.';
    if (p.action === 'complete' && !S.options.locations.length) return 'There is no stock location to complete the units to.';
    if (p.action === 'complete' && !p.location) return 'Choose a location.';
    if (isTest() && !d.tests.length) return `${d.name} has no enabled tests.`;
    if (isTest() && !p.tests) return 'Choose at least one test.';
    return '';
}

function showMessage() {
    S.el.message.textContent = notReady();
}

function contextChanged() {
    S.cache.clear();
    showMessage();
    onInput();
    S.el.field.focus();
}

// Lines of the field: [{serial, complete}] where complete means Enter was pressed after it
function lines() {
    const raw = S.el.field.value.split('\n');
    return raw.map((t, i) => ({serial: t.trim(), complete: i < raw.length - 1}));
}

function onInput() {
    if (notReady()) { clearTimeout(S.idleTimer); renderMarks(); return; }
    const ls = lines();
    const present = new Set(ls.map((l) => l.serial));
    for (const serial of S.cache.keys()) if (!present.has(serial)) S.cache.delete(serial);
    for (const l of ls) if (l.serial && l.complete) check(l.serial);
    clearTimeout(S.idleTimer);
    const last = ls[ls.length - 1];
    if (last && last.serial && !last.complete) {
        S.idleTimer = setTimeout(() => { check(last.serial); }, IDLE_MS);
    }
    renderMarks();
}

function check(serial) {
    if (S.cache.has(serial)) return;
    const c = {serial, params: params(), answer: null, error: ''};
    S.cache.set(serial, c);
    S.queue.push(c);
    runChecks();
}

// A check counts only while it is the one in the cache. Deleting its line or
// changing the action takes it out, and a later check of the same serial is
// another object, so a late answer to a dropped check reaches no mark.
const isCurrent = (c) => S.cache.get(c.serial) === c;

function runChecks() {
    while (S.active < MAX_CHECKS && S.queue.length) {
        const c = S.queue.shift();
        if (!isCurrent(c)) continue;
        S.active += 1;
        S.api.get(BASE + 'check/', {params: {...c.params, serial: c.serial}})
            .then((r) => { c.answer = r.data; })
            .catch((err) => {
                if (isRefusal(err)) {
                    c.answer = {serial: c.serial, status: 'refused', reason: errText(err)};
                    return;
                }
                c.error = errText(err);
                setTimeout(() => { S.queue.push(c); runChecks(); }, RETRY_MS);
            })
            .finally(() => {
                S.active -= 1;
                runChecks();
                renderMarks();
            });
    }
}

function markFor(serial, seen, waiting) {
    if (!serial) return {color: '', text: ''};
    const duplicate = {state: 'refused', color: COLORS.refused, text: 'Refused: duplicate in the list'};
    if (seen.has(serial)) return duplicate;
    seen.add(serial);
    if (waiting) return {state: 'pending', color: COLORS.pending, text: ''};
    const entry = S.cache.get(serial);
    const c = entry?.answer;
    if (!c && entry?.error) return {state: 'unchecked', color: COLORS.unchecked, text: `Not checked: ${entry.error}. Trying again…`};
    if (!c) return {state: 'pending', color: COLORS.pending, text: 'Checking…'};
    if (c.item) {
        // The same unit typed two ways, in upper and lower case
        if (seen.has(c.item)) return duplicate;
        seen.add(c.item);
    }
    if (c.status === 'refused') return {state: 'refused', color: COLORS.refused, text: `Refused: ${c.reason}`};
    if (c.status === 'new') return {state: 'ok', color: COLORS.new, text: `New build output, ${c.part}`};
    const unit = (c.unit ? `${c.unit}, ` : '') + c.part;
    if (c.done?.length) {
        const done = c.done.map((t) => {
            const when = t.date ? new Date(t.date).toLocaleString() : '';
            const more = t.count > 1 ? ` (${t.count} results)` : '';
            return `${t.test} done on ${when} by ${t.user || 'unknown'}, ${t.result ? 'passed' : 'failed'}${more}`;
        });
        return {state: 'ok', color: COLORS.done, text: `${unit}: ${done.join('; ')}; recorded again`};
    }
    return {state: 'ok', color: COLORS.known, text: unit};
}

function renderMarks() {
    const seen = new Set();
    let total = 0, ready = 0, refused = 0, unchecked = 0, pending = 0;
    const waiting = notReady();
    const html = lines().map((l) => {
        const m = markFor(l.serial, seen, waiting);
        if (l.serial) {
            total += 1;
            if (m.state === 'ok') ready += 1;
            else if (m.state === 'refused') refused += 1;
            else if (m.state === 'unchecked') unchecked += 1;
            else pending += 1;
        }
        return `<div style="height:${LINE_HEIGHT}px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:${m.color}" title="${esc(m.text)}">${esc(m.text)}</div>`;
    }).join('');
    S.el.marks.innerHTML = html;
    S.el.marks.scrollTop = S.el.field.scrollTop;
    const plural = (n) => `${n} serial number${n === 1 ? '' : 's'}`;
    const parts = [plural(total)];
    if (ready) parts.push(`${ready} ready`);
    if (pending && !waiting) parts.push(`${pending} being checked`);
    if (unchecked) parts.push(`${unchecked} not checked`);
    if (refused) parts.push(`${refused} refused: fix or delete ${refused === 1 ? 'it' : 'them'} to record`);
    S.el.count.textContent = [
        S.saving ? `Saving ${plural(S.saving)}…` : '',
        total ? parts.join(', ') : '',
    ].filter((s) => s).join(' In the field: ');
    S.el.record.disabled = S.saving > 0 || !total || ready !== total || !!waiting;
}

async function doRecord() {
    const serials = lines().map((l) => l.serial).filter((s) => s);
    if (S.saving || !serials.length) return;
    const {field, note, accept, summary: box} = S.el;
    const sentContext = contextKey();
    const body = {...params(), serials, id: S.recordId};
    if (isTest()) body.note = note.value;

    // The field is free for new scans while the list is saved
    S.saving = serials.length;
    field.value = '';
    onInput();
    field.focus();

    const started = performance.now();
    let data, failed = '', refusal = false;
    try {
        data = (await S.api.post(BASE + 'record/', body)).data;
        if (!data?.lines) failed = 'The answer was not understood';
    } catch (err) {
        data = err?.response?.data;
        refusal = isRefusal(err);
        if (!data?.lines) failed = errText(err);
    }
    const secs = ((performance.now() - started) / 1000).toFixed(2);
    S.saving = 0;

    // Checks of these serials made before or during the save are out of date
    for (const serial of serials) S.cache.delete(serial);
    let left = serials;
    if (!failed && data.saved) {
        // A repeat can be the answer to an earlier Record of another action or choice;
        // the list sent this time is then still to be recorded
        if (!data.repeat || S.unanswered === sentContext) {
            const saved = new Set(data.lines.map((l) => l.serial));
            left = serials.filter((s) => !saved.has(s));
            if (note.value === body.note) note.value = '';
            if (sentContext === contextKey()) accept.checked = false;
        }
        S.recordId = newId();
        S.unanswered = null;
    } else if (data?.saved === false) {
        // The server looked for an earlier save with this id, and there is none
        S.unanswered = null;
    } else if (!refusal) {
        S.unanswered ??= sentContext;
    }
    if (left.length) {
        putBack(left);
        if (!failed && !data.saved && sentContext === contextKey()) {
            for (const l of data.lines) if (l.status === 'refused') S.cache.set(l.serial, {serial: l.serial, answer: l});
        }
    }
    box.innerHTML = summary(data, failed, left.length, secs);
    if (sentContext !== contextKey()) contextChanged();
    else onInput();
    loadOptions();
}

// Put serials back ahead of what is in the field; the cursor stays where it was in the newer text
function putBack(serials) {
    const field = S.el.field;
    const {value, selectionStart, selectionEnd} = field;
    const sent = serials.join('\n') + '\n';
    field.value = sent + value;
    field.setSelectionRange(sent.length + selectionStart, sent.length + selectionEnd);
}

function summary(data, failed, left, secs) {
    if (failed) {
        const outcome = S.unanswered
            ? 'No answer from the server, so the list may have been saved. Press Record again to find out: it is not saved twice.'
            : 'Nothing was saved.';
        return `<p style="color:${COLORS.refused}"><b>${outcome}</b> ${esc(failed)}</p>`;
    }
    const what = esc(data.title);
    const count = `${data.lines.length} line${data.lines.length === 1 ? '' : 's'}`;
    let head;
    if (!data.saved) {
        const why = data.reason ? `Refused: ${esc(data.reason)}` : 'Fix or delete the refused lines and press Record again.';
        head = `<p style="margin:4px 0;color:${COLORS.refused}"><b>Nothing was saved.</b> ${what}. ${why}</p>`;
    } else if (data.repeat) {
        const rest = left ? ` <b style="color:${COLORS.refused}">The list now in the field was not saved: press Record to save it.</b>` : '';
        head = `<p style="margin:4px 0"><b>Already recorded</b> the first time, and not saved again: ${what}, ${count}.${rest}</p>`;
    } else {
        head = `<p style="margin:4px 0"><b>Recorded</b> ${what}, ${count}, in ${secs} s.</p>`;
    }
    const TD = 'style="padding:2px 10px 2px 0;border-bottom:1px solid #dee2e6"';
    const rows = data.lines.map((l) => {
        let text, color = '';
        if (l.status === 'saved') text = l.done_text;
        else if (l.status === 'refused') { text = `Refused: ${l.reason}`; color = COLORS.refused; }
        else if (l.status === 'not_saved') text = 'Not saved';
        else text = 'Ready, not saved';
        const link = l.item && data.saved ? `<a href="/web/stock/item/${l.item}/">${esc(l.serial)}</a>` : esc(l.serial);
        return `<tr><td ${TD}><code>${link}</code></td><td ${TD}><span style="color:${color}">${esc(text)}</span></td></tr>`;
    }).join('');
    return `${head}<table style="border-collapse:collapse">${rows}</table>`;
}

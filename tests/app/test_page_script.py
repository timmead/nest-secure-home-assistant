"""The ingress page's inline script must parse: a syntax error blanks the whole page.

0.2.2 shipped with a stray fragment of the old enrol form handler after the new
one, so `node --check` failed and the page never loaded its state.
"""
import shutil
import subprocess
from importlib import resources

import pytest


def page_text():
    return resources.files("sac_controller").joinpath("page.html").read_text(encoding="utf-8")


def page_script():
    page = page_text()
    assert page.count("<script>") == 1
    return page[page.index("<script>") + len("<script>"):page.index("</script>")]


def node_runs(tmp_path, source, *options):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    path = tmp_path / "page.js"
    path.write_text(source, encoding="utf-8")
    proc = subprocess.run([node, *options, str(path)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def test_inline_script_parses(tmp_path):
    node_runs(tmp_path, page_script(), "--check")


@pytest.mark.parametrize("text", [
    'id="locks"',
    "Locks paired with the Guard",
    "With a code, the Guard is disarmed from Home or Away. From inside, only at the times you "
    "choose, and it is meant only for a Guard armed Home. It then stays off until somebody arms it again.",
    "Keypad unlocks from this type of lock aren't supported yet",
    "Not found in Home Assistant",
    "[hidden] { display: none !important; }",  # their own display would show them
    "#locklist .note { display: block; }",  # below the lock's name, not beside it
])
def test_the_page_has_the_lock_panel(text):
    assert text in page_text()


# Just enough of a browser to run the page's script; the scenario drives the lock panel.
STUB = r"""
const assert = require("assert");
class El {
  constructor() {
    Object.assign(this, { children: [], listeners: {}, textContent: "", value: "", className: "",
                          checked: false, disabled: false, hidden: false,
                          attributes: {}, properties: {}, style: { setProperty: (k, v) => { this.properties[k] = v; } } });
  }
  replaceChildren(...c) { this.children = c; }
  append(...c) { this.children.push(...c); }
  addEventListener(name, f) { this.listeners[name] = f; }
  querySelector() { return this.button ||= new El(); }
  setAttribute(name, value) { this.attributes[name] = value; }
  showModal() { this.open = true; }
  close() { this.open = false; }
  set innerHTML(x) { throw new Error("innerHTML"); }
}
const elements = {};
const document = { activeElement: null, createElement: () => new El(), createElementNS: () => new El(),
                   getElementById: (id) => elements[id] ||= new El() };
const listeners = {};
const window = { addEventListener: (name, f) => { listeners[name] = f; } };
let hash = "";
const location = { get hash() { return hash; },
                   set hash(to) { hash = to.startsWith("#") ? to : `#${to}`; listeners.hashchange?.(); } };
const intervals = [];
const setInterval = (f, ms) => intervals.push([f, ms]);
const timers = new Map();
let timerIds = 0;
const setTimeout = (f, ms) => { timers.set(++timerIds, { f, ms }); return timerIds; };
const clearTimeout = (id) => timers.delete(id);
// Lets 10 s pass for the requests that are waiting.
const expire = () => {
  for (const [id, { f, ms }] of [...timers]) {
    if (ms === 10000) { timers.delete(id); f(); }
  }
};
// Never settles, unless the request is aborted.
const never = (signal) => new Promise((_, reject) =>
  signal.addEventListener("abort", () => reject(new Error("aborted"))));
const reply = (status, body) =>
  ({ ok: status < 300, status, json: async () => structuredClone(body) });
const lock = (device_id, name, more = {}) =>
  ({ device_id, name, area: null, supported: true, linked: false, inside: null, found: true, ...more });
const server = {
  job: null, setup: {}, answers: {}, commands: [], down: false,
  state: "ENROLLED", route: 200, get: null, post: null, hold: null, posts: [], gets: 0,
  locks: {
    listening: true, reason: null, time_zone: "Europe/London", phone: null, phones: ["mobile_app_tims_i_phone"], job: null,
    locks: [lock("front", "<b>Front</b>", { area: "Entry Hall" }),
            lock("matter", "Matter", { supported: false }),
            lock("gone", "Attic", { supported: false, linked: true, found: false }),
            lock("early", "Early", { supported: false, linked: true, found: null }),
            lock(null, "Virtual", { supported: false })],
    last: { lock_name: "Front", slot: 0, at: Date.now() / 1000, outcome: "disarmed",
            elapsed_s: 1.4 },
  },
};
const fetch = async (url, options = {}) => {
  if (url.startsWith("controller/v2/commands/")) {
    const name = url.slice(23);
    const params = JSON.parse(options.body);
    if (name === "setup/get") {
      return reply(200, { result: { setup: { state: server.state, problems: [], version: "1", checklist: {}, ...server.setup },
                                    job: server.job } });
    }
    server.commands.push([name, params]);
    if (server.down) throw new Error("down");
    const answer = server.answers[name];
    if (!answer) return reply(404, { error: { code: "unknown_command", message: "No such command" } });
    const result = typeof answer === "function" ? answer(params) : answer;
    return result.error ? reply(400, result) : reply(200, { result });
  }
  if (url !== "controller/v1/lock-links") return reply(404, { error: "Not found" });
  if (options.method === "POST") {
    server.posts.push(JSON.parse(options.body));
    return server.post(options.signal);
  }
  server.gets += 1;
  if (server.get) return server.get(options.signal);
  const answer = reply(server.route, server.locks);
  const body = structuredClone(server.locks);
  answer.json = async () => body;
  if (server.hold) await server.hold;
  return answer;
};
"""

HELPERS = r"""
const flush = () => new Promise((done) => setImmediate(done));
const panel = () => elements.locks;
const rows = () => elements.locklist.children;
const box = (i) => rows()[i].children[1].children[1];     // unlocked with a code
const inside = (i) => rows()[i].children[2].children[1];  // unlocked from inside
const times = (i) => rows()[i].children[3];               // the days, From and Until
const day = (i, n) => times(i).children[0].children[n - 1].children[1];
const from = (i) => times(i).children[1].children[1];
const until = (i) => times(i).children[2].children[1];
const days = (i) => [1, 2, 3, 4, 5, 6, 7].filter((n) => day(i, n).checked);
const controls = (i) => [box(i), inside(i), ...[1, 2, 3, 4, 5, 6, 7].map((n) => day(i, n)), from(i), until(i)];
const label = (i) => rows()[i].children[0].children.map((c) => c.textContent);
const note = (i) => rows()[i].children.at(-1).textContent;
const text = (id) => elements[id].textContent;
const select = () => elements.locknotify;
const change = (element) => element.listeners.change();
const leave = (field, to = null) => { document.activeElement = to; field.listeners.blur({ relatedTarget: to }); };
const poll = async () => { await pollLocks(); await flush(); };
const settle = async () => { await flush(); await flush(); };
const LISTENING = "";  // nothing to say while all is well
const UNKNOWN = "Status unknown: this page can't reach the app";
// A scenario that waits for something that never happens lets node run out of work and
// exit, so only one that finishes passes.
const run = (scenario) => {
  process.exitCode = 1;
  return (async () => { await settle(); await scenario(); })()
    .then(() => { process.exitCode = 0; },
          (err) => { console.error(err); process.exit(1); });
};
"""

SCENARIO = r"""
run(async () => {
  assert.strictEqual(panel().hidden, false);
  assert(intervals.some(([f, ms]) => f === pollLocks && ms === 5000));

  // the list
  assert.deepStrictEqual(rows().map((_, i) => label(i)),
    [["<b>Front</b>", "Entry Hall"], ["Matter", ""], ["Attic", ""], ["Early", ""], ["Virtual", ""]]);
  assert.deepStrictEqual(rows().map((_, i) => box(i).checked), [false, false, true, true, false]);
  assert.deepStrictEqual(rows().map((_, i) => box(i).disabled), [false, true, false, false, true]);
  assert.strictEqual(box(0).type, "checkbox");
  const unsupported = "Keypad unlocks from this type of lock aren't supported yet";
  assert.deepStrictEqual(rows().map((_, i) => note(i)),
    ["", unsupported, "Not found in Home Assistant", "", unsupported]);
  assert.strictEqual(text("locknone"), "");
  assert.deepStrictEqual(select().children.map((o) => [o.value, o.textContent]),
    [["", "Home Assistant only"], ["mobile_app_tims_i_phone", "tims i phone"]]);
  assert.strictEqual(select().value, "");
  assert.strictEqual(text("lockstatus"), LISTENING);
  assert.strictEqual(text("lockjob"), "");

  // an unchanged list is not moved: moving a row takes the focus from it
  let moved = 0;
  const list = elements.locklist, replace = list.replaceChildren;
  list.replaceChildren = (...c) => { moved += 1; replace.apply(list, c); };
  await poll();
  assert.strictEqual(moved, 0);

  // a focused control is left alone; everything else keeps up
  document.activeElement = box(0);
  select().value = "kept";
  const focused = box(0);
  server.locks.listening = false;
  server.locks.reason = "Lost the connection to Home Assistant";
  server.locks.job = { lock_name: "Front", slot: null, at: Date.now() / 1000 };
  server.locks.locks[0].linked = true;
  server.locks.locks[2].linked = false;
  await poll();
  assert.strictEqual(box(0), focused);
  assert.strictEqual(box(0).checked, true);  // a checkbox has no half-finished edit
  assert.strictEqual(box(2).checked, false);
  assert.strictEqual(text("lockstatus"), "Not listening: Lost the connection to Home Assistant");
  assert.match(text("lockjob"), /Front was unlocked.*not disarmed yet/);
  assert(!text("lockjob").includes("slot"));
  document.activeElement = select();
  select().value = "kept";
  await poll();
  assert.strictEqual(select().value, "kept");

  // a save: nothing can be changed meanwhile, and a failure puts the control back
  server.locks.locks[0].linked = false;
  server.locks.locks[2].linked = true;
  document.activeElement = null;
  await poll();
  document.activeElement = box(0);
  let answer;
  server.post = () => new Promise((done) => { answer = done; });
  box(0).checked = true;
  change(box(0));
  assert.deepStrictEqual(server.posts.pop(), { device_id: "front", linked: true });
  assert(rows().every((_, i) => box(i).disabled) && select().disabled);
  await poll();
  assert(box(0).checked && box(0).disabled);
  answer(reply(500, { error: "The change was not saved" }));
  await flush(); await flush();
  assert.strictEqual(box(0).checked, false);
  assert.strictEqual(box(0).disabled, false);
  assert.strictEqual(box(1).disabled, true);
  assert.strictEqual(select().disabled, false);
  assert.strictEqual(text("lockerror"), "The change was not saved");
  await poll();
  assert.strictEqual(text("lockerror"), "The change was not saved");

  // a request that does not arrive
  server.post = async () => { throw new TypeError("offline"); };
  select().value = "mobile_app_tims_i_phone";
  change(select());
  await flush(); await flush();
  assert.deepStrictEqual(server.posts.pop(), { phone: "mobile_app_tims_i_phone" });
  assert.strictEqual(select().value, "");
  assert.strictEqual(select().disabled, false);
  assert.strictEqual(box(0).disabled, false);
  assert.match(text("lockerror"), /Could not reach the app/);

  // a good save clears the error; a reply asked for before it is ignored
  document.activeElement = null;
  let release;
  server.hold = new Promise((done) => { release = done; });
  const slow = pollLocks();
  server.hold = null;
  server.post = async () => {
    server.locks.locks[0].linked = true;
    return reply(200, server.locks);
  };
  box(0).checked = true;
  change(box(0));
  await flush(); await flush();
  release();
  await slow;
  assert.strictEqual(box(0).checked, true);
  assert.strictEqual(text("lockerror"), "");
  server.post = async () => reply(200, { ...server.locks, phone: null });
  select().value = "";
  change(select());
  await flush(); await flush();
  assert.deepStrictEqual(server.posts.pop(), { phone: null });

  // a chosen phone that has gone stays in the choice; no locks yet
  Object.assign(server.locks, { phone: "mobile_app_old_one", locks: [], last: null, job: null });
  await poll();
  assert.deepStrictEqual(select().children.map((o) => o.textContent),
    ["Home Assistant only", "tims i phone", "old one"]);
  assert.strictEqual(select().value, "mobile_app_old_one");
  assert.strictEqual(rows().length, 0);
  assert.strictEqual(text("locknone"), "No locks found yet.");

  // only an enrolled Guard, and only when the app has the route
  server.state = "PROVISIONED";
  await load(); await flush();
  assert.strictEqual(panel().hidden, true);
  server.state = "ENROLLED";
  await load(); await flush();
  assert.strictEqual(panel().hidden, false);
  server.route = 404;
  await poll();
  assert.strictEqual(panel().hidden, true);
  await load(); await flush();
  assert.strictEqual(panel().hidden, true);
});
"""


def in_stub_browser(tmp_path, scenario):
    node_runs(tmp_path, STUB + page_script() + HELPERS + scenario)


def test_the_lock_panel_in_a_stub_browser(tmp_path):
    in_stub_browser(tmp_path, SCENARIO)


@pytest.mark.parametrize("hang", [
    "never",  # no answer at all
    "async (signal) => ({ ok: true, status: 200, json: () => never(signal) })",  # no body
], ids=["no answer", "no body"])
def test_a_poll_that_hangs_is_given_up(tmp_path, hang):
    in_stub_browser(tmp_path, """
run(async () => {
  assert.strictEqual(text("lockstatus"), LISTENING);
  server.get = %s;
  const before = server.gets;
  const hanging = pollLocks();
  await settle();
  pollLocks();  // never more than one at a time
  await settle();
  assert.strictEqual(server.gets, before + 1);
  assert.strictEqual(text("lockstatus"), LISTENING);
  expire();
  await hanging;
  assert.strictEqual(text("lockstatus"), UNKNOWN);
  server.get = null;
  await poll();
  assert.strictEqual(text("lockstatus"), LISTENING);
});
""" % hang)


def test_a_save_that_is_never_answered_is_given_up(tmp_path):
    in_stub_browser(tmp_path, """
run(async () => {
  server.post = never;
  server.get = never;
  box(0).checked = true;
  change(box(0));
  await settle();
  assert(box(0).disabled && select().disabled);
  const before = server.gets;
  expire();
  await settle();
  assert.strictEqual(box(0).checked, false);
  assert(!box(0).disabled && !select().disabled);
  assert.match(text("lockerror"), /Could not reach the app/);
  assert.strictEqual(text("lockstatus"), UNKNOWN);
  assert.strictEqual(server.gets, before + 1);  // at once: the save may have arrived
});
""")


def test_a_lost_save_does_not_bring_back_the_old_status(tmp_path):
    in_stub_browser(tmp_path, """
run(async () => {
  server.get = async () => { throw new TypeError("offline"); };
  await poll();
  assert.strictEqual(text("lockstatus"), UNKNOWN);
  server.post = async () => { throw new TypeError("offline"); };
  box(0).checked = true;
  change(box(0));
  assert.strictEqual(text("lockstatus"), UNKNOWN);
  await settle();
  assert.strictEqual(text("lockstatus"), UNKNOWN);
  assert.strictEqual(box(0).checked, false);
  assert(!box(0).disabled);
  assert.match(text("lockerror"), /Could not reach the app/);
  // an error answer to a save is no news of the listening either
  server.post = async () => reply(500, { error: "The change was not saved" });
  change(box(0));
  await settle();
  assert.strictEqual(text("lockstatus"), UNKNOWN);
  server.post = async () => reply(200, server.locks);
  change(box(0));
  await settle();
  assert.strictEqual(text("lockstatus"), LISTENING);
});
""")


def test_a_save_that_arrived_although_its_answer_was_lost(tmp_path):
    in_stub_browser(tmp_path, """
run(async () => {
  server.get = never;
  const older = pollLocks();  // still waiting when the user clicks
  server.post = async () => {
    server.locks.locks[0].linked = true;
    server.get = null;
    throw new TypeError("connection reset");
  };
  document.activeElement = box(0);
  box(0).checked = true;
  change(box(0));
  await settle();
  await older;
  assert.strictEqual(box(0).checked, true);
  assert.strictEqual(text("lockstatus"), LISTENING);
  assert.match(text("lockerror"), /Could not reach the app/);
  // the focused box follows the app too
  server.locks.locks[0].linked = false;
  await poll();
  assert.strictEqual(box(0).checked, false);
});
""")


# One lock with a window, and what the app does with a change to it.
WINDOW = r"""
const window1 = { days: [1, 3], start_min: 420, end_min: 660 };
const front = server.locks.locks[0];
const accept = async () => {
  const { device_id, ...change } = server.posts.at(-1);
  Object.assign(server.locks.locks.find((l) => l.device_id === device_id), change);
  return reply(200, server.locks);
};
const refuse = async () => reply(500, { error: "The change was not saved" });
const CHOOSE = "Choose at least one day, and two different times";
const shown = (i) => [days(i), from(i).value, until(i).value];
"""


def test_the_setting_for_unlocking_from_inside(tmp_path):
    in_stub_browser(tmp_path, WINDOW + """
run(async () => {
  assert.deepStrictEqual([1, 2].map((n) => rows()[0].children[n].children[0].textContent),
    ["Disarm when unlocked with a code", "Disarm when unlocked from inside"]);
  assert.strictEqual(inside(0).type, "checkbox");
  assert.deepStrictEqual([inside(0).checked, times(0).hidden], [false, true]);

  // on: every day, 7 to 11
  server.post = accept;
  inside(0).checked = true;
  change(inside(0));
  assert(controls(0).every((c) => c.disabled) && select().disabled);
  await settle();
  const all = { days: [1, 2, 3, 4, 5, 6, 7], start_min: 420, end_min: 660 };
  assert.deepStrictEqual(server.posts, [{ device_id: "front", inside: all }]);
  assert.deepStrictEqual([inside(0).checked, box(0).checked, times(0).hidden], [true, false, false]);
  assert.deepStrictEqual(shown(0), [all.days, "07:00", "11:00"]);
  assert(controls(0).every((c) => !c.disabled));

  // off
  inside(0).checked = false;
  change(inside(0));
  await settle();
  assert.deepStrictEqual(server.posts.pop(), { device_id: "front", inside: null });
  assert.deepStrictEqual([inside(0).checked, times(0).hidden], [false, true]);

  // a browser may say that a field was left because it was hidden: that is no change
  from(0).value = "09:00";
  leave(from(0));
  assert.strictEqual(server.posts.length, 1);

  // what the app has saved is shown
  front.inside = window1;
  await poll();
  assert.deepStrictEqual(shown(0), [[1, 3], "07:00", "11:00"]);

  // each control says which lock it is for, in plain text
  const NAMES = ["Disarm when unlocked with a code", "Disarm when unlocked from inside",
                 "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun", "From", "Until"];
  assert.deepStrictEqual(controls(0).map((c) => c.attributes["aria-label"]), NAMES.map((n) => `${n}, <b>Front</b>`));
  front.name = "Porch";
  await poll();
  assert.deepStrictEqual(controls(0).map((c) => c.attributes["aria-label"]), NAMES.map((n) => `${n}, Porch`));
});
""")


def test_changing_the_days_and_times_of_a_lock(tmp_path):
    in_stub_browser(tmp_path, WINDOW + """
run(async () => {
  front.inside = window1;
  await poll();
  server.post = accept;

  // a day is saved at once
  day(0, 7).checked = true;
  change(day(0, 7));
  assert.deepStrictEqual(server.posts.pop(), { device_id: "front", inside: { ...window1, days: [1, 3, 7] } });
  await settle();

  // a time when the field is left, if it is another one
  leave(from(0));
  assert.strictEqual(server.posts.length, 0);
  from(0).value = "06:30";
  assert.strictEqual(from(0).listeners.change, undefined);  // fires while somebody is still typing
  const next = until(0);
  let focused = 0;
  next.focus = () => { focused += 1; document.activeElement = next; };
  leave(from(0), next);
  assert.deepStrictEqual(server.posts.pop(), { device_id: "front", inside: { days: [1, 3, 7], start_min: 390, end_min: 660 } });
  leave(from(0), next);  // disabling a field may make the browser say so again
  assert.strictEqual(server.posts.length, 0);
  document.activeElement = null;  // the next field was disabled, so it did not get the focus
  await settle();
  assert.strictEqual(focused, 1);

  // but the focus is not taken from something else
  next.value = "12:00";
  leave(next, from(0));
  document.activeElement = elements.gear;
  from(0).focus = () => { throw new Error("took the focus"); };
  await settle();
  assert.strictEqual(server.posts.pop().inside.end_min, 720);

  // midnight at the end of the day is not midnight at its start
  front.inside = { days: [1], start_min: 0, end_min: 1440 };
  await poll();
  assert.deepStrictEqual(shown(0), [[1], "00:00", "00:00"]);
  leave(until(0));
  assert.strictEqual(server.posts.length, 0);
  day(0, 2).checked = true;
  change(day(0, 2));
  assert.deepStrictEqual(server.posts.pop().inside, { days: [1, 2], start_min: 0, end_min: 1440 });
  await settle();
  assert.strictEqual(text("lockerror"), "");
});
""")


# A time is typed, then the mouse is pressed on something else: the field is left before the click counts.
PRESS = r"""
const press = (target) => { elements.locks.listeners.mousedown({ button: 0, target }); leave(until(0)); };
const release = async () => {
  listeners.mouseup();
  for (const [id, { f, ms }] of [...timers]) if (ms === 0) { timers.delete(id); f(); }
  await settle(); await settle();
};
const typed = async () => {
  front.inside = window1;
  await poll();
  server.post = accept;
  until(0).value = "12:00";
};
const later = { ...window1, end_min: 720 };
"""


@pytest.mark.parametrize("then, posts", [
    ("day(0, 7).checked = true; change(day(0, 7));", "[{ inside: { ...later, days: [1, 3, 7] } }]"),
    ("inside(0).checked = false; change(inside(0));", "[{ inside: null }]"),
    ("box(0).checked = true; change(box(0));", "[{ linked: true }, { inside: later }]"),
    ("server.post = refuse; box(0).checked = true; change(box(0));", "[{ linked: true }]"),
    ("", "[{ inside: later }]"),
], ids=["a day", "from inside", "with a code", "a save that fails", "nothing"])
def test_a_click_right_after_a_time_was_typed(tmp_path, then, posts):
    in_stub_browser(tmp_path, WINDOW + PRESS + """
run(async () => {
  await typed();
  press(box(0));
  assert.strictEqual(server.posts.length, 0);
  assert(!controls(0).some((c) => c.disabled));  // or the click would be lost
  await poll();  // a slow press
  listeners.mouseup();
  %s
  await release();
  assert.deepStrictEqual(server.posts, %s.map((change) => ({ device_id: "front", ...change })));
  if (front.inside) assert.deepStrictEqual(shown(0), [front.inside.days, "07:00", clock(front.inside.end_min)]);
  assert.strictEqual(text("lockerror"), server.post === refuse ? "The change was not saved" : "");
  // the next field that is left with the keyboard is saved at once
  if (!front.inside) return;
  server.post = accept;
  server.posts.length = 0;
  from(0).value = "08:00";
  leave(from(0));
  assert.strictEqual(server.posts.length, 1);
});
""" % (then, posts))


def test_opening_the_choice_of_phone_does_not_hold_back_a_time(tmp_path):
    in_stub_browser(tmp_path, WINDOW + PRESS + """
run(async () => {
  await typed();
  press(select());  // its menu may take the release of the mouse
  assert.deepStrictEqual(server.posts, [{ device_id: "front", inside: later }]);
});
""")


def test_days_and_times_that_cannot_be_saved(tmp_path):
    in_stub_browser(tmp_path, WINDOW + """
run(async () => {
  front.inside = window1;
  await poll();
  server.post = accept;

  for (const wrong of ["", "11:00"]) {
    from(0).value = wrong;
    leave(from(0));
    assert.strictEqual(text("lockerror"), CHOOSE);
    from(0).value = "07:00";  // as it was: nothing to save
    leave(from(0));
    assert.strictEqual(text("lockerror"), "");
  }
  for (const n of [1, 3]) { day(0, n).checked = false; }
  change(day(0, 3));
  assert.strictEqual(text("lockerror"), CHOOSE);
  assert.strictEqual(server.posts.length, 0);

  // a refresh does not undo a change that is only half made
  await poll();
  assert.deepStrictEqual(shown(0), [[], "07:00", "11:00"]);
  assert.strictEqual(text("lockerror"), CHOOSE);
  day(0, 2).checked = true;
  change(day(0, 2));
  await settle();
  assert.deepStrictEqual(server.posts.pop().inside, { ...window1, days: [2] });
  assert.strictEqual(text("lockerror"), "");

  // both times later, one after the other
  from(0).value = "11:00";
  leave(from(0), until(0));
  await poll();
  assert.deepStrictEqual([text("lockerror"), from(0).value], [CHOOSE, "11:00"]);
  until(0).value = "15:00";
  leave(until(0));
  await settle();
  assert.deepStrictEqual(server.posts.pop().inside, { days: [2], start_min: 660, end_min: 900 });
  assert.strictEqual(text("lockerror"), "");

  // another save clears the message, so what is saved is shown again
  from(0).value = "";
  leave(from(0));
  box(0).checked = true;
  change(box(0));
  await settle();
  assert.deepStrictEqual([text("lockerror"), ...shown(0)], ["", [2], "11:00", "15:00"]);

  // an error of the app is not cleared by passing through a field
  server.post = refuse;
  document.activeElement = until(0);
  day(0, 5).checked = true;
  until(0).value = "16:00";
  change(day(0, 5));
  await settle();
  assert.deepStrictEqual([text("lockerror"), ...shown(0)], ["The change was not saved", [2], "11:00", "15:00"]);
  leave(until(0));
  assert.strictEqual(text("lockerror"), "The change was not saved");

  // a lost one
  server.post = async () => { throw new TypeError("offline"); };
  inside(0).checked = false;
  change(inside(0));
  await settle();
  assert.deepStrictEqual([inside(0).checked, times(0).hidden, ...shown(0)], [true, false, [2], "11:00", "15:00"]);
});
""")


def test_a_refresh_leaves_a_time_that_is_being_changed(tmp_path):
    in_stub_browser(tmp_path, WINDOW + """
run(async () => {
  front.inside = window1;
  await poll();
  document.activeElement = until(0);
  until(0).value = "";
  front.inside = { days: [2], start_min: 480, end_min: 720 };
  front.linked = true;
  server.locks.listening = false;
  server.locks.reason = "No connection";
  await poll();
  assert.deepStrictEqual(shown(0), [[2], "07:00", ""]);
  assert.strictEqual(box(0).checked, true);
  assert.strictEqual(text("lockstatus"), "Not listening: No connection");
  document.activeElement = null;
  await poll();
  assert.deepStrictEqual(shown(0), [[2], "08:00", "12:00"]);
});
""")


NEWER = """
  // somebody else changes the window while a time field has the focus here
  front.inside = window1;
  await poll();
  server.post = accept;
  document.activeElement = until(0);
  front.inside = { days: [2], start_min: 480, end_min: 1440 };
  await poll();
  assert.deepStrictEqual(shown(0), [[2], "07:00", "11:00"]);
"""


def test_leaving_a_time_alone_keeps_a_newer_one(tmp_path):
    in_stub_browser(tmp_path, WINDOW + PRESS + "run(async () => {" + NEWER + """
  leave(until(0));
  assert.deepStrictEqual(server.posts, []);
  assert.deepStrictEqual(shown(0), [[2], "08:00", "00:00"]);
  leave(until(0));
  assert.deepStrictEqual(server.posts, []);
""" + NEWER + """
  // the same with the mouse, and a click that saves something else
  press(box(0));
  listeners.mouseup();
  box(0).checked = true;
  change(box(0));
  await release();
  assert.deepStrictEqual(server.posts, [{ device_id: "front", linked: true }]);
  assert.deepStrictEqual(shown(0), [[2], "08:00", "00:00"]);
});
""")


@pytest.mark.parametrize("edit, saved", [
    ('from(0).value = "09:00"; leave(from(0));', "{ days: [2], start_min: 540, end_min: 1440 }"),
    ('until(0).value = "10:00"; leave(until(0));', "{ days: [2], start_min: 480, end_min: 600 }"),
    ('until(0).value = "10:00"; press(box(0)); await release();', "{ days: [2], start_min: 480, end_min: 600 }"),
], ids=["from", "until", "with the mouse"])
def test_a_changed_time_does_not_bring_back_the_other_old_one(tmp_path, edit, saved):
    in_stub_browser(tmp_path, WINDOW + PRESS + "run(async () => {" + NEWER + """
  %s
  assert.deepStrictEqual(server.posts, [{ device_id: "front", inside: %s }]);
});
""" % (edit, saved))


def test_a_time_put_right_does_not_bring_back_old_days(tmp_path):
    in_stub_browser(tmp_path, WINDOW + """
run(async () => {
  front.inside = window1;
  await poll();
  server.post = accept;
  from(0).value = "";
  leave(from(0));
  front.inside = { ...window1, days: [2] };
  await poll();
  from(0).value = "08:00";
  leave(from(0));
  assert.deepStrictEqual(server.posts, [{ device_id: "front", inside: { ...window1, days: [2], start_min: 480 } }]);
});
""")


@pytest.mark.parametrize("event", ["contextmenu", "dragstart", "keydown"])
def test_a_release_of_the_mouse_that_is_never_reported(tmp_path, event):
    in_stub_browser(tmp_path, WINDOW + PRESS + """
run(async () => {
  await typed();
  elements.locks.listeners.mousedown({ button: 0, target: box(0) });
  listeners.%s();
  leave(until(0));
  assert.deepStrictEqual(server.posts, [{ device_id: "front", inside: later }]);
});
""" % event)


def test_the_windows_of_two_locks(tmp_path):
    in_stub_browser(tmp_path, WINDOW + """
run(async () => {
  server.locks.locks[1] = lock("back", "Back", { inside: { days: [6], start_min: 60, end_min: 120 } });
  front.inside = window1;
  await poll();
  server.post = accept;
  assert.deepStrictEqual([shown(0), shown(1)], [[[1, 3], "07:00", "11:00"], [[6], "01:00", "02:00"]]);

  // the message stays until both can be saved
  for (const i of [0, 1]) { from(i).value = ""; leave(from(i)); }
  from(1).value = "01:00";
  leave(from(1));
  assert.strictEqual(text("lockerror"), CHOOSE);
  from(0).value = "07:00";
  leave(from(0));
  assert.strictEqual(text("lockerror"), "");
  assert.deepStrictEqual(server.posts, []);

  day(1, 7).checked = true;
  change(day(1, 7));
  await settle();
  assert.deepStrictEqual(server.posts, [{ device_id: "back", inside: { days: [6, 7], start_min: 60, end_min: 120 } }]);
  assert.deepStrictEqual([shown(0), shown(1)], [[[1, 3], "07:00", "11:00"], [[6, 7], "01:00", "02:00"]]);
});
""")


def test_locks_that_cannot_disarm_from_inside(tmp_path):
    in_stub_browser(tmp_path, WINDOW + """
run(async () => {
  const [, matter, gone] = server.locks.locks;
  assert.deepStrictEqual([1, 4].map((i) => [box(i).disabled, inside(i).disabled]), [[true, true], [true, true]]);
  // one that has gone: each setting can be turned off, and nothing else
  assert.deepStrictEqual([box(2).disabled, inside(2).disabled], [false, true]);
  Object.assign(gone, { linked: false, inside: window1 });
  await poll();
  assert.deepStrictEqual([box(2).disabled, inside(2).disabled], [true, false]);
  assert(controls(2).slice(2).every((c) => c.disabled) && !times(2).hidden);
  server.post = accept;
  inside(2).checked = false;
  change(inside(2));
  await settle();
  assert.deepStrictEqual(server.posts, [{ device_id: "gone", inside: null }]);
  assert.deepStrictEqual([box(2).disabled, inside(2).disabled], [true, true]);
});
""")


def test_what_the_page_says_about_unlocking_from_inside(tmp_path):
    in_stub_browser(tmp_path, WINDOW + """
run(async () => {
  server.locks.job = { lock_name: "Front", slot: null, at: Date.now() / 1000, inside: true };
  await poll();
  assert.match(text("lockjob"), /^Front was unlocked from inside at [^,]+: not disarmed yet\\.$/);
  server.locks.job = { lock_name: "Front", slot: 2, at: Date.now() / 1000, inside: false };
  await poll();
  assert.match(text("lockjob"), /^Front was unlocked at .*, code slot 2: not disarmed yet\\.$/);

  server.locks.time_zone = null;
  await poll();
  assert.strictEqual(text("lockstatus"), LISTENING);  // no lock needs it
  front.inside = window1;
  await poll();
  assert.strictEqual(text("lockstatus"),
    "Unlocking from inside does nothing yet: Home Assistant's time zone is not known");
  server.locks.listening = false;
  server.locks.reason = "No connection";
  await poll();
  assert.strictEqual(text("lockstatus"), "Not listening: No connection");
});
""")


def test_page_shows_guard_address_with_both_sources():
    page = page_text()
    assert 'id="guardip"' in page
    assert 'tunnel: "auto detected"' in page
    assert "entered at Enrol" in page


def test_page_no_longer_asks_to_reserve_addresses():
    assert "reserve it" not in page_text()


def test_page_copy_matches_the_spec():
    page = page_text()
    assert ("The Guard must be on your Wi-Fi (set up over Bluetooth). Its address is in your "
            "router's device list. The app keeps track of it after enrolment.") in page
    assert ("The Guard will be told to connect to ${s.advertise_host} (${src}). The Guard is given "
            "this address once. If this host's address ever changes, the Guard must be enrolled again.") in page


PANELS = """
const rowTexts = (id) => elements[id].children.map((li) => li.textContent);
const all = (e) => [e.textContent, ...e.children.flatMap(all)].filter(Boolean);
const said = (id) => elements[id].hidden ? null : all(elements[id]).join(" | ");
const calls = (prefix) => server.commands.filter(([name]) => name.startsWith(prefix) && !name.endsWith("/get"));
"""


def test_what_has_not_arrived_is_shown_only_where_it_matters(tmp_path):
    in_stub_browser(tmp_path, PANELS + """
const group = (name, state, reason = null) => ({ name, state, reason, detail: "Guard answered x" });
const screens = ["peopleconcern", "roomsconcern", "optionsconcern"];
const see = async (groups, pins = {}) => {
  server.answers["settings/get"] = { state: "pending", groups, users: [], detects: [], pins };
  await delivery();
  return screens.map(said);
};
run(async () => {
  server.answers["settings/get"] = { state: "inactive", groups: [], users: [], detects: [], pins: null };
  await delivery();
  assert.strictEqual(elements.resendrow.hidden, true);
  assert.deepStrictEqual(screens.map(said), [null, null, null]);
  // on its way, or of no concern to anyone
  assert.deepStrictEqual(await see([group("passcodes", "delivered"), group("motion", "sending"),
    group("location", "pending", "retrying"), group("chimes", "refused"), group("detects", "pending")]), [null, null, null]);
  assert.strictEqual(elements.resendrow.hidden, false);
  assert.deepStrictEqual(await see([group("passcodes", "pending", "guard_offline"), group("location", "refused"),
    group("motion", "pending", "armed")]), [
    "The Guard is offline. Changes to PINs reach it when it is back.",
    "The Guard did not accept the last change. | Try again", "Changes reach the Guard once the alarm is off."]);
  assert.match((await see([], { overdue: true }))[0], /^The Guard has not confirmed the last change.*Try again$/);
  assert.match((await see([], { refused: true, overdue: true }))[0], /^The Guard did not accept .*Old PINs may still work/);

  server.answers["settings/retry"] = server.answers["settings/resend"] = server.answers["settings/get"];
  elements.peopleconcern.children[2].listeners.click(); await settle();
  elements.deliveryresend.listeners.click(); await settle();
  assert.deepStrictEqual(calls("settings/"), [["settings/retry", {}], ["settings/resend", {}]]);
  assert.strictEqual(text("deliveryresult"), "The settings are being sent again.");
  server.down = true;
  elements.deliveryresend.listeners.click(); await settle();
  assert.strictEqual(text("deliveryresult"), "Could not reach the app. Try again.");
});
""")


def test_nothing_lists_the_groups_of_settings():
    page = page_text()
    assert "Settings on the Guard" not in page and "deliverygroups" not in page


HOME = """
const detect = (id, more = {}) => ({ id, name: "Detect " + id, room: null, placement: "door", online: true, open: false,
                                     last_motion: null, tampered: false, battery: "ok", ...more });
const alarm = (more = {}) => ({ id: "g", name: "Guard", online: true, stale: false, mode: "disarmed", phase: "disarmed",
  countdown_ends: null, pin_to_arm: false, tampered: false, power: { mains: true, battery_pct: 90, battery: "ok" },
  problems: [], detects: [], ...more });
const see = async (more) => {
  server.answers["alarm/get"] = { server_time: Date.now(), guard: more && alarm(more) };
  await loadHome();
  return [elements.dial.className, text("headline"), text("detail")];
};
const enabled = () => ["disarmed", "home", "away"].filter((m) => !elements[`mode-${m}`].disabled);
const press = async (id) => { elements[id].listeners.click(); await settle(); await settle(); };
const key = async (k) => { elements.pinkeys.children[KEYS.indexOf(k)].listeners.click(); await settle(); await settle(); };
"""


def test_the_home_screen(tmp_path):
    in_stub_browser(tmp_path, PANELS + HOME + """
run(async () => {
  assert.deepStrictEqual(await see(null), ["dial old", "Waiting", "for the Guard to connect"]);
  assert.deepStrictEqual(enabled(), []);
  assert.deepStrictEqual(await see({}), ["dial disarmed", "Off", "Disarmed"]);
  assert.deepStrictEqual(enabled(), ["home", "away"]);
  assert.strictEqual((await see({ detects: [detect("a")] }))[2], "Everything is closed");
  assert.strictEqual((await see({ detects: [detect("a", { open: true })] }))[2], "1 open");
  assert.deepStrictEqual(await see({ mode: "home", phase: "armed" }), ["dial armed", "Home", "Armed"]);
  assert.deepStrictEqual(enabled(), ["disarmed", "away"]);

  // the ring starts whole and runs down with the time that is left
  const ends = Date.now() + 60000;
  assert.deepStrictEqual(await see({ mode: "away", phase: "arming", countdown_ends: ends }),
    ["dial arming", "Arming", "Leave within 60 s"]);
  assert(parseFloat(elements.dial.properties["--left"]) > 99);
  countdown.whole = 120000; renderDial();
  assert(Math.abs(parseFloat(elements.dial.properties["--left"]) - 50) < 1);
  assert.deepStrictEqual(await see({ mode: "away", phase: "entry_delay" }),
    ["dial entry_delay", "Disarm now", "The alarm is about to sound"]);
  assert.strictEqual(elements.dial.properties["--left"], "100.0%");
  assert.strictEqual(elements["mode-disarmed"].className, "urgent");
  assert.deepStrictEqual(enabled(), ["disarmed"]);  // arming again could end the entry delay
  assert.deepStrictEqual(await see({ mode: "away", phase: "alarm" }), ["dial alarm", "Alarm", "The siren is sounding"]);

  // the worst sensors first; problems on their own
  await see({ tampered: true, power: { mains: false }, problems: [{ label: "Mains power disconnected" }, { label: "Odd" }],
    detects: [detect("a"), detect("b", { open: true, room: "Den" }), detect("c", { online: false }), detect("d", { battery: "low" })] });
  assert.deepStrictEqual(elements.sensors.children.map((r) => all(r).join(" ")),
    ["Detect c Offline", "Detect b Den Open", "Detect d Battery low Closed", "Detect a Closed"]);
  assert.strictEqual(said("attention"), "The Guard has been tampered with | The Guard is running on its battery | Odd");

  // the last known state is not shown as the present one, and nothing can be sent
  assert.strictEqual((await see({ online: false, mode: "away", phase: "armed" }))[0], "dial old");
  assert.strictEqual(text("oldreason"), "The Guard is offline. This is its last known state.");
  assert.deepStrictEqual(enabled(), []);
  await see({ mode: "away", phase: "armed" });
  server.down = true; await loadHome();
  assert.deepStrictEqual([elements.dial.className, text("headline"), elements.oldstate.hidden], ["dial old", "Away", false]);
  assert.deepStrictEqual(enabled(), []);
});
""")


def test_arming_and_disarming_on_the_page(tmp_path):
    in_stub_browser(tmp_path, PANELS + HOME + """
const PIN = { error: { code: "pin_required", message: "Enter a PIN" } };
run(async () => {
  await see({});
  server.answers["alarm/arm"] = { ok: true, outcome: "OK", detail: null };
  await press("mode-away"); await press("mode-home");
  assert.deepStrictEqual(calls("alarm/"), [["alarm/arm", { admin: true, mode: "AWAY_AND_GUARDING" }],
                                           ["alarm/arm", { admin: true, mode: "HOME_AND_GUARDING" }]]);
  assert.strictEqual(text("notice"), "");
  // a PIN is asked for only if one is needed, and does not stay on the page
  await see({ mode: "away", phase: "armed" });
  server.answers["alarm/disarm"] = ({ pin }) => pin ? { ok: false, outcome: "INVALID_PIN", detail: null } : PIN;
  await press("mode-disarmed");
  assert.strictEqual(elements.pinask.open, true);
  for (const k of "123") await key(k);
  await key("✓");
  assert.strictEqual(elements.pinask.open, true);  // too short
  await key("4");
  assert.strictEqual(text("pindots"), "••••");
  await key("✓");
  assert.deepStrictEqual([elements.pinask.open, text("pindots"), text("notice")], [false, "", "That PIN is not right."]);
  assert.deepStrictEqual(calls("alarm/disarm").at(-1), ["alarm/disarm", { admin: true, pin: "1234" }]);
  const sent = calls("alarm/disarm").length;
  await press("mode-disarmed"); await key("7"); await key("✕");
  assert.deepStrictEqual([elements.pinask.open, text("pindots")], [true, ""]);  // first it clears
  await key("✕");
  assert.strictEqual(calls("alarm/disarm").length, sent + 1);  // only the first question
  assert.strictEqual(text("notice"), "");
  // a refusal is certain; no answer is not
  server.answers["alarm/disarm"] = { ok: false, outcome: "FAILED", detail: "guard_not_connected" };
  await press("mode-disarmed");
  assert.strictEqual(text("notice"), "The Guard is offline.");
  const unsure = "The Guard has not confirmed that it is disarmed. It may still do so.";
  server.answers["alarm/disarm"] = { ok: false, outcome: "FAILED", detail: "timeout" };
  await press("mode-disarmed");
  assert.strictEqual(text("notice"), unsure);
  server.down = true;
  await press("mode-disarmed");
  assert.strictEqual(text("notice"), unsure);
});
""")


def test_one_screen_at_a_time(tmp_path):
    in_stub_browser(tmp_path, PANELS + """
const at = () => Object.keys(SCREENS).filter((name) => !elements[`view-${name}`].hidden).join();
const steps = () => ["provision", "enrol", "setup", "ready"].filter((id) => !elements[id].hidden).join();
const go = (to) => { location.hash = to; return at(); };
run(async () => {
  assert.strictEqual(at(), "home");
  assert.deepStrictEqual(["/settings", "/rooms", "/support", "/nowhere", "/setup", "/person"].map(go),
    ["settings", "rooms", "support", "home", "home", "people"]);
  assert.strictEqual(text("backto"), "Settings");
  // before the setup is over there is only the setup, one step at a time
  for (const [state, step, shown] of [["UNPROVISIONED", "provision", "provision"], ["PROVISIONED", "enrol", "enrol"],
                                      ["ENROLLED", "finish", "setup"]]) {
    server.state = state; server.setup = { step };
    await load();
    assert.deepStrictEqual([at(), steps()], ["setup", shown]);
    assert.deepStrictEqual(["/home", "/people", "/settings"].map(go), ["setup", "setup", "settings"]);
    assert.strictEqual(elements.alarmnav.hidden, true);
    go("/home");
  }
  assert.strictEqual(text("stepname"), "Step 3 of 3");
  // the owner is saved before the rest has reached the Guard
  const job = (state) => ({ id: "j", kind: "finish_setup", state, error: null, steps: [] });
  server.setup = { step: "done" }; server.job = job("running");
  await load();
  assert.deepStrictEqual([at(), steps(), elements.setupskip.hidden], ["setup", "setup", true]);
  server.job = job("failed"); await load();
  assert.deepStrictEqual([steps(), elements.setupskip.hidden], ["setup", false]);
  server.job = job("succeeded"); await load();
  assert.deepStrictEqual([at(), steps()], ["setup", "ready"]);
  elements.readydone.listeners.click();
  assert.strictEqual(at(), "home");
  await load();
  assert.strictEqual(at(), "home");
  // a fault has no step; its reason is above every screen
  server.state = "FAULT"; server.setup = { step: null, problems: ["The address changed"] }; await load();
  assert.strictEqual(at(), "support");
  assert.strictEqual(said("problems"), "The address changed");
});
""")


PEOPLE = """
const pin = (more = {}) => ({ state: "active", enabled: true, guard_owner: false, schedule: null,
                              in_schedule: true, viewed: null, ...more });
const who = (id, name, more = {}) => ({ id, name, owner: false, admin: false, active: true, disarm: "no",
                                        can_sign_in: true, revision: "r-" + id, pin: null, ...more });
const press = async (id) => { (elements[id].onclick || elements[id].listeners.click)(); await settle(); };
const row = (i) => all(elements.peoplelist.children[i]);
const open = (i) => elements.peoplelist.children[i].listeners.click();
"""


def test_the_people_panel(tmp_path):
    in_stub_browser(tmp_path, PANELS + PEOPLE + """
run(async () => {
  const schedule = { days: [1, 2], start_min: 540, end_min: 1440, start_date: null, end_date: "2027-02-01" };
  const list = { known: true, removing: [{ name: "Old" }],
    others: [{ id: "user_7", name: "<b>Guest</b>", guard_owner: false, state: "active" }],
    people: [who("o", "Tina", { owner: true, disarm: "yes", pin: pin({ guard_owner: true }) }),
             who("jo", "<b>Jo</b>", { active: false, pin: pin({ state: "changing", schedule }) }),
             who("sam", "Sam"), who("cat", "Cat", { can_sign_in: false, disarm: null })] };
  server.answers["people/list"] = list;
  await loadPeople();
  assert.strictEqual(elements.people.hidden, false);
  assert.deepStrictEqual(row(0), ["Tina", "Owner"]);
  assert.deepStrictEqual(row(1), ["<b>Jo</b>", "PIN is off · May not disarm in Home Assistant", "The old PIN may still work"]);
  assert.deepStrictEqual(row(2), ["Sam", "No PIN · May not disarm in Home Assistant"]);
  assert.deepStrictEqual(row(3), ["Cat", "No PIN"]);
  assert.deepStrictEqual(row(4), ["Old", "Removed, but the PIN may still work on the Guard"]);
  assert.strictEqual(personNotes({ ...list.people[1], active: true }),
    "PIN Mon, Tue 09:00 to 00:00, until 2027-02-01 · May not disarm in Home Assistant");
  const before = elements.peoplelist.children;
  await loadPeople();
  assert.strictEqual(elements.peoplelist.children, before);  // unchanged rows keep the focus

  // the owner cannot be limited or removed
  open(0);
  assert(elements.personlimits.hidden && elements.personclear.hidden && !elements.personpinrow.hidden);
  assert.deepStrictEqual([location.hash, text("title"), elements["view-person"].hidden], ["#/person", "Tina", false]);

  // an existing schedule comes back as it was
  open(1);
  assert(!elements.personlimits.hidden && !elements.personschedule.hidden);
  elements.personend.value = "18:30";
  let sent;
  server.answers["people/set"] = (params) => { sent = params; return list; };
  await press("personsave");
  assert.deepStrictEqual(sent, { id: "jo", revision: "r-jo", values: { enabled: true, schedule:
    { days: [1, 2], start_min: 540, end_min: 1110, start_date: null, end_date: "2027-02-01" } } });
  assert(elements.personedit.hidden);
  assert.strictEqual(location.hash, "#/people");

  // view, and hide again
  server.answers["people/view_pin"] = { pin: "1234" };
  open(1);
  await press("personview");
  assert.strictEqual(text("personshown"), "1234");
  open(2);
  assert.strictEqual(text("personshown"), "");

  // a new PIN; a refusal keeps what was typed
  assert(elements.personpinrow.hidden && elements.personclear.hidden);
  server.answers["people/suggest_pin"] = { pin: "482915" };
  await press("personsuggest");
  server.answers["people/set"] = { error: { code: "pin_not_unique", message: "Choose another one." } };
  await press("personsave");
  assert.strictEqual(text("personresult"), "Choose another one.");
  assert.strictEqual(elements.personpin.value, "482915");
  await press("personclose");
  assert.strictEqual(elements.personpin.value, "");

  // the right to disarm alone, for somebody without a PIN; nobody signs in as Cat
  open(2);
  assert.strictEqual(elements.persondisarm.value, "no");
  elements.persondisarm.value = "pin";
  server.answers["people/set"] = (params) => { sent = params; return list; };
  await press("personsave");
  assert.deepStrictEqual(sent, { id: "sam", revision: "r-sam", values: { disarm: "pin" } });
  open(3);
  assert.strictEqual(elements.personright.hidden, true);

  // removing takes two presses
  open(1);
  server.answers["people/clear"] = list;
  await press("personclear");
  assert.deepStrictEqual(calls("people/clear"), []);
  await press("personclear");
  assert.deepStrictEqual(calls("people/clear"), [["people/clear", { id: "jo" }]]);

  // a user from before
  const [, select, connect, remove] = elements.peopleothers.children[0].children;
  assert.deepStrictEqual(select.children.map((o) => o.value), ["", "sam", "cat"]);
  server.answers["people/connect"] = server.answers["people/remove_other"] = list;
  connect.listeners.click(); await settle();
  assert.deepStrictEqual(calls("people/connect"), []);
  select.value = "sam";
  connect.listeners.click(); await settle();
  assert.deepStrictEqual(calls("people/connect"), [["people/connect", { id: "sam", guard_user: "user_7" }]]);
  remove.onclick(); remove.onclick(); await settle();
  assert.deepStrictEqual(calls("people/remove_other"), [["people/remove_other", { guard_user: "user_7" }]]);
});
""")


JOBS = """
const job = (kind, state, more = {}) => ({ id: "j-1", kind, state, error: null, steps: [], ...more });
"""


def test_enrolment_on_the_page(tmp_path):
    in_stub_browser(tmp_path, PANELS + JOBS + """
run(async () => {
  server.state = "PROVISIONED";
  server.answers["setup/enrol"] = () => ({ ...(server.job = job("enrol", "running")), attached: false });
  server.answers["jobs/get"] = { id: "j-1", log: ["line <b>one</b>"] };
  elements.guardaddr.value = "192.168.1.50"; elements.guardcode.value = "AB12CD";
  elements.enrolbutton.listeners.click(); await settle();
  assert.deepStrictEqual(calls("setup/"), [["setup/enrol", { guard_ip: "192.168.1.50", entry_key: "AB12CD" }]]);
  assert.strictEqual(elements.guardcode.value, "");
  assert.strictEqual(elements.enrolbutton.disabled, true);
  assert.strictEqual(text("enrolresult"), "Enrolling… this can take two minutes.");
  assert.strictEqual(elements.enroldetails.hidden, true);
  server.job = job("enrol", "failed", { error: { code: "enrol_failed", message: "connect: x" } });
  await load(); await settle();
  assert.strictEqual(text("enrolresult"), "Enrolment failed: connect: x");
  assert.strictEqual(elements.enrolbutton.disabled, false);
  assert.strictEqual(elements.enroldetails.hidden, false);
  assert.ok(text("enrollog").includes("line <b>one</b>"));
  // refused before it starts: the reason stays although the last job is still there
  server.answers["setup/enrol"] = { error: { code: "invalid", message: "The Entry Key is wrong" } };
  elements.enrolbutton.listeners.click(); await settle();
  await load();
  assert.strictEqual(text("enrolresult"), "The Entry Key is wrong");
});
""")


def test_finish_setup_on_the_page(tmp_path):
    in_stub_browser(tmp_path, PANELS + JOBS + """
run(async () => {
  const running = job("finish_setup", "running", { steps: [{ name: "send", state: "running", detail: "" }] });
  server.answers["setup/finish"] = () => ({ ...(server.job = running), attached: true });
  elements.ownername.value = "Tim"; elements.ownerpin.value = "482915";
  elements.setupbutton.listeners.click(); await settle();
  assert.strictEqual(elements.ownerpin.value, "");
  assert.strictEqual(elements.setupbutton.disabled, true);
  assert.deepStrictEqual(rowTexts("setupsteps"),
    ["Send the settings to the Guard …", "This was already running, so what you just entered was not used."]);
  server.job = { ...running, id: "j-2", state: "failed", steps: [{ name: "send", state: "failed", detail: "" }],
                 error: { code: "interrupted", message: "The app restarted" } };
  await load();
  assert.deepStrictEqual(rowTexts("setupsteps"), ["Send the settings to the Guard ✗", "The app restarted"]);
  assert.strictEqual(elements.setupbutton.disabled, false);
});
""")


def test_the_options_panel(tmp_path):
    in_stub_browser(tmp_path, PANELS + """
const fields = { exit_allowance_sec: { type: "choice", choices: [0, 30, 60] },
  microphone_enabled: { type: "boolean" },
  home_glass_break_enabled: { type: "boolean", requires: "microphone_enabled" },
  prealarm_home_sec: { type: "choice", choices: [0, 15] },
  from_a_newer_app: { type: "boolean" } };
const options = (revision, values) => ({ revision, fields, values: { exit_allowance_sec: 60,
  microphone_enabled: true, home_glass_break_enabled: true, prealarm_home_sec: null, from_a_newer_app: true, ...values } });
const input = (name) => optionInputs.get(name);
run(async () => {
  server.answers["options/get"] = { error: { code: "not_ready", message: "Finish setup first" } };
  await loadOptions();
  assert.strictEqual(elements.options.hidden, true);
  server.answers["options/get"] = options("r1", {});
  await loadOptions();
  assert.strictEqual(elements.options.hidden, false);
  assert.deepStrictEqual(input("exit_allowance_sec").children.map((o) => o.textContent), ["None", "30 seconds", "1 min"]);
  assert.strictEqual(input("prealarm_home_sec").value, "");
  assert.strictEqual(optionInputs.has("from_a_newer_app"), false);
  // each change is saved at once; switching the microphone off takes the glass sensing with it
  const change = async (name, set) => { Object.assign(input(name), set); input(name).listeners.change(); await settle(); };
  server.answers["options/set"] = ({ values }) => options("r2", values);
  await change("microphone_enabled", { checked: false });
  assert.deepStrictEqual(calls("options/"), [["options/set", { revision: "r1",
    values: { microphone_enabled: false, home_glass_break_enabled: false } }]]);
  assert.deepStrictEqual([input("home_glass_break_enabled").disabled, input("exit_allowance_sec").disabled], [true, false]);
  // changed elsewhere: shows what is saved
  server.answers["options/set"] = { error: { code: "conflict", message: "Changed in the meantime" } };
  server.answers["options/get"] = options("r3", { exit_allowance_sec: 30 });
  await change("exit_allowance_sec", { value: "0" });
  assert.strictEqual(text("optionresult"), "Changed in the meantime");
  assert.strictEqual(input("exit_allowance_sec").value, "30");
  // refused: shows the old value again
  server.answers["options/set"] = { error: { code: "invalid", message: "No" } };
  await change("exit_allowance_sec", { value: "0" });
  assert.deepStrictEqual([text("optionresult"), input("exit_allowance_sec").value], ["No", "30"]);
  server.answers["options/set"] = ({ values }) => options("r4", values);
  await change("prealarm_home_sec", { value: "15" });
  assert.deepStrictEqual([text("optionresult"), input("prealarm_home_sec").value], ["", "15"]);
});
""")


def test_the_rooms_panel(tmp_path):
    in_stub_browser(tmp_path, PANELS + """
const areas = [{ id: "ens", name: "Ensuite", spoken: "Bathroom" }, { id: "hall", name: "Hallway", spoken: "Hallway" },
               { id: "util", name: "<b>Utility</b>", spoken: null }];
const device = (id, area, pending = false) => ({ id, name: "Device " + id, kind: "detect", area, pending });
const list = (...devices) => ({ known: true, areas, devices });
const choice = (i) => elements.roomlist.children[i].children[1];
const says = (i) => all(elements.roomlist.children[i].children[0])[1] || "";
run(async () => {
  server.answers["rooms/list"] = { known: false, areas: [], devices: [] };
  await loadRooms();
  assert.match(elements.roomlist.children[0].textContent, /needs version 0\\.4\\.0/);
  server.answers["rooms/list"] = list(device("a", "ens"), device("b", "hall"), device("c", "util"), device("d", null));
  await loadRooms();
  assert.strictEqual(elements.rooms.hidden, false);
  assert.deepStrictEqual([0, 1, 2, 3].map(says),
    ['Spoken as "Bathroom"', "", "Not spoken", ""]);
  assert.deepStrictEqual([0, 3].map((i) => choice(i).value), ["ens", ""]);
  assert.deepStrictEqual(choice(0).children.map((o) => o.textContent), ["No area", "Ensuite", "Hallway", "<b>Utility</b>"]);
  const before = elements.roomlist.children;
  await loadRooms();
  assert.strictEqual(elements.roomlist.children, before);

  let sent;
  server.answers["rooms/set"] = (params) => { sent = params; return list(device("a", "hall", true)); };
  choice(0).value = "hall";
  choice(0).listeners.change();
  await settle();
  assert.deepStrictEqual(sent, { device: "a", area: "hall" });
  assert.strictEqual(says(0), "Waiting for Home Assistant");

  // a refusal shows what is saved
  server.answers["rooms/set"] = { error: { code: "not_found", message: "There is no such area" } };
  choice(0).value = "util";
  choice(0).listeners.change();
  await settle();
  assert.strictEqual(text("roomresult"), "There is no such area");
  assert.strictEqual(choice(0).value, "ens");
});
""")


DETECTS = """
const fields = { name: { type: "text", max: 40 }, placement: { type: "choice", choices: ["door", "window", "wall"] },
  chime: { type: "choice", choices: ["off", "single"], placements: ["door", "window"] },
  quiet_open: { type: "boolean", placements: ["door", "window"] }, motion: { type: "boolean", placements: ["door"] },
  pathlight: { type: "choice", choices: ["off", "low"], placements: ["door", "wall"] },
  alarm_home: { type: "boolean" }, alarm_away: { type: "boolean" } };
const detect = (id, name, placement, more = {}) => ({ id, revision: "r" + id, online: true, battery: "ok", serial: "S1",
  version: "1", settings: "delivered", ...more, values: { name, placement, chime: "single", quiet_open: true,
  motion: true, pathlight: "low", alarm_home: false, alarm_away: true } });
const list = (...detects) => ({ detects, fields, quiet_open: true, pairing: null });
const settings = () => elements.detectsettings.children.filter((c) => c.className === "card").flatMap((c) => c.children);
const named = (name) => settings().find((l) => all(l.children[0])[0] === name);
server.answers["rooms/list"] = { known: true, areas: [{ id: "hall", name: "Hall", spoken: "Hallway" }],
  devices: [{ id: "a", name: "Front", area: "hall", pending: false }] };
"""


def test_the_detects_screens(tmp_path):
    in_stub_browser(tmp_path, PANELS + DETECTS + """
run(async () => {
  server.answers["detects/list"] = list();
  location.hash = "/detects"; await settle();
  assert.deepStrictEqual([elements.detectlist.hidden, elements.nodetects.hidden], [true, false]);
  location.hash = "/detect"; await settle();
  assert.strictEqual(screen, "detects");  // none is open

  server.answers["detects/list"] = list(detect("a", "<b>Front</b>", "door"),
    detect("b", "Hall", "wall", { online: false, settings: "refused" }));
  await loadDetects();
  assert.deepStrictEqual(all(elements.detectlist.children[0]), ["<b>Front</b>", "Door"]);
  assert.deepStrictEqual(all(elements.detectlist.children[1]), ["Hall", "Wall", "Offline"]);
  assert.strictEqual(elements.detectsconcern.hidden, false);

  elements.detectlist.children[0].listeners.click(); await settle();
  assert.deepStrictEqual([screen, text("title"), elements.detectroom.value], ["detect", "<b>Front</b>", "hall"]);
  assert.deepStrictEqual(settings().map((l) => all(l.children[0])[0]), ["Mounted on", "When armed Home", "When armed Away",
    "Chime when opened", "Quiet open", "Senses motion", "Night light when you walk past"]);

  let sent;
  server.answers["detects/set"] = (p) => { sent = p; return list(detect("a", "Front", "window"), detect("b", "Hall", "wall")); };
  const placement = named("Mounted on").children[1];
  placement.value = "window"; placement.listeners.change(); await settle();
  assert.deepStrictEqual(sent, { id: "a", revision: "ra", values: { placement: "window" } });
  assert.deepStrictEqual(settings().map((l) => all(l.children[0])[0]).slice(3), ["Chime when opened", "Quiet open"]);

  // a refusal shows what is saved
  server.answers["detects/set"] = { error: { code: "invalid", message: "Give it a name" } };
  elements.detectname.value = " "; elements.detectname.listeners.change(); await settle(); await settle();
  assert.deepStrictEqual([text("detectresult"), elements.detectname.value], ["Give it a name", "<b>Front</b>"]);

  server.answers["detects/list"] = { ...list(detect("a", "Front", "door")), quiet_open: false };
  await loadDetects();
  const quiet = named("Quiet open");
  assert.deepStrictEqual([quiet.children[1].disabled, quiet.children[1].checked], [true, false]);

  // removing asks twice, and does not carry over to another Detect
  elements.detectremove.onclick();
  showDetect(detect("b", "Hall", "wall")); showDetect(detect("a", "Front", "door"));
  server.answers["detects/remove"] = (p) => { sent = p; return list(); };
  elements.detectremove.onclick(); await settle();
  assert.notDeepStrictEqual(sent, { id: "a" });
  elements.detectremove.onclick(); await settle();
  assert.deepStrictEqual([sent, screen], [{ id: "a" }, "detects"]);
});
""")


def test_the_tags_screens(tmp_path):
    in_stub_browser(tmp_path, PANELS + """
const tag = (id, name, more = {}) => ({ id, name, serial: "S1", person: "user:jo", person_name: "Jo", enabled: true,
  active: true, revision: "r" + id, ...more });
const list = (...tags) => ({ tags, max: 10, people: [{ id: "user:jo", name: "Jo" }, { id: "user:sam", name: "Sam" }] });
run(async () => {
  server.answers["tags/list"] = list();
  location.hash = "/tags"; await settle();
  assert.deepStrictEqual([elements.taglist.hidden, elements.notags.hidden], [true, false]);
  location.hash = "/tag"; await settle();
  assert.strictEqual(screen, "tags");  // none is open

  server.answers["tags/list"] = list(tag("a", "<b>Keys</b>"), tag("b", "Bag", { enabled: false, active: false }),
    tag("c", "Car", { active: false }), tag("d", "Old", { person: null, person_name: "Guest" }));
  await loadTags();
  assert.deepStrictEqual(elements.taglist.children.map((r) => all(r)), [["<b>Keys</b>", "Jo"], ["Bag", "Jo · Disabled"],
    ["Car", "Jo · Off, because the PIN is"], ["Old", "Guest"]]);

  elements.taglist.children[3].listeners.click(); await settle();
  assert.deepStrictEqual(elements.tagperson.children.map((o) => o.textContent), ["Guest", "Jo", "Sam"]);
  elements.taglist.children[1].listeners.click(); await settle();
  assert.deepStrictEqual([elements.tagname.disabled, elements.tagperson.disabled, elements.tagremove.disabled],
                         [true, true, false]);
  elements.taglist.children[2].listeners.click(); await settle();
  assert.deepStrictEqual([elements.tagname.disabled, elements.tagperson.disabled], [false, false]);
  assert.deepStrictEqual([text("title"), elements.tagwhy.hidden], ["Car", false]);
  elements.taglist.children[0].listeners.click(); await settle();
  assert.deepStrictEqual([screen, text("title"), elements.tagperson.value, elements.tagenabled.checked, elements.tagwhy.hidden],
                         ["tag", "<b>Keys</b>", "user:jo", true, true]);

  const sent = [];
  server.answers["tags/set"] = (p) => { sent.push(p); return list(tag("a", "Keys", { revision: "new" }), tag("b", "Bag")); };
  elements.tagname.value = " Keys "; elements.tagname.listeners.change(); await settle(); await settle();
  elements.tagperson.value = "user:sam"; elements.tagperson.listeners.change(); await settle(); await settle();
  elements.tagenabled.checked = false; elements.tagenabled.listeners.change(); await settle(); await settle();
  assert.deepStrictEqual(sent, [{ id: "a", revision: "ra", values: { name: "Keys" } },
    { id: "a", revision: "new", values: { person: "user:sam" } }, { id: "a", revision: "new", values: { enabled: false } }]);

  // pressing the switch leaves the name, which saves that first
  elements.tagname.value = "Mine"; elements.tagname.listeners.change();
  elements.tagenabled.checked = false; elements.tagenabled.listeners.change();
  for (let i = 0; i < 4; i++) await settle();
  assert.deepStrictEqual(sent.splice(3).map((p) => p.values), [{ name: "Mine" }, { enabled: false }]);

  // a refusal shows what is saved
  server.answers["tags/set"] = { error: { code: "conflict", message: "Changed" } };
  elements.tagenabled.checked = false; elements.tagenabled.listeners.change(); await settle(); await settle();
  assert.deepStrictEqual([text("tagresult"), elements.tagenabled.checked], ["Changed", true]);

  // removing asks twice, and does not carry over to another Tag
  server.answers["tags/remove"] = (p) => { sent.push(p); return list(); };
  elements.tagremove.onclick();
  showTag(tag("b", "Bag")); showTag(tag("a", "Keys"));
  elements.tagremove.onclick(); await settle();
  assert.strictEqual(sent.length, 3);
  elements.tagremove.onclick(); await settle(); await settle();
  assert.deepStrictEqual([sent[3], screen], [{ id: "a" }, "tags"]);
});
""")


def test_tags_that_have_not_arrived(tmp_path):
    in_stub_browser(tmp_path, PANELS + """
const see = async (state, reason = null, pins = {}) => {
  server.answers["settings/get"] = { state: "pending", users: [], detects: [], pins,
    groups: [{ name: "nest_tags", state, reason, detail: "" }] };
  await delivery();
  return elements.tagsconcern.hidden ? null : elements.tagsconcern.shown;
};
run(async () => {
  assert.strictEqual(await see("delivered", null, { refused: true, overdue: true }), null);
  assert.strictEqual(await see("sending"), null);
  assert.strictEqual(await see("pending", "after_passcodes"), null);
  assert.strictEqual(await see("pending", "retrying"), "late");
  assert.strictEqual(await see("pending", "after_passcodes", { overdue: true }), "late");
  assert.strictEqual(await see("pending", "after_passcodes", { refused: true }), "refused");
  assert.strictEqual(await see("refused"), "refused");
  assert.strictEqual(await see("pending", "guard_offline"), "guard_offline");
});
""")


def test_pairing_a_detect_on_the_page(tmp_path):
    in_stub_browser(tmp_path, PANELS + DETECTS + """
const job = (state, at, more = {}) => ({ id: "j-1", kind: "pair_detect", state, error: null, result: null, steps:
  ["connect", "find", "join", "register", "save"].map((name, i) => ({ name, detail: "",
    state: i < at ? "done" : i > at ? "pending" : state === "running" ? "running" : state })), ...more });
run(async () => {
  server.job = { ...job("succeeded", 5), id: "j-0" };  // an old one says nothing
  location.hash = "/pair"; await load(); await settle();
  assert.deepStrictEqual([elements.pairjob.hidden, elements.pairform.hidden], [true, false]);
  assert.deepStrictEqual(elements.pairroom.children.map((o) => o.textContent), ["No area", "Hall"]);

  let sent;
  const fill = () => { $("paircode").value = "AB12CD"; $("pairplacement").value = "window";
                       $("pairname").value = "Pantry"; $("pairroom").value = "hall"; };
  fill();
  server.answers["detects/pair"] = { error: { code: "armed", message: "Turn the alarm off first" } };
  await elements.pairbutton.listeners.click();
  assert.deepStrictEqual([text("pairresult"), elements.pairjob.hidden, elements.paircode.value],
                         ["Turn the alarm off first", true, "AB12CD"]);

  server.answers["detects/pair"] = (p) => { sent = p; server.job = job("running", 1); return server.job; };
  await elements.pairbutton.listeners.click(); await settle();
  assert.deepStrictEqual(sent, { entry_key: "AB12CD", placement: "window", name: "Pantry", area: "hall" });
  assert.deepStrictEqual([elements.pairform.hidden, elements.pairjob.hidden, text("pairtitle"), text("pairresult")],
                         [true, false, "Pairing…", ""]);
  assert.strictEqual(elements.pairsteps.children[0].textContent, "Reach the Guard ✓");

  server.job = job("failed", 1, { error: { code: "detect_not_found", message: "Not found" } });
  server.answers["jobs/get"] = { log: [] };
  await load(); await settle();
  assert.deepStrictEqual([elements.pairform.hidden, text("pairwhy"), elements.paircode.value, elements.pairdetails.hidden],
                         [false, "Not found", "AB12CD", false]);  // so that it can be tried again

  server.job = job("running", 0, { id: "j-2" }); await load();
  server.job = job("succeeded", 5, { id: "j-2" }); await load();
  assert.deepStrictEqual([text("pairtitle"), elements.pairdone.hidden, elements.pairform.hidden, elements.paircode.value],
                         ["The Detect is paired", false, true, ""]);
  elements.paircode.value = "ZZ";
  location.hash = "/detects"; await settle();
  assert.strictEqual(elements.paircode.value, "");  // not kept once the screen is left
});
""")

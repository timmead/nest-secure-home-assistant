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
    "Locks that disarm the Guard",
    "Unlocking with a code disarms the Guard.",
    "Unlocking from inside, with a key or from Home Assistant does not.",
    "Keypad unlocks from this type of lock aren't supported yet",
    "Not found in Home Assistant",
    "Listening for unlocks",
    "Anyone with a working lock code can disarm the alarm.",
    "form[hidden], .panel[hidden] { display: none; }",  # their own display would show them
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
                          checked: false, disabled: false, hidden: false });
  }
  replaceChildren(...c) { this.children = c; }
  append(...c) { this.children.push(...c); }
  addEventListener(name, f) { this.listeners[name] = f; }
  querySelector() { return this.button ||= new El(); }
  set innerHTML(x) { throw new Error("innerHTML"); }
}
const elements = {};
const document = { activeElement: null, createElement: () => new El(),
                   getElementById: (id) => elements[id] ||= new El() };
const window = {};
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
  ({ device_id, name, area: null, supported: true, linked: false, found: true, ...more });
const server = {
  settings: null, settingsDown: false, settingsCalls: [],
  state: "ENROLLED", route: 200, get: null, post: null, hold: null, posts: [], gets: 0,
  locks: {
    listening: true, reason: null, phone: null, phones: ["mobile_app_tims_i_phone"], job: null,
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
  if (url === "controller/v1/state") {
    return reply(200, { state: server.state, problems: [], version: "1" });
  }
  if (url.startsWith("controller/v1/settings")) {
    server.settingsCalls.push(url.slice(22));
    if (server.settingsDown) throw new Error("down");
    return server.settings ? reply(200, server.settings) : reply(404, { error: "Not found" });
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
const box = (i) => rows()[i].children[0].children[0];
const label = (i) => rows()[i].children[0].children[1].textContent;
const note = (i) => rows()[i].children.at(-1).textContent;
const text = (id) => elements[id].textContent;
const select = () => elements.locknotify;
const change = (element) => element.listeners.change();
const poll = async () => { await pollLocks(); await flush(); };
const settle = async () => { await flush(); await flush(); };
const LISTENING = "Listening for unlocks";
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
  assert.deepStrictEqual(rows().map((_, i) => label(i).trim()),
    ["<b>Front</b>, Entry Hall", "Matter", "Attic", "Early", "Virtual"]);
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
  assert.strictEqual(text("lockstatus"), "Listening for unlocks");
  assert.strictEqual(text("lockjob"), "");
  assert.match(text("locklast"), /^Last: \d{1,2}.\d\d.*Front, code slot 0: disarmed in 1\.4 s$/);
  assert(!text("locklast").includes(new Date().toLocaleDateString([], { month: "short" })));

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
  server.locks.last = { lock_name: "Front", slot: null, at: 0, outcome: "expired", elapsed_s: 900 };
  await poll();
  assert.strictEqual(box(0), focused);
  assert.strictEqual(box(0).checked, true);  // a checkbox has no half-finished edit
  assert.strictEqual(box(2).checked, false);
  assert.strictEqual(text("lockstatus"), "Not listening: Lost the connection to Home Assistant");
  assert.match(text("lockjob"), /Front was unlocked.*not disarmed yet/);
  assert(!text("lockjob").includes("slot"));
  assert(text("locklast").includes(new Date(0).toLocaleDateString([], { month: "short", day: "numeric" })));
  assert(!text("locklast").includes("slot"));
  assert.match(text("locklast"), /could not be disarmed/);
  for (const [outcome, sentence] of [["armed_again", /left armed.*armed again/],
                                     ["order_unknown", /left armed.*may have been armed/]]) {
    server.locks.last.outcome = outcome;
    await poll();
    assert.match(text("locklast"), sentence);
  }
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
  assert.strictEqual(text("locklast"), "");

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


def test_page_shows_guard_address_with_both_sources():
    page = page_text()
    assert 'id="guardip"' in page
    assert "learned from the Guard's connection" in page
    assert "entered at Enrol" in page


def test_page_no_longer_asks_to_reserve_addresses():
    assert "reserve it" not in page_text()


def test_page_copy_matches_the_spec():
    page = page_text()
    assert ("The Guard must be on your Wi-Fi (set up over Bluetooth). Its address is in your "
            "router's device list. The app keeps track of it after enrolment.") in page
    assert ("The Guard will be told to connect to ${s.advertise_host} (${src}). The Guard is given "
            "this address once. If this host's address ever changes, the Guard must be enrolled again.") in page


def test_the_settings_panel(tmp_path):
    in_stub_browser(tmp_path, """
const lines = (id) => elements[id].children.map((li) => li.textContent);
const group = (name, state, reason = null, detail = "") => ({ name, state, reason, detail });
run(async () => {
  server.settings = { state: "inactive", groups: [], users: [], pins: null };
  await delivery("", "GET");
  assert.strictEqual(elements.delivery.hidden, true);
  server.settings = { state: "pending", pins: {},
    users: [{ id: "1", name: "<b>Ann</b>", state: "active" }, { id: "2", name: "Bob", state: "removing" }],
    groups: [group("passcodes", "delivered"), group("motion", "pending", "armed"), group("chimes", "sending"),
             group("location", "refused", null, "Guard answered x"), group("detects", "pending"),
             group("new_one", "pending", "retrying", "No answer")] };
  await delivery("", "GET");
  assert.strictEqual(elements.delivery.hidden, false);
  assert.deepStrictEqual(lines("deliveryusers"),
    ["<b>Ann</b>: PIN works", "Bob: removed, but the PIN may still work"]);
  assert.deepStrictEqual(lines("deliverygroups"), ["PINs and keys: on the Guard",
    "Guard motion sensing: waiting until the alarm is off", "Chimes: sending",
    "Rooms and names: the Guard refused it (Guard answered x)", "List of Detects: about to be sent",
    "new_one: will try again (No answer)"]);
  server.settingsCalls.length = 0;
  elements.deliveryretry.listeners.click(); await settle();
  elements.deliveryresend.listeners.click(); await settle();
  assert.deepStrictEqual(server.settingsCalls, ["/retry", "/resend"]);
  assert.strictEqual(text("deliveryerror"), "");
  server.settingsDown = true;
  elements.deliveryretry.listeners.click(); await settle();
  assert.strictEqual(text("deliveryerror"), "Could not reach the app. Try again.");
});
""")

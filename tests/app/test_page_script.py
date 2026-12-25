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
    "#locks[hidden] { display: none; }",  # .panel's own display would show it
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
const setTimeout = () => 1;
const reply = (status, body) =>
  ({ ok: status < 300, status, json: async () => structuredClone(body) });
const lock = (device_id, name, more = {}) =>
  ({ device_id, name, area: null, supported: true, linked: false, found: true, ...more });
const server = {
  state: "ENROLLED", route: 200, post: null, hold: null, posts: [],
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
  if (url !== "controller/v1/lock-links") return reply(404, { error: "Not found" });
  if (options.method === "POST") {
    server.posts.push(JSON.parse(options.body));
    return server.post();
  }
  const answer = reply(server.route, server.locks);
  const body = structuredClone(server.locks);
  answer.json = async () => body;
  if (server.hold) await server.hold;
  return answer;
};
"""

SCENARIO = r"""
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

(async () => {
  await flush(); await flush();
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
  assert.strictEqual(box(0).checked, false);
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
  assert.strictEqual(box(0).checked, true);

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
})().catch((err) => { console.error(err); process.exit(1); });
"""


def test_the_lock_panel_in_a_stub_browser(tmp_path):
    node_runs(tmp_path, STUB + page_script() + SCENARIO)

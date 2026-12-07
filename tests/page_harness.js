// Runs the page's own <script> under Node with a small stand-in for the browser, then plays a
// scenario against it and prints what happened as JSON. Used by tests/test_page.py.
//
//   node tests/page_harness.js <file with the page script> <file with scenario steps as JSON>
//
// Steps: ["type", id, text] ["click", id] ["change", id, value] ["key", id, key] ["tick", id, true or false]
//        ["submit", mode] ["reply", status, body] ["storage", "throws"] ["reload"]
//        ["reply", "network"] the request fails; ["reply", "hang"] it never comes back
//        ["start", mode] submit without waiting for it; ["advance", ms] let that much time pass
//        ["topics", list] what GET /topics answers from then on (a ["reload"] fetches it again)
//
// Time is a stand-in too: setTimeout only fires when a scenario advances the clock.
const fs = require("fs");
const vm = require("vm");

const script = fs.readFileSync(process.argv[2], "utf8");
const steps = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));

function makeStorage(log, name) {
  const data = new Map();
  let broken = false;
  const guard = () => { if (broken) throw new Error("storage is disabled"); };
  return {
    getItem(k) { guard(); return data.has(k) ? data.get(k) : null; },
    setItem(k, v) { guard(); log.push([name, "set", k]); data.set(k, String(v)); },
    removeItem(k) { guard(); data.delete(k); },
    dump() { return Object.fromEntries(data); },
    breakIt() { broken = true; },
    get length() { return data.size; },
  };
}

const storageWrites = [];
const sessionStorage = makeStorage(storageWrites, "session");
const localStorage = makeStorage(storageWrites, "local");
const requests = [];
const snapshots = [];
let nextReply = { status: 200, body: { answer: "", papers: [], cited: [] } };
let topicsReply = [];
let elements;
let now = 0;
let timers = [];
let pending = [];
const fakeSetTimeout = (fn, ms = 0) => { const timer = { fn, at: now + ms }; timers.push(timer); return timer; };
const fakeClearTimeout = timer => { timers = timers.filter(t => t !== timer); };
async function advance(ms) {
  now += ms;
  const due = timers.filter(t => t.at <= now).sort((a, b) => a.at - b.at);
  timers = timers.filter(t => t.at > now);
  for (const timer of due) timer.fn();
  for (let i = 0; i < 10; i++) await Promise.resolve();  // let what the timers started settle
}

function makeElement(id) {
  const classes = new Set(id === "keyDrawer" || id === "filterDrawer" ? ["hidden"] : []);  // both drawers start closed, as in the page
  const handlers = {};
  const attributes = {};
  return {
    id, value: "", textContent: "", innerHTML: "", hidden: id === "forgetKey", disabled: false, checked: false,
    tagName: "DIV", dataset: {}, style: {}, handlers, attributes,
    setAttribute(name, value) { attributes[name] = String(value); },
    getAttribute(name) { return name in attributes ? attributes[name] : null; },
    classList: {
      add: c => classes.add(c), remove: c => classes.delete(c), contains: c => classes.has(c),
      toggle(c, force) {
        const on = force === undefined ? !classes.has(c) : Boolean(force);
        on ? classes.add(c) : classes.delete(c);
        return on;
      },
    },
    addEventListener(type, fn) { (handlers[type] ||= []).push(fn); },
    fire(type, event = {}) {
      const full = { preventDefault() {}, target: this, ...event };
      return Promise.all((handlers[type] || []).map(fn => fn(full)));
    },
    querySelectorAll: () => [], querySelector: () => null, closest: () => null,
    focus() {}, requestSubmit() {},
  };
}

function load() {
  elements = {};
  const document = {
    getElementById(id) { return (elements[id] ||= makeElement(id)); },
    addEventListener() {}, querySelectorAll: () => [], activeElement: { tagName: "BODY" },
  };
  // The select starts on its first option, as in the page's HTML
  document.getElementById("provider").value = "anthropic";
  const fetch = async (url, options = {}) => {
    requests.push({ url: String(url), method: options.method || "GET", headers: options.headers || {}, body: options.body ?? null, credentials: options.credentials ?? null });
    if (String(url).startsWith("/topics")) return { ok: true, status: 200, json: async () => ({ topics: topicsReply }) };
    const reply = nextReply;
    if (reply.status === "network") throw new TypeError("Failed to fetch");
    if (reply.status === "hang") {
      return new Promise((_, reject) => options.signal.addEventListener("abort", () => reject(Object.assign(new Error("The operation was aborted."), { name: "AbortError" }))));
    }
    return { ok: reply.status >= 200 && reply.status < 300, status: reply.status, json: async () => { if (reply.body === "not json") throw new Error("bad json"); return reply.body; } };
  };
  const context = { document, sessionStorage, localStorage, fetch, URLSearchParams, navigator: { clipboard: { writeText() {} } }, setTimeout: fakeSetTimeout, clearTimeout: fakeClearTimeout, AbortController, TypeError, console };
  context.window = context;
  vm.runInNewContext(script, context);
}

(async () => {
  load();
  for (const [action, a, b] of steps) {
    const el = a !== undefined && typeof a === "string" ? elements[a] || (elements[a] = makeElement(a)) : null;
    if (action === "type") el.value = b;
    else if (action === "click") await el.fire("click");
    else if (action === "change") { el.value = b; await el.fire("change"); }
    else if (action === "tick") { el.checked = Boolean(b); await el.fire("change"); }
    else if (action === "key") await el.fire("keydown", { key: b });
    else if (action === "reply") nextReply = { status: a, body: b };
    else if (action === "submit") await elements.form.fire("submit", { submitter: { dataset: { mode: a } } });
    else if (action === "start") pending.push(elements.form.fire("submit", { submitter: { dataset: { mode: a } } }));
    else if (action === "advance") await advance(a);
    else if (action === "snapshot") snapshots.push({ status: elements.status.innerHTML, results: elements.results.innerHTML });
    else if (action === "storage") { sessionStorage.breakIt(); localStorage.breakIt(); }
    else if (action === "topics") topicsReply = a;
    else if (action === "reload") { load(); await advance(0); }
    else throw new Error("unknown step " + action);
  }
  const timersLeft = timers.length;
  if (pending.length) await advance(1e9);  // a request left hanging is given up on, so the scenario can end
  await Promise.all(pending);
  const shown = Object.fromEntries(Object.entries(elements).map(([id, el]) => [id, {
    value: el.value, text: el.textContent, html: el.innerHTML, hidden: el.hidden, disabled: el.disabled, checked: el.checked, attributes: el.attributes, drawerClosed: el.classList.contains("hidden"),
  }]));
  let session = {};
  try { session = sessionStorage.dump(); } catch (_) {}
  console.log(JSON.stringify({ requests, snapshots, timersLeft, session, local: localStorage.dump(), storageWrites, shown }));
})().catch(error => { console.error(error); process.exit(1); });

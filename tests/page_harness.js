// Runs the page's own <script> under Node with a small stand-in for the browser, then plays a
// scenario against it and prints what happened as JSON. Used by tests/test_page.py.
//
//   node tests/page_harness.js <file with the page script> <file with scenario steps as JSON>
//
// Steps: ["type", id, text] ["click", id] ["change", id, value] ["key", id, key]
//        ["submit", mode] ["reply", status, body] ["storage", "throws"] ["reload"]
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
let nextReply = { status: 200, body: { answer: "", papers: [], cited: [] } };
let elements;

function makeElement(id) {
  const classes = new Set(id === "keyDrawer" ? ["hidden"] : []);
  const handlers = {};
  return {
    id, value: "", textContent: "", innerHTML: "", hidden: id === "forgetKey", disabled: false,
    tagName: "DIV", dataset: {}, style: {}, handlers,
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
    if (String(url).startsWith("/topics")) return { ok: true, status: 200, json: async () => ({ topics: [] }) };
    const reply = nextReply;
    return { ok: reply.status >= 200 && reply.status < 300, status: reply.status, json: async () => { if (reply.body === "not json") throw new Error("bad json"); return reply.body; } };
  };
  const context = { document, sessionStorage, localStorage, fetch, URLSearchParams, navigator: { clipboard: { writeText() {} } }, setTimeout, console };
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
    else if (action === "key") await el.fire("keydown", { key: b });
    else if (action === "reply") nextReply = { status: a, body: b };
    else if (action === "submit") await elements.form.fire("submit", { submitter: { dataset: { mode: a } } });
    else if (action === "storage") { sessionStorage.breakIt(); localStorage.breakIt(); }
    else if (action === "reload") load();
    else throw new Error("unknown step " + action);
  }
  const shown = Object.fromEntries(Object.entries(elements).map(([id, el]) => [id, {
    value: el.value, text: el.textContent, html: el.innerHTML, hidden: el.hidden, drawerClosed: el.classList.contains("hidden"),
  }]));
  let session = {};
  try { session = sessionStorage.dump(); } catch (_) {}
  console.log(JSON.stringify({ requests, session, local: localStorage.dump(), storageWrites, shown }));
})().catch(error => { console.error(error); process.exit(1); });

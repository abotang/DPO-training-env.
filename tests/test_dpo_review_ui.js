const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const review = require("../dpo_workbench/web/review.js");

const local = review.loopbackUrl("http://127.0.0.1:8082/2D?scene=demo&dpoPreviewToken=old#map");
assert.equal(local.href, "http://127.0.0.1:8082/2D?scene=demo");
assert.equal(review.loopbackUrl("https://localhost:8082/").origin, "https://localhost:8082");
for (const forbidden of [
  "https://127.0.0.1.evil.example/", "http://localhost.evil.example/",
  "http://[::1]:8082/", "http://user:pass@localhost:8082/",
  "javascript:alert(1)", "https://example.com/"
]) assert.throws(() => review.loopbackUrl(forbidden));

assert.deepEqual(review.point({ lon: 120.5, lat: 25.2 }), [120.5, 25.2]);
assert.deepEqual(review.point([120.5, 25.2]), [120.5, 25.2]);
assert.equal(review.point({ lon: "120.5", lat: 25.2 }), null);
assert.equal(review.normalizeId(" {ABC-123} "), "abc-123");

const payload = { shapes: [{ id: "core_airspace" }], markers: [], assignments: [] };
const message = review.previewMessage("a".repeat(48), payload, "candidate-1");
assert.equal(message.type, "dpo-preview");
assert.equal(message.version, 1);
assert.equal(message.payload.candidate_id, "candidate-1");
assert.equal(payload.candidate_id, undefined, "the source preview is not mutated");

const win = {};
const link = { win, origin: "http://127.0.0.1:8082", token: "a".repeat(48) };
const event = { source: win, origin: link.origin, data: { type: "dpo-preview-ready", version: 1, token: link.token } };
assert.equal(review.validMoziReply(event, link), true);
assert.equal(review.validMoziReply({ ...event, source: {} }, link), false);
assert.equal(review.validMoziReply({ ...event, origin: "http://example.com" }, link), false);
assert.equal(review.validMoziReply({ ...event, data: { ...event.data, token: "wrong" } }, link), false);

const html = fs.readFileSync(path.join(__dirname, "..", "dpo_workbench", "web", "index.html"), "utf8");
assert.ok(html.indexOf('src="/review.js"') < html.indexOf('src="/app.js"'), "review module loads before app.js");
assert.ok(html.includes("蓝方可见态势 JSON：蓝方单元 + 蓝方已探测红方目标"));
assert.ok(html.includes('id="import-demo-trace"'));
const app = fs.readFileSync(path.join(__dirname, "..", "dpo_workbench", "web", "app.js"), "utf8");
assert.ok(app.includes('api("/api/import/demo-trace", { method: "POST", body: {} })'));
assert.ok(app.includes("DPOReview.mountPanel(card"));
assert.ok(html.includes('id="create-demo-joint"'));
assert.ok(html.includes("创建通用文字输入样本"));
assert.equal((app.match(/\/demo-joint-case/g) || []).length, 2, "both saved-snapshot and one-click paths use the joint protocol");
const bodySource = app.match(/function demoJointCaseBody\(form\) \{[\s\S]*?\n\}/)?.[0];
assert.ok(bodySource);
const demoJointCaseBody = new Function("$", `${bodySource}; return demoJointCaseBody;`)(() => ({ value: "template-1" }));
assert.deepEqual(demoJointCaseBody({ elements: {
  instruction: { value: "  生成任务 JSON  " }, title: { value: "  初始态势 " },
  tags: { value: "第一批，海空" }, system_prompt: { value: "不应覆盖真实 joint system" }
} }), { template_id: "template-1", instruction: "生成任务 JSON", title: "初始态势", tags: ["第一批", "海空"] });

class FakeElement {
  constructor(tag) {
    this.tagName = tag;
    this.childNodes = [];
    this.listeners = {};
    this.dataset = {};
    this.attributes = {};
    this.className = "";
    this.isConnected = true;
    this.classList = { add: value => { this.className += ` ${value}`; } };
    this._text = "";
  }
  set textContent(value) { this._text = String(value); this.childNodes = []; }
  get textContent() { return this._text + this.childNodes.map(child => child.textContent || "").join(""); }
  get lastChild() { return this.childNodes.at(-1); }
  append(...children) { this.childNodes.push(...children); }
  prepend(...children) { this.childNodes.unshift(...children); }
  replaceChildren(...children) { this.childNodes = children; this._text = ""; }
  setAttribute(key, value) { this.attributes[key] = String(value); }
  addEventListener(name, callback) { this.listeners[name] = callback; }
}

function descendants(root, predicate) {
  const output = [];
  function visit(node) {
    if (predicate(node)) output.push(node);
    node.childNodes.forEach(visit);
  }
  visit(root);
  return output;
}

(async () => {
  const messages = {};
  let openedUrl = "";
  const moziWindow = { closed: false, sent: [], focus() {}, postMessage(message, origin) { this.sent.push({ message, origin }); } };
  global.document = {
    createElement: tag => new FakeElement(tag),
    createElementNS: (_ns, tag) => new FakeElement(tag),
    querySelectorAll: () => []
  };
  global.localStorage = { getItem: () => null, setItem() {} };
  global.window = {
    addEventListener(name, callback) { messages[name] = callback; },
    crypto: { getRandomValues(bytes) { bytes.fill(0xab); } },
    open(url) { openedUrl = url; return moziWindow; },
    setTimeout() { return 1; },
    clearTimeout() {}
  };
  delete require.cache[require.resolve("../dpo_workbench/web/review.js")];
  require("../dpo_workbench/web/review.js");
  const card = new FakeElement("article");
  const candidate = { id: "candidate-1" };
  const preview = {
    valid_json: true, decision: { summary: "侦察任务" }, warnings: [],
    markers: [{ id: "unit-1", name: "飞机一", lon: 120, lat: 25, side: "friendly", selected: true }],
    shapes: [{ id: "core_airspace", name: "核心空域", kind: "circle", center: { lon: 120.5, lat: 25.5 }, radius_km: 50 }],
    assignments: [{ mission_name: "巡逻任务", area_summary: "核心空域", unit_guids: ["unit-1"], units: [{ name: "飞机一", found: true }] }]
  };
  let requested = "";
  const panel = window.DPOReview.mountPanel(card, {
    caseId: "case-1", candidate,
    fetchPreview: async url => { requested = url; return preview; }
  });
  assert.equal(requested, "", "preview is lazy loaded");
  panel.open = true;
  await panel.listeners.toggle();
  assert.equal(requested, "/api/cases/case-1/preview/candidate-1");
  assert.equal(descendants(panel, node => node.tagName === "svg" && node.className.includes("review-map-svg")).length, 1);
  const button = descendants(panel, node => node.className.includes("review-open-mozi"))[0];
  assert.ok(button && !button.disabled);
  button.listeners.click();
  const handshakeToken = new URL(openedUrl).searchParams.get("dpoPreviewToken");
  assert.equal(handshakeToken, "ab".repeat(24));
  messages.message({ source: moziWindow, origin: "http://example.com", data: { type: "dpo-preview-ready", version: 1, token: handshakeToken } });
  assert.equal(moziWindow.sent.length, 0, "foreign Mozi origin is ignored");
  messages.message({ source: moziWindow, origin: "http://127.0.0.1:8082", data: { type: "dpo-preview-ready", version: 1, token: handshakeToken } });
  assert.equal(moziWindow.sent.length, 1);
  assert.equal(moziWindow.sent[0].message.payload.candidate_id, "candidate-1");
  assert.equal(moziWindow.sent[0].origin, "http://127.0.0.1:8082");
  const clear = descendants(panel, node => node.className.includes("review-clear-mozi"))[0];
  clear.listeners.click();
  assert.equal(moziWindow.sent.length, 2);
  assert.equal(moziWindow.sent[1].message.payload, null);
  messages.message({ source: moziWindow, origin: "http://127.0.0.1:8082", data: { type: "dpo-preview-applied", version: 1, token: handshakeToken, candidate_id: undefined } });
  assert.ok(descendants(panel, node => node.className.includes("review-mozi-status"))[0].textContent.includes("已清除"));
  delete global.document;
  delete global.window;
  delete global.localStorage;
  console.log("DPO candidate review UI tests passed");
})().catch(error => { console.error(error); process.exitCode = 1; });

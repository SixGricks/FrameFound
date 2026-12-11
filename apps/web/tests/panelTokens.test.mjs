// Run with `npm test` (Node's own test runner; nothing to install).
//
// What a new panel token may do, on the Security page's token form. A token
// can now be allowed to start scans (the `scan` scope): Claude asks the
// scanner to look at a library or one folder now, where footage copied into
// To Sort used to wait for someone to press Scan now. It sets the server to
// work, so it is never ticked for anyone by default.
//
// The form is a component (JSX), which Node cannot load, so its part is
// checked in its source.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";

import { defaultScopes, scopeList } from "../src/lib/panelTokens.ts";

const SRC = join(import.meta.dirname, "..", "src");
const form = readFileSync(join(SRC, "components", "PanelTokensCard.tsx"), "utf8");

// The clients the form offers, read from the form so a new one is covered.
const HOSTS = [...form.matchAll(/\{ value: "([a-z]+)", label: "/g)].map((found) => found[1]);

test("the form offers the clients these tests go through", () => {
  assert.deepEqual(HOSTS, ["premiere", "lightroom", "mcp", "other"]);
});

test("starting scans is off for every client, Claude included", () => {
  for (const host of [...HOSTS, "a client not written yet", ""]) {
    assert.equal(defaultScopes(host).scan, false, host);
  }
});

test("the other two boxes start as they did: a panel exports, Claude tags", () => {
  // Moving the defaults into a helper must not have changed them.
  assert.deepEqual(defaultScopes("premiere"), { export: true, tag: false, scan: false });
  assert.deepEqual(defaultScopes("lightroom"), { export: true, tag: false, scan: false });
  assert.deepEqual(defaultScopes("other"), { export: true, tag: false, scan: false });
  assert.deepEqual(defaultScopes("mcp"), { export: false, tag: true, scan: false });
});

test("a token asks for read and for each ticked box, and for nothing it was not given", () => {
  assert.deepEqual(scopeList({ export: false, tag: false, scan: false }), ["read"]);
  assert.deepEqual(scopeList({ export: true, tag: false, scan: false }), ["read", "export"]);
  assert.deepEqual(scopeList({ export: false, tag: true, scan: true }), ["read", "tag", "scan"]);
  assert.deepEqual(scopeList({ export: true, tag: true, scan: true }), ["read", "export", "tag", "scan"]);
});

test("a client's defaults never ask for scan", () => {
  for (const host of HOSTS) {
    assert.ok(!scopeList(defaultScopes(host)).includes("scan"), host);
  }
});

test("the form has a box for starting scans that says what it lets Claude do", () => {
  const text = form.replace(/\s+/g, " ");
  assert.ok(text.includes("checked={canScan}"));
  assert.ok(text.includes("onChange={(e) => setCanScan(e.target.checked)}"));
  assert.ok(text.includes('Allow starting scans{" "}'));
  assert.ok(text.includes("Claude may ask the scanner to look at a library, or one folder of it, now"));
  assert.ok(text.includes("Files are read and catalogued, never changed."));
});

test("the box starts unticked, follows the client chosen, and is unticked again after each token", () => {
  // Left ticked after making Claude's token, the next token (the edit bay's
  // panel) would be given scan without anyone having asked for it.
  assert.ok(form.includes("const [canScan, setCanScan] = useState(false);"));
  assert.ok(form.includes("setCanScan(defaults.scan);"));
  const create = form.slice(form.indexOf("async function create()"));
  const asked = create.indexOf("scopeList({ export: canExport, tag: canTag, scan: canScan })");
  const cleared = create.indexOf("setCanScan(false);");
  assert.ok(asked > 0 && cleared > asked);
});

test("the three boxes sit beside their words, as the app's other tick boxes do", () => {
  // Each box stood centred on a line of its own above its sentence: the
  // old markup asked a grid for a row the way one asks a flexbox.
  assert.equal(form.match(/<label className="field" data-layout="row">/g)?.length, 3);
  assert.ok(!form.includes('flexDirection: "row"'));
});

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

// The form's words as they are read: one space between them, and the
// apostrophes JSX has to spell out.
const WORDS = form.replace(/&apos;/g, "'").replace(/\s+/g, " ");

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

test("the scan box says it works only for an admin's token", () => {
  // The server refuses a scan from a token whose account is not an admin
  // (`can_scan` in the server's mcp/auth.py); a ticked box that then did
  // nothing would have had no explanation.
  const text = WORDS;
  assert.ok(
    text.includes(
      "It works only for an admin's token: the server refuses a scan asked for with anyone else's.",
    ),
  );
  const auth = readFileSync(join(SRC, "..", "..", "server", "framefound", "mcp", "auth.py"), "utf8");
  assert.ok(auth.includes('return panel_tokens.SCAN in self.scopes and self.role == "admin"'));
});

test("the export box says what it lets Claude write, and where a timeline goes without it", () => {
  // A token with Export, and no other, has the server write a timeline
  // Claude builds into a library (`can_export` in mcp/auth.py). The box
  // said only what a panel does with it.
  const text = WORDS;
  assert.ok(text.includes('Allow export{" "}'));
  assert.ok(
    text.includes(
      "Timelines Claude builds are written as new files into the library's output folder, or a " +
        "folder Claude names inside the library.",
    ),
  );
  assert.ok(text.includes("Nothing is overwritten and no original is touched."));
  assert.ok(
    text.includes(
      "Without it a timeline is kept in FrameFound's own data folder on the server, never in a library.",
    ),
  );
  // What it already allowed is still said.
  assert.ok(text.includes("writing an FCP7 bin from Premiere"));
  const auth = readFileSync(join(SRC, "..", "..", "server", "framefound", "mcp", "auth.py"), "utf8");
  assert.ok(auth.includes('return panel_tokens.EXPORT in self.scopes and self.role != "readonly"'));
});

test("what the card promises of every token is true of a token with Export", () => {
  // It said a token "can never write to your library", while a token could
  // have a timeline written there.
  const text = WORDS;
  assert.ok(!text.includes("never write to your library"));
  assert.ok(text.includes("No token can change, move, overwrite or delete a file in a library."));
  assert.ok(
    text.includes(
      "The only thing a token can add there is a new timeline file, and only with Export ticked.",
    ),
  );
});

test("the words beside the three boxes have no dash in them", () => {
  for (const label of ["Allow export", "Allow tagging", "Allow starting scans"]) {
    const at = form.indexOf(`${label}{" "}`);
    assert.ok(at > 0, label);
    assert.ok(!form.slice(at, form.indexOf("</label>", at)).includes("—"), label);
  }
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

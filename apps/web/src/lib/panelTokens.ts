// What a new panel token may do (components/PanelTokensCard.tsx): the boxes
// a client starts with, and the scopes the ticked boxes ask the server for.
// Kept apart from the card so it can be tested.
//
// Nothing is imported, so `node --test` can load this file as it is
// (tests/panelTokens.test.mjs).

/** The boxes on the form. Every token can read; that has no box. */
export interface ScopeChoice {
  /** Write an FCP7 bin, grab full-size frames; and have a timeline Claude
   *  builds written as a new file into a library. */
  export: boolean;
  /** Queue tag suggestions and record a yes or no given in chat. */
  tag: boolean;
  /** Ask the scanner to look at a library or one folder now. The server
   *  honours it only on a token whose account is an admin. */
  scan: boolean;
}

/**
 * The boxes as they stand when a client is chosen.
 *
 * What each client is for: a panel finds and imports footage (export);
 * Claude looks and proposes tags (tag). Starting a scan is off for every
 * client, Claude included: it sets the server to work, so it is ticked by
 * the person who wants it and never arrives by default.
 */
export function defaultScopes(host: string): ScopeChoice {
  return { export: host !== "mcp", tag: host === "mcp", scan: false };
}

/** The scopes to ask for, in the order the form lists them. */
export function scopeList(choice: ScopeChoice): string[] {
  const scopes = ["read"];
  if (choice.export) scopes.push("export");
  if (choice.tag) scopes.push("tag");
  if (choice.scan) scopes.push("scan");
  return scopes;
}

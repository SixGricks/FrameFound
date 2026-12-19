// Words and small decisions for the guided Google Drive setup and the
// folder browser. Kept apart from the components so they can be tested.

export interface Crumb {
  id: string;
  name: string;
}

export interface SetupStep {
  title: string;
  detail: string;
  /** Where in Google Cloud the step is done, if it has one address. */
  href?: string;
  linkText?: string;
}

/** The steps, in the order Google makes you do them. */
export const SETUP_STEPS: SetupStep[] = [
  {
    title: "Create a Google Cloud project",
    detail: "Any name will do. An existing project works too.",
    href: "https://console.cloud.google.com/projectcreate",
    linkText: "Create a project",
  },
  {
    title: "Turn on the Google Drive API",
    detail: "Choose that project at the top of the page, then press Enable. Without this every call fails.",
    href: "https://console.cloud.google.com/apis/library/drive.googleapis.com",
    linkText: "Open the Drive API page",
  },
  {
    title: "Create a service account",
    detail:
      "This is a robot Google account with its own email address. It needs no roles: skip the optional steps.",
    href: "https://console.cloud.google.com/iam-admin/serviceaccounts/create",
    linkText: "Create a service account",
  },
  {
    title: "Create a key for it and choose the file here",
    detail:
      "Open the account, then Keys, Add key, Create new key, JSON. A file downloads. Choose it below, then delete it from Downloads.",
    href: "https://console.cloud.google.com/iam-admin/serviceaccounts",
    linkText: "Open service accounts",
  },
  {
    title: "Invite the account once",
    detail:
      "In Google Drive, open the shared drive, Manage members, and add the address shown below. Content manager lets FrameFound rename and keep its undo record; Viewer is enough for training pairs. Every folder in that drive is then visible, now and later.",
  },
  {
    title: "Test the connection",
    detail: "The button below says what the account can see, or what is still missing.",
  },
];

/** Google refuses to create a key in newer organizations until a policy is
 *  lifted. Shown under step 4, where it bites. */
export const KEY_BLOCKED_NOTE =
  'If Google says key creation is disabled: organizations made since May 2024 block it. An organization policy administrator has to turn off "Disable service account key creation" for this project first.';

/** Which step a test result points back to (1-based), or null when fine. */
export function stepToFix(state: string): number | null {
  if (state === "no_key" || state === "key_rejected") return 4;
  if (state === "api_off") return 2;
  if (state === "nothing_shared") return 5;
  return null;
}

/** "Intel Auctions, Loose shoot and 3 more". */
export function namesLine(names: string[], total: number): string {
  const shown = names.filter(Boolean);
  if (!shown.length) return "";
  const more = Math.max(0, total - shown.length);
  return more ? `${shown.join(", ")} and ${more} more` : shown.join(", ");
}

/** A key file is JSON with these two fields. Says what is wrong, or null. */
export function keyFileProblem(text: string): string | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return "That file is not JSON. Choose the key file Google downloaded.";
  }
  if (!parsed || typeof parsed !== "object") {
    return "That file is not a service account key.";
  }
  const info = parsed as Record<string, unknown>;
  if (typeof info.client_email !== "string" || typeof info.private_key !== "string") {
    return info.type === "authorized_user" || "installed" in info || "web" in info
      ? "That is a sign-in client file, not a service account key. Create the key from the service account's Keys tab."
      : "That file is not a service account key: it has no client_email and private_key.";
  }
  return null;
}

/** Where the browser is: "Shared with FrameFound / Intel Auctions / 2026". */
export function crumbTrail(crumbs: Crumb[]): Crumb[] {
  return [{ id: "", name: "Shared with FrameFound" }, ...crumbs];
}

/** Step back to a crumb: everything after it is dropped. "" is the top. */
export function backTo(crumbs: Crumb[], id: string): Crumb[] {
  if (!id) return [];
  const at = crumbs.findIndex((crumb) => crumb.id === id);
  return at < 0 ? crumbs : crumbs.slice(0, at + 1);
}

/** The link Drive itself uses for a folder, so a chosen folder reads the
 *  same as a pasted one. */
export function folderLink(id: string): string {
  return `https://drive.google.com/drive/folders/${id}`;
}

/** Add a chosen folder to the training list, once. */
export function addFolderLine(lines: string, id: string): string {
  const now = lines
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
  if (now.some((line) => line === id || line.includes(`/folders/${id}`))) return now.join("\n");
  return [...now, id].join("\n");
}

/** What an empty level says. */
export function emptyLine(atTop: boolean): string {
  return atTop
    ? "Nothing is shared with the account yet. Add it as a member of the shared drive, then press Refresh."
    : "No folders inside this one.";
}

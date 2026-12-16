# Google Drive connection: review and options

Written 2026-12-16. Research and a recommendation only; nothing here is
built. The roadmap entry of the same date carries the plan.

Asked by the operator: "review how Google Drive is connected and see if
there is a more user friendly option."

## The short answer

Keep the service account as the way FrameFound talks to Drive, and make
it easy to use: a guided setup with a test button, one invitation to the
shared drive instead of sharing folder by folder, and a folder browser
instead of pasted links. That removes most of the friction for one small
pull request and changes nothing about what FrameFound may see.

"Sign in with Google" is the familiar alternative and is worth adding
second, as a choice beside the service account. It is not a free win: on a
self-hosted install it still needs a Google Cloud project, and it lets
FrameFound see the whole Drive of whoever signs in.

## How it is connected today

Read from the code on 2026-12-16 (`integrations/gdrive.py`,
`api/v1/gdrive.py`, `GdriveCard.tsx`, `app/drive/page.tsx`). Not tried
against Google from here.

- **Who FrameFound is to Google:** a service account, which is a robot
  Google account with its own email address. There is no sign-in. The
  token request is signed by hand (one RS256 signature) so the image does
  not carry Google's client library.
- **What the operator does once:** create a Google Cloud project, turn on
  the Drive API, create a service account, create a JSON key for it,
  download the key, and paste the whole file into Security. The key is
  sealed like every other key and never shown again.
- **What the operator does per folder:** copy the robot's email from
  Security, share the property folder with it in Drive, then paste the
  folder's link into the Drive page (organizer) or into Security (training
  folders).
- **What uses it:** the organizer (classify, rename in place, undo from a
  manifest), the nightly training pairs (read only, downloads finals), and
  the planned listing delivery to Drive.
- **What it may see:** only what was shared with the robot. The scope asked
  for is full Drive, because the narrow scope cannot see shared folders,
  but a service account has no Drive of its own to expose.

### Where it is clumsy

1. **Google Cloud console is the front door.** Five screens in a product
   built for engineers, before FrameFound shows anything. The card on
   Security gives the path in one sentence and does not mention turning on
   the Drive API, without which every call fails.
2. **A key file is pasted by hand.** It is a long-lived secret that sits in
   Downloads until somebody deletes it.
3. **Google now blocks that step for newer organizations.** Organizations
   created on or after 3 May 2024 have "Disable service account key
   creation" enforced from the start, so the operator must first be an
   organization policy administrator and lift it for the project. An older
   organization is not affected. [1]
4. **No way to check it worked.** Saving the key stores it. The first sign
   of a mistake is an error on the Drive page: "Drive says that does not
   exist: is the folder shared with the service account?" The same message
   covers a folder that is not shared, a wrong link, and the fault in item
   6.
5. **Links are pasted, folders are not chosen.** Both the organizer and the
   training folders take a pasted link. FrameFound never shows what the
   robot can already see.
6. **Probable fault with shared drives (to confirm on the mini).** The
   training-pair listing asks Google to include shared drives. The
   organizer's calls do not: reading the folder's name, listing its
   images, renaming, and the manifest's find, upload, read and delete all
   leave out `supportsAllDrives`. Google treats a shared-drive file as not
   found without it. The shoots live in the "Intel Auctions" shared drive,
   so the organizer may be failing there with the message in item 4. The
   2026-08-11 demo may have run on a folder in My Drive.
7. **Sharing folder by folder is not needed.** Adding the robot once as a
   member of the shared drive makes every shoot folder visible, now and
   later. Nothing in the app or the docs says so.

## The options

| | Option | Setup for the operator | What FrameFound can see | Works for | Cost to build |
|---|---|---|---|---|---|
| A | **Service account, guided** (recommended first) | Same Cloud steps, walked through in the app with a test button; one invitation to the shared drive; folders chosen from a list | Only what the robot was invited to | Organizer, training, delivery; any host | Small |
| B | **Sign in with Google**, with the install's own Google app (recommended second) | Cloud project and a consent screen once, then a familiar sign-in; no key file, no sharing | Everything the signed-in person can see | Organizer, training, delivery; needs a browser on the Mac or an https address | Medium |
| C | Sign in with Google, using one Google app that FrameFound publishes for everyone | One click | Everything the signed-in person can see | Everything | Not practical (below) |
| D | Google's file picker with the narrow scope | Sign in, then pick in Google's own window | Only what was picked | Unclear for whole folders | Medium, after a test |
| E | Google Drive for desktop on the Mac, read as an ordinary folder | Install Google's app and sign in; nothing in Google Cloud | Whatever that Google account syncs | Reading on a Mac only | Small, after a test |
| F | rclone as a go-between | rclone's own setup, which is another sign-in | As configured | Reading and writing | Not friendlier |

### A. Keep the service account and make it guided

The connection itself is sound: it is narrow, it never expires, it works
on a server with no screen, and revoking it is removing one member. The
friction is all in the setup and none of it needs a new way to
authenticate.

- A setup panel in place of the one-sentence card: numbered steps with
  direct links into Google Cloud (create project, turn on the Drive API,
  create the account, create the key), a file chooser for the key instead
  of a paste box, and a note for item 3 when key creation is refused.
- **Test connection.** One press that gets a token and lists what the robot
  can see, with a separate plain message for each failure: key rejected,
  Drive API not turned on, nothing shared yet.
- **Invite once.** The panel shows the robot's email with a copy button and
  says: add it as a member of the shared drive (Content manager to
  rename and deliver, Viewer for training only).
- **A folder browser.** The Drive page and the training folders list the
  shared drives and shared folders the robot can see, and the operator
  clicks down to a shoot. Pasting a link stays as a shortcut.
- **The shared-drive fault fixed**, with a test that fails without the
  flag.

One catch to check: a Workspace administrator can forbid sharing outside
the organization, and the robot's address counts as outside. The test
button should say so when an invitation has not arrived.

### B. Sign in with Google, with the install's own Google app

The operator presses "Connect Google Drive", signs in, approves, and
FrameFound keeps a refresh token sealed where the key file is now. No key
file and no sharing step, because FrameFound acts as the person.

What Google's rules make of it, read 2026-12-16:

- **A Cloud project is still needed.** Each install would register its own
  Google app (a client ID and a consent screen). The console work is
  about the same size as today's, with different screens.
- **Full Drive is a "restricted" scope.** [2] An app used only inside one
  Workspace organization ("Internal") needs no review and its sign-in does
  not lapse. [3][4] The operator has a Workspace organization, so this
  path is clean for this install.
- **For a personal Gmail account it is worse.** An app left in "Testing"
  has its sign-in expire seven days after consent. [3] Published without
  review it shows Google's unverified-app warning and is capped at 100
  users, which a single install never reaches.
- **The sign-in must come back to an address Google accepts:** https on a
  real domain name, or localhost. A plain LAN address or bare IP is
  refused. [5] So the first sign-in happens in a browser on the Mac
  itself, or over the install's https address (the Tailscale https name
  should qualify; to be tried).
- **It widens what FrameFound can reach.** Signed in as the operator,
  FrameFound could read the operator's whole Drive, not the folders it
  was invited to. That is a real change to the threat model. A separate
  Google account kept for FrameFound brings it back to "what was shared",
  at which point it is the service account with extra steps.

Worth building as a choice beside A for people who will not go near a key
file. It reuses A's folder browser and test button unchanged.

### C. One Google app published by FrameFound for everyone

This is what a hosted product does and it is the only true one-click
option. It is not practical here. Google would have to verify the app, and
because full Drive is restricted and the token lives on a server, that
means a security assessment by a Google-approved assessor, repeated at
least every 12 months. [4] An open-source project would also have to hand
its client secret to every install.

### D. Google's file picker with the narrow scope

The narrow scope (`drive.file`) is not sensitive, needs no review, and
gives access only to what the person picks in Google's own window. [2] It
is also the only Drive scope Google allows for the code-on-another-device
sign-in that suits a server with no screen. [6] The picker can offer
folders, but Google's pages do not say whether picking a folder grants the
files already inside it, and other projects report having to test it. [7]
If it does, this becomes the best answer for personal accounts. If it does
not, the operator would pick every photo by hand. A half-day test settles
it; nothing should be designed around it before then.

### E. Google Drive for desktop on the Mac

On the Mac mini, Google's own app can show Drive as a folder under
`~/Library/CloudStorage`. [8] FrameFound would read it like any library:
no Cloud project, no key, no sign-in inside FrameFound at all. It is the
least setup of any option, with real limits:

- Mac only, so not an answer for the Docker install.
- Files are streamed, so reading a shoot downloads it into a cache on the
  Mac's own disk.
- FrameFound's background services would need macOS permission to read
  that folder, which has not been tried.
- No Drive file ids, so the organizer's rename and undo would have to work
  by path, and renames would reach Drive whenever the app next syncs.

Worth a half-day test for the training pairs, which only read. Not a
replacement for the connection.

### F. rclone

rclone can mount or copy Drive, but its own setup is a sign-in with the
same Google rules as B, run from a terminal. It moves the friction and
adds a program to manage.

## Recommendation

1. **Build A.** It fixes the fault, removes the per-folder work, and turns
   a silent setup into one that says what is wrong. Nothing about access
   changes, so there is no security decision to take.
2. **Run the two half-day tests** (D: does a picked folder include its
   files; E: can the Mac services read the Drive folder). Each could change
   what comes next.
3. **Then build B** as a second way to connect, unless test D shows the
   picker covers folders, in which case B is built on the narrow scope
   instead and the "sees the whole Drive" cost disappears.
4. **Do not pursue C or F.**

## To confirm with the operator

- Whether the organizer does fail today on folders in the shared drive
  (item 6). One try on the mini answers it.
- Whether acting as the operator's own Google account (B) is acceptable,
  given it can then see the whole Drive.
- Whether personal Gmail users matter yet. If FrameFound stays on
  Workspace accounts for now, B is simple and D can wait.

## Sources

1. Google Cloud, "Manage Google Cloud security baseline constraints":
   https://docs.cloud.google.com/resource-manager/docs/secure-by-default-organizations
2. Google, "Choose Google Drive API scopes":
   https://developers.google.com/workspace/drive/api/guides/api-specific-auth
3. Google Cloud, "Manage App Audience":
   https://support.google.com/cloud/answer/15549945
4. Google, "Restricted scope verification":
   https://developers.google.com/identity/protocols/oauth2/production-readiness/restricted-scope-verification
5. Google Cloud, "Manage OAuth Clients":
   https://support.google.com/cloud/answer/15549257
6. Google, "OAuth 2.0 for TV and Limited-Input Device Applications":
   https://developers.google.com/identity/protocols/oauth2/limited-input-device
7. Google, "Integrate the Google Picker into desktop and mobile apps":
   https://developers.google.com/workspace/drive/picker/guides/overview-desktop
8. Google, "Use Drive for desktop on macOS":
   https://support.google.com/drive/answer/12178485

The shared-drive behaviour in item 6 is from Google's "Implement shared
drive support" guide as remembered; the page could not be fetched on the
day and should be read again when the fix is written.

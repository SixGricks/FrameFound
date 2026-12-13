/** What is sent for a request: a body of text is JSON unless the call says
 *  otherwise. Without the header the browser labels it text/plain and the
 *  server refuses it (422), which "Try it on a sample" once did. */
export function sent(init?: RequestInit): RequestInit {
  const headers = new Headers(init?.headers);
  if (typeof init?.body === "string" && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  return { ...init, headers, credentials: "same-origin" };
}

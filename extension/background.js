/**
 * Background service worker: talks to the local OMEN server.
 *
 * The content script cannot make this call itself. It runs in the page's
 * origin, so the page's Content-Security-Policy applies - and sites like
 * Google's careers portal set a strict `connect-src` that blocks a fetch
 * to 127.0.0.1 before it leaves the browser. The failure is silent from
 * the page's point of view, which is why the first version simply did
 * nothing on those sites.
 *
 * A service worker has its own origin and its own CSP, governed by the
 * extension's host_permissions rather than the page's policy, so the
 * same request goes through.
 */

const OMEN = "http://127.0.0.1:8787";

async function askOmen(fields, url) {
  const response = await fetch(`${OMEN}/api/answer`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ fields, url }),
  });
  if (!response.ok) {
    throw new Error(`OMEN returned HTTP ${response.status}`);
  }
  return response.json();
}

/**
 * Fetch a resume and return it as base64.
 *
 * A page script cannot read a file off disk, but it can build a File
 * from bytes it already holds. The bytes come from the local server;
 * base64 is used because a Blob does not survive extension messaging.
 */
async function fetchResume(jobId) {
  const url = `${OMEN}/api/resume${jobId ? `?job=${encodeURIComponent(jobId)}` : ""}`;
  const response = await fetch(url);
  if (!response.ok) throw new Error(`resume fetch returned HTTP ${response.status}`);

  const name = response.headers.get("X-Omen-Filename") || "resume.pdf";
  const buffer = await response.arrayBuffer();
  const bytes = new Uint8Array(buffer);

  // Chunked so a large file cannot blow the argument limit of apply().
  let binary = "";
  const CHUNK = 8192;
  for (let i = 0; i < bytes.length; i += CHUNK) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + CHUNK));
  }
  return { name, base64: btoa(binary) };
}

async function announce(payload) {
  const response = await fetch(`${OMEN}/api/form-seen`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) throw new Error(`announce returned HTTP ${response.status}`);
  return response.json();
}

async function reportApplied(payload) {
  const response = await fetch(`${OMEN}/api/applied`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) throw new Error(`applied returned HTTP ${response.status}`);
  return response.json();
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message?.action === "omen-applied") {
    reportApplied({
      url: message.url,
      title: message.title,
      evidence: message.evidence,
    })
      .then((r) => sendResponse({ ok: true, ...r }))
      .catch((e) => sendResponse({ ok: false, error: e.message }));
    return true;
  }

  if (message?.action === "omen-form-seen") {
    announce({ url: message.url, title: message.title, fields: message.fields })
      .then((r) => sendResponse({ ok: true, ...r }))
      .catch((e) => sendResponse({ ok: false, error: e.message }));
    return true;
  }

  if (message?.action === "omen-resume") {
    fetchResume(message.jobId)
      .then((file) => sendResponse({ ok: true, file }))
      .catch((error) => sendResponse({ ok: false, error: error.message }));
    return true;
  }

  if (message?.action !== "omen-answer") return false;

  askOmen(message.fields, message.url)
    .then((payload) => sendResponse({ ok: true, payload }))
    .catch((error) =>
      sendResponse({
        ok: false,
        error:
          `Cannot reach OMEN at ${OMEN}. Is 'omen ui' running? ` +
          `(${error.message})`,
      })
    );

  return true; // keeps the channel open for the async reply
});

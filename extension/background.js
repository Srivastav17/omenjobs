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

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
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

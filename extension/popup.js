/**
 * Popup: triggers the fill and reports what happened.
 *
 * The report matters as much as the filling. Every skipped field is
 * listed with its reason, because a field this tool declined to answer
 * is one the user has to answer themselves - and silently leaving it
 * blank is how an application gets submitted incomplete.
 */

const button = document.getElementById("fill");

// Shown on every run. Reloading an unpacked extension is easy to think
// you have done and easy to have not done, and the symptom - old
// behaviour with no error - looks exactly like a bug in the new code.
// A visible version number settles it in one glance.
const VERSION = chrome.runtime.getManifest().version;
const out = document.getElementById("out");

function show(html) {
  out.innerHTML = `<div class="box">${html}</div>`;
}

function escapeHtml(text) {
  return String(text ?? "").replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
  );
}

button.addEventListener("click", async () => {
  button.disabled = true;
  button.textContent = "Filling…";
  show("Scanning the page…");

  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });

    // The content script is not injected into pages that were already
    // open when the extension loaded, so inject on demand rather than
    // failing with an unhelpful "no receiving end" error.
    await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      files: ["content.js"],
    });

    const result = await chrome.tabs.sendMessage(tab.id, { action: "omen-fill" });

    if (!result?.ok) {
      show(`<span class="err">${escapeHtml(result?.message || "Nothing happened.")}</span>`);
      return;
    }

    const skipped = result.skipped || [];
    let html =
      `<span class="ok">Filled ${result.filled} of ${result.total} fields.</span>` +
      `<span style="float:right;color:#6b7280">v${VERSION}</span>`;

    if (skipped.length) {
      html += `<div class="warn" style="margin-top:8px">${skipped.length} left for you:</div><ul>`;
      for (const item of skipped.slice(0, 14)) {
        html += `<li><b>${escapeHtml(item.label)}</b>${
          item.reason ? ` — ${escapeHtml(item.reason)}` : ""
        }</li>`;
      }
      html += "</ul>";
    }
    if (result.filled === 0 && result.seen?.length) {
      html +=
        `<div style="margin-top:8px;color:#6b7280">Fields seen on the page:</div><ul>` +
        result.seen.slice(0, 10).map((s) => `<li>${escapeHtml(s)}</li>`).join("") +
        "</ul>";
    }
    show(html);
  } catch (error) {
    show(
      `<span class="err">${escapeHtml(error.message)}</span>` +
        `<div style="margin-top:6px;color:#6b7280">Reload the page and try again.</div>`
    );
  } finally {
    button.disabled = false;
    button.textContent = "Fill this form";
  }
});

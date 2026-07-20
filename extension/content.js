/**
 * Scans an application form, asks the local OMEN server what each field
 * means, and types the answers in.
 *
 * The judgement lives on the server, which is the same code the CLI uses.
 * This script scans and types; it decides nothing. That keeps one place
 * to fix a mis-mapping, and means the rule "a question with no recorded
 * answer is left blank" cannot drift between the two.
 *
 * It never clicks submit. It runs in a browser the user is already
 * signed into, so it reaches forms the CLI cannot - Workday, iCIMS, a
 * Greenhouse form behind a candidate account - and stops in exactly the
 * same place.
 */

// Controls that perform an action rather than hold a value. A submit
// button is the one element that must never be touched.
const ACTION_TYPES = ["submit", "button", "reset", "image"];

/** Read a field's visible label, trying every place forms hide it. */
function labelFor(el) {
  if (el.id) {
    const forLabel = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
    if (forLabel) return clean(forLabel.innerText);
  }

  // aria-labelledby points at the element holding the question text.
  // Google Forms labels every input this way and uses no <label> at all,
  // so without this an entire Google Form reads as unlabelled fields and
  // nothing gets answered.
  const labelledBy = el.getAttribute("aria-labelledby");
  if (labelledBy) {
    const text = labelledBy
      .split(/\s+/)
      .map((id) => document.getElementById(id))
      .filter(Boolean)
      .map((node) => clean(node.innerText))
      .filter(Boolean)
      .join(" ");
    if (text) return text;
  }
  const wrapping = el.closest("label");
  if (wrapping) return clean(wrapping.innerText);

  const parent = el.parentElement;
  const sibling = parent && parent.querySelector(":scope > label, :scope > legend");
  if (sibling) return clean(sibling.innerText);

  const direct = clean(
    el.getAttribute("aria-label") || el.getAttribute("placeholder") || ""
  );
  if (direct && direct.toLowerCase() !== "select") return direct;

  // Nothing of its own. Some controls are labelled only by the group
  // they sit in: Keka's country-code picker shows "Select" and lives
  // under a "Mobile Phone" label, so on its own it was unidentifiable
  // and stayed empty, which blocked the whole application.
  //
  // Bounded to three ancestors. Walking further reaches the heading of
  // whatever section the field happens to be in, which mislabels
  // unrelated controls - worse than no label, because a label is what
  // the server answers from.
  let node = el.parentElement;
  for (let depth = 0; node && depth < 3; depth++, node = node.parentElement) {
    const heading = node.querySelector(":scope > label, :scope > legend");
    if (heading) {
      const text = clean(heading.innerText);
      if (text) return text;
    }
  }
  return direct;
}

function clean(text) {
  return (text || "").replace(/\s+/g, " ").replace(/\*\s*$/, "").trim();
}

/** Whether an element is actually on screen and fillable. */
function isVisible(el) {
  if (el.type === "file") return true;
  const rect = el.getBoundingClientRect();
  return rect.width > 0 && rect.height > 0;
}

/** Options offered by a select, or by a react-select style combobox. */
function optionsFor(el) {
  if (el.tagName.toLowerCase() === "select") {
    return [...el.options].map((o) => o.text.trim()).filter(Boolean);
  }
  const listboxId = el.getAttribute("aria-controls");
  if (listboxId) {
    const listbox = document.getElementById(listboxId);
    if (listbox) {
      return [...listbox.querySelectorAll("[role=option]")].map((o) =>
        o.innerText.trim()
      );
    }
  }

  // A div dropdown often holds its options inside itself, hidden until
  // opened. Reading them without opening lets the server pick the right
  // one before anything is clicked.
  const own = [...el.querySelectorAll("[role=option]")]
    .map((o) => o.innerText.trim())
    .filter(Boolean);
  if (own.length) return own;

  return [];
}

/**
 * The question a radio button answers.
 *
 * A radio's own label is its option text - "Yes", "No" - which answers
 * nothing on its own. The question lives on the enclosing group, so
 * without this every radio on Google's form was reported as a field
 * called "Yes" and matched nothing.
 */
function radioQuestion(el) {
  const group = el.closest("fieldset, [role=radiogroup], [role=group]");
  if (group) {
    const legend = group.querySelector("legend, [role=heading], .question, label");
    if (legend) {
      const text = clean(legend.innerText);
      // A legend that is just the option text is the wrong element.
      if (text.length > 3 && !/^(yes|no)$/i.test(text)) return text;
    }
    const aria = group.getAttribute("aria-label");
    if (aria) return clean(aria);
  }

  // Fall back to the nearest preceding block of text, which is how forms
  // that use no fieldset still present the question visually.
  let node = el.parentElement;
  for (let depth = 0; node && depth < 5; depth++, node = node.parentElement) {
    const text = clean(node.innerText);
    if (text.length > 12 && !/^(yes|no)/i.test(text)) {
      // clean() has already collapsed newlines to spaces, so there is
      // nothing to split on - take the leading text and stop.
      return text.slice(0, 160);
    }
  }
  return "";
}

/**
 * What kind of control this is, treating a div that behaves like a
 * dropdown as a dropdown.
 */
function fieldType(el) {
  const tag = el.tagName.toLowerCase();
  if (tag === "select") return "select";
  const role = (el.getAttribute("role") || "").toLowerCase();
  if (role === "listbox" || role === "combobox") return "select";
  return el.type || "text";
}

/** Collect every fillable field on the page. */
function scan() {
  const fields = [];
  const radioGroups = new Set();

  // Custom widgets built from divs are included: Google Forms dropdowns
  // are a div with role=listbox and no underlying select, so querying
  // only real form elements misses every choice question on the page.
  const CONTROLS = "input, select, textarea, [role=listbox], [role=combobox]";

  document.querySelectorAll(CONTROLS).forEach((el, index) => {
    // A real control that also carries the role is one element, not two.
    if (
      el.hasAttribute("role") &&
      !["input", "select", "textarea"].includes(el.tagName.toLowerCase()) &&
      el.querySelector("input, select, textarea")
    ) {
      return;
    }

    if (el.type === "hidden") return;
    if (ACTION_TYPES.includes((el.type || "").toLowerCase())) return;
    if (!isVisible(el)) return;

    // One entry per radio group, not per option: the group is the
    // question, and the options are the answers to choose between.
    if (el.type === "radio") {
      const groupKey = el.name || radioQuestion(el);
      if (!groupKey || radioGroups.has(groupKey)) return;
      radioGroups.add(groupKey);

      const peers = el.name
        ? [...document.querySelectorAll(`input[type=radio][name="${CSS.escape(el.name)}"]`)]
        : [el];
      peers.forEach((peer, i) => {
        peer.dataset.omenIndex = `${index}:${i}`;
      });

      fields.push({
        id: String(index),
        label: radioQuestion(el),
        name: el.name || "",
        type: "radio",
        required: el.required || el.getAttribute("aria-required") === "true",
        options: peers.map((peer) => labelFor(peer)).filter(Boolean),
      });
      return;
    }

    const label = labelFor(el);

    // A file input is identifiable by type alone, so it is kept even
    // with no label, id, or name. Workday's upload step has exactly
    // that - one unlabelled file input behind a drop zone - and
    // discarding it reported "no form fields" on a page whose only
    // purpose is to take a resume.
    if (el.type === "file") {
      el.dataset.omenIndex = String(index);
      fields.push({
        id: String(index),
        label: label || "Resume",
        name: el.name || "",
        type: "file",
        required: false,
        options: [],
      });
      return;
    }

    if (!label && !el.id && !el.name) return;

    el.dataset.omenIndex = String(index);
    fields.push({
      id: String(index),
      label: label,
      name: el.name || "",
      type: fieldType(el),
      required: el.required || el.getAttribute("aria-required") === "true",
      options: optionsFor(el),
    });
  });

  // Some upload widgets create the file input only once "Select file" is
  // clicked, which opens a native dialog this tool must not touch. The
  // drop zone itself is always present, and a drop carries a file just
  // as well - so it stands in as the target when no input exists.
  if (!fields.some((f) => f.type === "file")) {
    const zone = [...document.querySelectorAll("div, section")].find((node) => {
      const text = clean(node.innerText).toLowerCase();
      // "Upload Resume" is a button, not a drop zone, but the region
      // around it is still what the page listens to. Phenom offers only
      // that button, so matching drop-zone wording alone found nothing.
      if (
        !/drop file|drag and drop|drop your (resume|cv)|select file|upload resume|upload your (resume|cv)|upload either/.test(
          text
        )
      ) {
        return false;
      }
      // The innermost matching element, not the page wrapper that
      // happens to contain the words.
      return text.length < 200 && node.getBoundingClientRect().height > 40;
    });
    if (zone) {
      zone.dataset.omenIndex = "dropzone";
      fields.push({
        id: "dropzone",
        label: "Resume",
        name: "",
        type: "file",
        required: false,
        options: [],
      });
    }
  }

  return fields;
}

/** Click the radio in a group whose label matches the answer. */
function selectRadio(groupId, value) {
  const peers = [...document.querySelectorAll(`[data-omen-index^="${groupId}:"]`)];
  const wanted = norm(value);
  for (const peer of peers) {
    if (norm(labelFor(peer)) === wanted) {
      peer.click();
      return true;
    }
  }
  return false;
}

function elementFor(id) {
  return (
    document.querySelector(`[data-omen-index="${id}"]`) ||
    document.querySelector(`[data-omen-index^="${id}:"]`)
  );
}

/**
 * Set a value the way the page notices.
 *
 * React and similar frameworks track the input's value internally, so
 * assigning `el.value` leaves the component's own state stale and the
 * field submits empty. Using the native setter and then dispatching the
 * events the framework listens for is what makes the change stick.
 */
function setValue(el, value) {
  const proto =
    el.tagName.toLowerCase() === "textarea"
      ? window.HTMLTextAreaElement.prototype
      : window.HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
  if (setter) setter.call(el, value);
  else el.value = value;

  el.dispatchEvent(new Event("input", { bubbles: true }));
  el.dispatchEvent(new Event("change", { bubbles: true }));
}

/** Choose an option in a native select. */
function selectOption(el, value) {
  const wanted = value.trim().toLowerCase();
  for (const option of el.options) {
    if (option.text.trim().toLowerCase() === wanted) {
      el.value = option.value;
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return true;
    }
  }
  return false;
}

/** Type into a combobox and click the matching option. */
async function fillCombobox(el, value) {
  el.focus();
  el.click();
  await pause(250);
  setValue(el, value);
  await pause(600);

  const listboxId = el.getAttribute("aria-controls");
  const scope = listboxId ? document.getElementById(listboxId) : document;
  const options = [...(scope || document).querySelectorAll("[role=option]")];
  const wanted = norm(value);

  const match =
    options.find((o) => norm(o.innerText) === wanted) ||
    options.find((o) => norm(o.innerText).startsWith(wanted + " "));

  if (match) {
    match.click();
    await pause(200);
    return true;
  }
  return false;
}

function norm(text) {
  return (text || "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
}

/** Whether two option texts are the same allowing one trailing "s". */
function sameOption(a, b) {
  const x = norm(a);
  const y = norm(b);
  if (x === y) return true;
  const trim = (t) => (t.endsWith("s") ? t.slice(0, -1) : t);
  return trim(x) === trim(y);
}

/**
 * Open a custom dropdown and click the matching option.
 *
 * Accenture's Nationality and Citizenship controls are not selects and
 * not comboboxes - they are a div that opens a menu elsewhere in the
 * document. Neither selectOption nor fillCombobox can touch them, so
 * both reported "option not offered" for a value that was answered
 * correctly and simply had nowhere to go.
 *
 * This opens the control and clicks the option by its visible text,
 * which is what a person does. It matches exactly, never approximately.
 */
async function clickAndPick(el, value) {
  const before = new Set(
    [...document.querySelectorAll("[role=option], li, [class*=option]")]
  );

  el.click();
  await pause(400);

  const candidates = [
    ...document.querySelectorAll(
      "[role=option], [role=menuitem], li, [class*=option], [class*=item]"
    ),
  ].filter((node) => {
    if (before.has(node) && node.offsetParent === null) return false;
    const rect = node.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0 && node.innerText;
  });

  for (const wanted of value.split("|").map((v) => v.trim()).filter(Boolean)) {
    const match = candidates.find((node) => sameOption(node.innerText, wanted));
    if (match) {
      match.click();
      await pause(250);
      return true;
    }
  }

  // Leave the menu closed rather than hanging open over the next field.
  el.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  return false;
}

function pause(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * Attach the tailored resume to a file input.
 *
 * A script cannot read a path off disk - browsers forbid it - but it can
 * construct a File from bytes and hand that to the input through a
 * DataTransfer. The bytes come from the local server, so no filesystem
 * access is needed in the page at all.
 */
async function attachResume(el) {
  try {
    const reply = await chrome.runtime.sendMessage({
      action: "omen-resume",
      jobId: window.__omenJobId || "",
    });
    if (!reply?.ok) return { ok: false, reason: reply?.error || "no resume available" };

    const binary = atob(reply.file.base64);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);

    const file = new File([bytes], reply.file.name, { type: "application/pdf" });
    const transfer = new DataTransfer();
    transfer.items.add(file);

    // Only a real file input has a files property to assign. A drop zone
    // standing in for one takes the file through the drop event below.
    if (el.tagName.toLowerCase() === "input") {
      el.files = transfer.files;
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    }

    // Upload widgets listen in different places: some for change on the
    // input, some for drop on a wrapper, some for drop on a region that
    // is not an ancestor of the input at all. Phenom's is a button whose
    // handler ignores a programmatic change entirely.
    //
    // The drop is therefore sent at several plausible targets. Extra
    // drops on elements that ignore them are harmless; missing the one
    // that listens means no resume, which is the failure being fixed.
    const targets = new Set();
    if (el.tagName.toLowerCase() === "input") {
      const wrapper = el.closest("[class*=drop], [class*=upload], [class*=file], form");
      if (wrapper) targets.add(wrapper);
      if (el.parentElement) targets.add(el.parentElement);
    } else {
      targets.add(el);
    }
    for (const node of document.querySelectorAll(
      "[class*=dropzone], [class*=drop-zone], [class*=upload], [data-automation-id*=file]"
    )) {
      if (node.getBoundingClientRect().height > 20) targets.add(node);
    }

    for (const node of targets) {
      node.dispatchEvent(
        new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: transfer })
      );
    }

    // Verified rather than assumed: an input whose files did not stick
    // means the page rejected the assignment, and reporting success
    // there is how a resume goes missing without anyone noticing.
    if (el.tagName.toLowerCase() === "input" && el.files && el.files.length === 0) {
      return { ok: false, reason: "the page did not accept the file - attach it yourself" };
    }
    return { ok: true, reason: "" };
  } catch (error) {
    return { ok: false, reason: `attach failed: ${error.message}` };
  }
}

/** Ask the server, then fill what it answered. */
async function run() {
  const fields = scan();
  if (!fields.length) {
    return { ok: false, message: "No form fields found on this page." };
  }

  // Routed through the background worker rather than fetched here: this
  // script runs in the page's origin, and a strict Content-Security-
  // Policy - Google's careers portal has one - blocks the request to
  // 127.0.0.1 silently.
  let payload;
  try {
    const reply = await chrome.runtime.sendMessage({
      action: "omen-answer",
      fields,
      url: location.href,
    });
    if (!reply?.ok) return { ok: false, message: reply?.error || "No reply from OMEN." };
    payload = reply.payload;
  } catch (error) {
    return { ok: false, message: `Extension error: ${error.message}` };
  }

  let filled = 0;
  const skipped = [];

  for (const answer of payload.answers || []) {
    const el = elementFor(answer.id);
    if (!el) continue;

    if (answer.action === "attach_resume") {
      const attached = await attachResume(el);
      if (attached.ok) {
        filled++;
        el.style.outline = "2px solid #4ade80";
      } else {
        skipped.push({ label: answer.label, reason: attached.reason });
      }
      continue;
    }
    if (answer.action !== "fill" || !answer.value) {
      if (answer.label) skipped.push({ label: answer.label, reason: answer.reason });
      continue;
    }

    // A pipe-separated value is an internal list of alternative wordings.
    // One reached a real application as literal "India|Indian|Indian
    // Citizen" text. The server no longer sends them, and this refuses
    // them too - a value with a pipe in it is a bug, not an answer, and
    // it should stop here rather than land in a field.
    if (answer.value.includes("|")) {
      skipped.push({
        label: answer.label,
        reason: "internal alternatives list - not filled, please report",
      });
      continue;
    }

    try {
      const tag = el.tagName.toLowerCase();
      if (el.type === "radio" || answer.type === "radio") {
        if (selectRadio(answer.id, answer.value)) filled++;
        else skipped.push({ label: answer.label, reason: "option not offered" });
      } else if (tag === "select") {
        if (selectOption(el, answer.value)) filled++;
        else if (await clickAndPick(el, answer.value)) filled++;
        else skipped.push({ label: answer.label, reason: "option not offered" });
      } else if (el.getAttribute("role") === "combobox") {
        if (await fillCombobox(el, answer.value)) filled++;
        else if (await clickAndPick(el, answer.value)) filled++;
        else skipped.push({ label: answer.label, reason: "option not offered" });
      } else if (el.getAttribute("role") === "listbox") {
        // A div dropdown - Google Forms, and most design systems. There
        // is nothing to type into, so it has to be opened and clicked.
        if (await clickAndPick(el, answer.value)) filled++;
        else skipped.push({ label: answer.label, reason: "option not offered" });
      } else if (el.type === "checkbox") {
        if (["yes", "true", "1"].includes(answer.value.toLowerCase()) && !el.checked) {
          el.click();
        }
        filled++;
      } else {
        setValue(el, answer.value);
        filled++;
      }
      el.style.outline = "2px solid #4ade80";
    } catch (error) {
      skipped.push({ label: answer.label, reason: error.message });
    }
  }

  return {
    ok: true,
    filled,
    total: fields.length,
    skipped,
    // Sent back so a run that fills nothing can still be diagnosed:
    // knowing which labels were seen is the difference between "the
    // scan found nothing" and "the answers did not apply".
    seen: fields.slice(0, 25).map((f) => f.label || f.name || f.type),
  };
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message?.action === "omen-fill") {
    run().then(sendResponse);
    return true; // keeps the channel open for the async reply
  }
  return false;
});

/**
 * Whether this page looks like a job application rather than a login,
 * a search box, or a newsletter signup.
 *
 * Deliberately strict. Announcing a page is harmless, but filling one is
 * not, and the cost of a false positive is this tool typing a phone
 * number into somebody's search field.
 */
function looksLikeApplication(fields) {
  if (!fields.length) return false;

  const url = location.href.toLowerCase();
  const onApplyPage = /apply|career|job|candidate|recruit|hiring|greenhouse|lever|workday|keka|icims|forms\.gle|docs\.google\.com\/forms/.test(
    url
  );
  if (!onApplyPage) return false;

  // A login page has few fields and a password. Neither belongs here.
  if (fields.some((f) => f.type === "password")) return false;

  // A step whose only control is a file input is still an application
  // step - Workday opens with exactly that, one unlabelled upload and
  // nothing else. Requiring four fields skipped the page the resume was
  // meant for.
  if (fields.some((f) => f.type === "file")) return true;

  if (fields.length < 3) return false;
  const labels = fields.map((f) => (f.label || "").toLowerCase()).join(" ");
  return /name|email|resume|experience|phone|number|authoriz|sponsor/.test(labels);
}

/**
 * Tell the local server what is on screen, then fill it.
 *
 * The extension is the only thing that can see a form behind a login, so
 * it reports one as soon as it appears. Filling follows automatically
 * because that is the point - but submitting never does, which is the
 * one line this tool does not cross.
 */
async function announceAndFill() {
  const fields = scan();
  if (!looksLikeApplication(fields)) return null;

  try {
    await chrome.runtime.sendMessage({
      action: "omen-form-seen",
      url: location.href,
      title: document.title,
      fields: fields.map((f) => f.label || f.name || f.type),
    });
  } catch {
    // The server being down must not stop the fill; the popup reports it.
  }

  const result = await run();
  if (result?.ok) {
    console.info(
      `OMEN filled ${result.filled} of ${result.total} fields. ` +
        `Nothing was submitted - check every value before you do.`
    );
  }
}

/**
 * Watch for a form appearing, and fill it when one does.
 *
 * A single timed scan after load is not enough. Every serious ATS is a
 * single-page app: Workday moves through seven steps and Google Forms
 * through several sections without ever reloading, so a one-shot scan
 * sees the first screen and nothing after it. That is why filling still
 * had to be triggered by hand on every step.
 *
 * The signature is the set of field labels. Refilling the same screen
 * repeatedly would fight the user's own edits, so work only happens when
 * the set actually changes.
 */
/**
 * Phrases a page shows only after an application has been received.
 *
 * Deliberately narrow, and all past-tense. "Submit your application" is
 * an instruction on the form itself; "your application has been
 * submitted" is a receipt. Matching the former would mark a job applied
 * the moment its form opened, which removes it from the queue without
 * anything having been sent.
 */
const CONFIRMATIONS = [
  /thank you for (applying|your application|your interest)/i,
  /your application (has been|was) (successfully )?(submitted|received|sent)/i,
  /application (successfully )?(submitted|received|complete)/i,
  /we('| ha)ve received your application/i,
  /(application|candidate) (id|reference|number)\s*[:#]/i,
  /you have (successfully )?applied/i,
];

/**
 * Tell the server an application was confirmed, once per page.
 *
 * Only the page's own words count. Nothing infers submission from a form
 * having been filled - a filled form is not a sent one, and a status of
 * "applied" that is merely likely is worse than none, because it removes
 * the job from the queue silently.
 */
async function checkForConfirmation() {
  if (window.__omenConfirmed) return;

  const text = clean(document.body?.innerText || "").slice(0, 6000);
  const hit = CONFIRMATIONS.map((re) => text.match(re)).find(Boolean);
  if (!hit) return;

  // A page still showing a fillable form is not a confirmation page,
  // whatever else it says.
  if (document.querySelectorAll("input:not([type=hidden]), textarea").length > 3) {
    return;
  }

  window.__omenConfirmed = true;
  try {
    const reply = await chrome.runtime.sendMessage({
      action: "omen-applied",
      url: location.href,
      title: document.title,
      evidence: hit[0].slice(0, 160),
    });
    console.info(
      reply?.matched
        ? `OMEN marked ${reply.company} as applied - "${hit[0]}"`
        : `OMEN saw a confirmation but matched no known job: "${hit[0]}"`
    );
  } catch {
    // Nothing to do here; the status stays as it was, which is correct.
  }
}

function watchForForms() {
  let signature = "";
  let timer = null;
  let busy = false;

  const check = async () => {
    if (busy) return;

    // Checked before filling: a confirmation page is the end of an
    // application, not another form to complete.
    await checkForConfirmation();

    const fields = scan();
    const next = fields.map((f) => `${f.label}|${f.type}`).join("~");
    if (!next || next === signature) return;
    if (!looksLikeApplication(fields)) return;

    signature = next;
    busy = true;
    try {
      await announceAndFill();
    } finally {
      busy = false;
    }
  };

  const schedule = () => {
    clearTimeout(timer);
    // Debounced: an SPA mutates the DOM continuously while rendering,
    // and scanning mid-render finds half a form.
    timer = setTimeout(check, 1200);
  };

  new MutationObserver(schedule).observe(document.documentElement, {
    childList: true,
    subtree: true,
  });

  // A route change that swaps content without touching the DOM tree the
  // observer watches still needs to be noticed.
  for (const method of ["pushState", "replaceState"]) {
    const original = history[method];
    history[method] = function (...args) {
      const result = original.apply(this, args);
      schedule();
      return result;
    };
  }
  window.addEventListener("popstate", schedule);

  schedule();
}

if (!window.__omenWatching) {
  window.__omenWatching = true;
  watchForForms();
}

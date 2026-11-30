const fields = [
  ["legal_name", "Legal name"], ["hq_city", "Headquarters"], ["ceo", "Chief executive"],
  ["founded_year", "Year founded"], ["headcount_range", "Headcount"], ["funding_total", "Total funding"],
];
const providerNames = { nimble: "Nimble", tavily: "Tavily", kernel: "Kernel", browserbase: "Browserbase" };
const kindNames = { own: "Company site", filing: "Registry filing", news: "News report", aggregator: "Aggregator" };
const sessionKey = "dossier.session.v1";
const main = document.querySelector("#main");
const { screen, domain, requestHost } = document.body.dataset;
const number = new Intl.NumberFormat("en-US");
const dollars = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });
const calendar = new Intl.DateTimeFormat("en-US", {
  dateStyle: "medium", timeStyle: "short", timeZone: "UTC",
});
const labels = { unknown: "Unknown", known: "Known", contested: "Contested", building: "Building", ready: "Ready", failed: "Failed" };

function node(tag, attrs = {}, ...children) {
  const element = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value !== undefined && value !== null) element.setAttribute(key, value);
  }
  element.append(...children.flat().filter(child => child !== null && child !== undefined));
  return element;
}

function session() {
  try {
    const value = JSON.parse(localStorage.getItem(sessionKey));
    return typeof value?.token === "string" && typeof value?.display_name === "string" ? value : null;
  } catch {
    return null;
  }
}

function logout() {
  localStorage.removeItem(sessionKey);
  location.assign("/login");
}

function accountNav() {
  const account = document.querySelector("#account");
  const current = session();
  if (!current) {
    account.append(node("a", { href: "/login" }, "Sign in"), node("a", { class: "nav-action", href: "/signup" }, "Create account"));
    return;
  }
  const button = node("button", { class: "quiet account-logout", type: "button", "data-testid": "logout-button" }, "Sign out");
  button.addEventListener("click", logout);
  account.append(node("span", { class: "account-name", "data-testid": "current-user" }, current.display_name), button);
}

class RequestError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

async function api(path, { method = "GET", body, key, authenticated = true } = {}) {
  const headers = { Accept: "application/json" };
  const current = authenticated && session();
  if (current) headers.Authorization = `Bearer ${current.token}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (key) headers["Idempotency-Key"] = key;
  const response = await fetch(path, { method, headers, body, cache: "no-store", signal: AbortSignal.timeout(9000) });
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    throw new RequestError(response.status, data?.error?.message || "The service could not complete the request.");
  }
  return JSON.parse(await response.text(), (_name, value, context) => {
    if (typeof value === "number" && !Number.isSafeInteger(value) && /^\d+$/.test(context?.source ?? "")) {
      return BigInt(context.source);
    }
    return value;
  });
}

function signInAgain(error) {
  if (error.status === 401 && session()) {
    logout();
    return true;
  }
  return false;
}

function notice(text, kind = "neutral", testid) {
  return node("p", { class: `notice ${kind}`, role: kind === "error" ? "alert" : "status", "data-testid": testid }, text);
}

function badge(value, { exact = false, testid } = {}) {
  return node("span", { class: `badge ${value}`, "data-testid": testid }, exact ? value : labels[value]);
}

function heading(title, description) {
  return node("div", { class: "page-heading" }, node("h1", {}, title), description && node("p", {}, description));
}

function inputRow(id, label, attributes) {
  const input = node("input", { id, "data-testid": id, ...attributes });
  return [node("div", { class: "input-row" }, node("label", { for: id }, label), input), input];
}

function formatDate(value) {
  return value ? `${calendar.format(new Date(value))} UTC` : null;
}

function dateLabel(value) {
  return node("time", { datetime: value }, formatDate(value));
}

function formatted(field, value) {
  if (field === "funding_total") return dollars.format(value);
  if (field === "headcount_range") {
    return value.split("-").map(part => part.endsWith("+") ? `${number.format(Number(part.slice(0, -1)))}+` : number.format(Number(part))).join("–");
  }
  return String(value);
}

function dossierPath(value, suffix = "") {
  const input = value.startsWith("www.") ? `www.${value}` : value;
  return `/dossiers/${encodeURIComponent(input)}${suffix}`;
}

function external(url, text) {
  // A citation URL is data received from a provider, not executable page content.
  if (!/^https?:\/\//i.test(url)) return node("span", {}, text);
  return node("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, text);
}

function sourceHost(url) {
  try { return new URL(url).hostname; } catch { return url; }
}

function guest() {
  main.append(node("section", { class: "welcome panel" },
    heading("Company research, with sources", "Sign in to research companies and compare the evidence behind each dossier."),
    node("div", { class: "actions" }, node("a", { class: "primary", href: "/signup" }, "Create account"),
      node("a", { class: "secondary", href: "/login" }, "Sign in"))));
}

function authPage(mode) {
  const signingUp = mode === "signup";
  const verb = signingUp ? "Create account" : "Sign in";
  const [emailRow, email] = inputRow(`${mode}-email`, "Email address", { type: "email", autocomplete: "email" });
  const [passwordRow, password] = inputRow(`${mode}-password`, "Password", {
    type: "password", autocomplete: signingUp ? "new-password" : "current-password",
    "aria-describedby": signingUp ? "password-help" : null,
  });
  const [nameRow, name] = inputRow("signup-display-name", "Display name", { type: "text", autocomplete: "name" });
  const feedback = node("div");
  const submit = node("button", { type: "submit", class: "primary", "data-testid": `${mode}-submit` }, verb);
  const form = node("form", { class: "auth-form", novalidate: "" },
    signingUp ? nameRow : null, emailRow, passwordRow,
    signingUp ? node("p", { id: "password-help", class: "input-help" }, "Use at least 8 characters.") : null,
    feedback, submit);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled) return;
    feedback.replaceChildren();
    submit.disabled = true;
    submit.textContent = signingUp ? "Creating account…" : "Signing in…";
    const body = { email: email.value, password: password.value };
    if (signingUp) body.display_name = name.value;
    try {
      const result = await api(`/auth/${mode}`, { method: "POST", body: JSON.stringify(body), authenticated: false });
      localStorage.setItem(sessionKey, JSON.stringify(result));
      location.assign("/");
    } catch (error) {
      feedback.append(notice(error instanceof RequestError ? error.message : "Could not reach the service. Try again.", "error", "auth-error"));
      submit.disabled = false;
      submit.textContent = verb;
    }
  });
  main.append(node("section", { class: "auth-card panel" }, heading(verb), form,
    node("p", { class: "auth-footer" }, signingUp ? "Already have an account? " : "New to Dossier? ",
      node("a", { href: signingUp ? "/login" : "/signup" }, signingUp ? "Sign in" : "Create account"))));
}

function newKey() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");
}

function writeForm({ form, input, submit, feedback, action, path, body, label, busyLabel, success }) {
  let pending = null;
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled) return;
    if (!pending) feedback.replaceChildren();
    pending ??= { key: newKey(), body: body?.() };
    submit.disabled = true;
    submit.textContent = busyLabel;
    if (input) input.readOnly = true;
    try {
      const response = await api(path, { method: "POST", ...pending });
      pending = null;
      feedback.replaceChildren();
      success(response);
    } catch (error) {
      if (signInAgain(error)) return;
      feedback.replaceChildren();
      if (error instanceof RequestError && error.status >= 400 && error.status < 500) {
        pending = null;
        feedback.append(notice(error.message, "error", `${action}-error`));
      } else {
        const message = action === "research"
          ? "The connection dropped before research could be confirmed. Retry to recover this request."
          : "The connection dropped before refresh could be confirmed. Retry to recover this request.";
        feedback.append(notice(message, "uncertain", `${action}-uncertain`));
      }
    } finally {
      submit.disabled = false;
      submit.textContent = pending ? `Retry ${action}` : label;
      if (input) input.readOnly = Boolean(pending);
    }
  });
}

async function listAll(query = "", isCurrent = () => true) {
  const dossiers = [];
  let offset = 0;
  while (isCurrent()) {
    const params = new URLSearchParams({ q: query, limit: "200", offset: String(offset) });
    const result = await api(`/dossiers?${params}`);
    dossiers.push(...result.dossiers);
    if (!result.has_more || !result.dossiers.length) break;
    offset += result.dossiers.length;
  }
  return dossiers;
}

function listPage() {
  const [domainRow, domainInput] = inputRow("research-domain", "Company domain", {
    type: "text", inputmode: "url", placeholder: "example.com", spellcheck: "false", autocomplete: "off",
  });
  const [searchRow, search] = inputRow("dossier-search", "Find a dossier", { type: "search", placeholder: "Search by domain or legal name" });
  const researchButton = node("button", { type: "submit", class: "primary", "data-testid": "research-submit" }, "Research company");
  const researchFeedback = node("div");
  const researchForm = node("form", { class: "stack", novalidate: "" }, domainRow, researchButton, researchFeedback);
  const results = node("div", { "aria-live": "polite", class: "list-results" });
  const researchPanel = node("section", { class: "research-panel panel" }, node("h2", {}, "Research a company"), researchForm);
  const listPanel = node("section", { class: "list-panel panel" }, node("h2", {}, "Company index"), searchRow, results);
  main.append(heading("Dossiers", "Follow a company’s facts back to the sources that support them."),
    node("div", { class: "workspace-grid" }, listPanel, researchPanel));

  writeForm({
    form: researchForm, input: domainInput, submit: researchButton, feedback: researchFeedback,
    action: "research", path: "/dossiers", body: () => JSON.stringify({ domain: domainInput.value }),
    label: "Research company", busyLabel: "Submitting…", success: response => location.assign(dossierPath(response.domain)),
  });

  let requestNumber = 0;
  async function updateList() {
    const current = ++requestNumber;
    const query = search.value;
    results.replaceChildren(notice("Loading dossiers…"));
    try {
      const dossiers = await listAll(query, () => current === requestNumber);
      if (current !== requestNumber) return;
      if (!dossiers.length) {
        results.replaceChildren(notice(query ? "No dossiers match this search." : "No dossiers yet. Research a company to begin.", "empty", "empty-dossiers"));
        return;
      }
      const list = node("ul", { class: "record-list", "data-testid": "dossier-list" });
      for (const record of dossiers) {
        list.append(node("li", { "data-testid": `dossier-item-${record.domain}`, "data-state": record.state },
          node("a", { class: "record-link", href: dossierPath(record.domain) },
            node("div", { class: "record-name" }, node("strong", {}, record.legal_name || record.domain),
              record.legal_name && node("span", { class: "muted" }, record.domain)),
            badge(record.state), node("span", { class: "record-arrow", "aria-hidden": "true" }, "↗"))));
      }
      results.replaceChildren(list);
    } catch (error) {
      if (current === requestNumber && !signInAgain(error)) {
        results.replaceChildren(notice("Could not load dossiers. Edit the search to try again.", "error"));
      }
    }
  }
  search.addEventListener("input", updateList);
  updateList();
}

function citation(field, item, index) {
  return node("figure", { class: "citation", "data-testid": `citation-${field}-${index + 1}`, "data-provider": item.provider },
    node("blockquote", {}, item.excerpt),
    node("figcaption", { class: "source-line" }, external(item.url, sourceHost(item.url)),
      node("span", {}, providerNames[item.provider] || item.provider)));
}

function fieldCard(field, label, record) {
  const citations = node("div", { class: "citations", "data-testid": `field-citations-${field}` },
    record.citations.map((item, index) => citation(field, item, index)));
  return node("section", { class: `field-card panel ${record.status}`, "data-testid": `field-${field}`, "data-status": record.status },
    node("div", { class: "field-heading" }, node("h2", {}, label),
      badge(record.status, { testid: record.status === "contested" ? `field-contested-${field}` : null })),
    record.value === null ? node("p", { class: "missing-value" }, "No supported value") :
      node("p", { class: "field-value", "data-testid": `field-value-${field}`, "data-value": String(record.value) }, formatted(field, record.value)),
    citations);
}

function backLink(href, label) {
  return node("a", { class: "back-link", href }, `← ${label}`);
}

function detailPage() {
  const shell = node("header", { class: "dossier-heading panel" }, backLink("/", "Dossiers"),
    node("h1", { "data-testid": "dossier-domain" }, domain));
  const detailMeta = node("div", { class: "dossier-meta", "aria-live": "polite" });
  const feedback = node("div", { class: "detail-feedback" });
  const fieldsArea = node("div", { class: "fields" });
  const readNotice = node("div", { "aria-live": "polite" });
  const refresh = node("button", { type: "submit", class: "primary", "data-testid": "dossier-refresh" }, "Refresh research");
  const refreshForm = node("form", {}, refresh);
  const reload = node("button", { type: "button", class: "secondary", "data-testid": "dossier-reload" }, "Reload");
  const evidenceLink = node("a", { class: "secondary", href: dossierPath(domain, "/evidence"), "data-testid": "dossier-evidence-link" }, "View evidence");
  shell.append(detailMeta, node("div", { class: "actions" }, refreshForm, reload, evidenceLink), feedback);
  main.append(shell, readNotice, fieldsArea);

  let readNumber = 0;
  let displayedRead = 0;
  let pollTimer = null;
  let currentDossier = null;
  const path = `/dossiers/${encodeURIComponent(requestHost)}`;
  refresh.disabled = true;

  function pollWhileBuilding(state) {
    if (state === "building") {
      pollTimer ??= setInterval(load, 1500);
    } else if (pollTimer !== null) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function applyDossier(dossier) {
    currentDossier = dossier;
    detailMeta.replaceChildren(badge(dossier.state, { exact: true, testid: "dossier-state" }),
      node("span", { "data-testid": "dossier-spent", "data-units": String(dossier.spent_units) }, `${number.format(dossier.spent_units)} units spent`),
      dossier.researched_at ? node("span", { "data-testid": "dossier-researched-at" }, "Researched ", dateLabel(dossier.researched_at)) : null);
    fieldsArea.replaceChildren(...fields.map(([field, label]) => fieldCard(field, label, dossier.fields[field])));
    refresh.disabled = false;
    pollWhileBuilding(dossier.state);
  }

  async function load() {
    const issued = ++readNumber;
    if (!currentDossier) readNotice.replaceChildren(notice("Loading dossier…"));
    try {
      const dossier = await api(path);
      if (issued < displayedRead) return;
      displayedRead = issued;
      readNotice.replaceChildren();
      applyDossier(dossier);
    } catch (error) {
      if (issued < displayedRead) return;
      displayedRead = issued;
      if (signInAgain(error)) return;
      if (error instanceof RequestError && error.status === 404) {
        currentDossier = null;
        pollWhileBuilding(null);
        detailMeta.replaceChildren();
        fieldsArea.replaceChildren();
        refresh.disabled = true;
        readNotice.replaceChildren(notice("This company does not have a dossier yet.", "empty", "dossier-not-found"));
      } else {
        readNotice.replaceChildren(notice("Could not load the dossier. Try reloading.", "error"));
      }
    }
  }

  reload.addEventListener("click", load);
  writeForm({ form: refreshForm, submit: refresh, feedback, action: "refresh", path: `${path}/refresh`,
    label: "Refresh research", busyLabel: "Requesting refresh…", success: load });
  load();
}

function candidate(field, item, index) {
  return node("li", {
    class: `candidate ${item.selected ? "selected" : ""}`, "data-testid": `candidate-${field}-${index + 1}`,
    "data-value": String(item.value), "data-provider": item.provider, "data-kind": item.kind ?? "",
    "data-url": item.url, "data-published-at": item.published_at ?? "", "data-selected": String(item.selected),
  },
    node("div", { class: "candidate-heading" }, node("strong", {}, formatted(field, item.value)),
      item.selected ? node("span", { class: "badge known" }, "Selected") : null),
    node("blockquote", {}, item.excerpt),
    node("div", { class: "source-line" }, external(item.url, sourceHost(item.url)),
      node("span", {}, providerNames[item.provider] || item.provider),
      node("span", {}, kindNames[item.kind] || "Unrecorded page kind"),
      item.published_at ? dateLabel(item.published_at) : node("span", {}, "Undated")));
}

async function evidencePage() {
  const sections = node("div", { class: "evidence-sections" }, notice("Loading evidence…"));
  main.append(backLink(dossierPath(domain), "Dossier"), heading("Source evidence", domain), sections);
  try {
    const dossier = await api(`/dossiers/${encodeURIComponent(requestHost)}`);
    sections.replaceChildren(...fields.map(([field, label]) => {
      const candidates = dossier.fields[field].candidates;
      return node("section", { class: "evidence-section panel" }, node("h2", {}, label),
        candidates.length ? node("ol", { class: "candidate-list", "data-testid": `evidence-${field}` },
          candidates.map((item, index) => candidate(field, item, index))) :
          node("div", { "data-testid": `evidence-${field}` }, notice("No candidate was found for this field.", "empty", `evidence-empty-${field}`)));
    }));
  } catch (error) {
    if (signInAgain(error)) return;
    sections.replaceChildren(notice(error.status === 404 ? "This company does not have a dossier yet." : "Could not load evidence. Reload to try again.", "error"));
  }
}

async function contestedPage() {
  const results = node("div", { "aria-live": "polite" }, notice("Loading contested fields…"));
  main.append(heading("Contested fields", "Compare the values where sources disagree."), results);
  try {
    const dossiers = await listAll();
    const list = node("ul", { class: "contested-list panel", "data-testid": "contested-list" });
    for (let start = 0; start < dossiers.length; start += 12) {
      const part = dossiers.slice(start, start + 12);
      const details = await Promise.all(part.map(record => api(dossierPath(record.domain)).catch(error => {
        if (error.status === 404) return null;
        throw error;
      })));
      for (const dossier of details.filter(Boolean)) {
        for (const [field, label] of fields) {
          const record = dossier.fields[field];
          if (record.status !== "contested") continue;
          const values = [...new Set(record.candidates.map(item => item.value))];
          list.append(node("li", { "data-testid": `contested-item-${dossier.domain}-${field}`, "data-value": String(record.value) },
            node("a", { href: dossierPath(dossier.domain, "/evidence"), class: "contested-link" },
              node("div", { class: "contested-heading" }, node("strong", {}, label), node("span", { class: "muted" }, dossier.domain)),
              node("div", { class: "value-stack" }, values.map(value => node("span", { class: "value-pill" }, formatted(field, value)))),
              node("span", { class: "record-arrow", "aria-hidden": "true" }, "↗"))));
        }
      }
    }
    results.replaceChildren(list.childElementCount ? list : notice("No contested fields across your dossiers.", "empty", "empty-contested"));
  } catch (error) {
    if (signInAgain(error)) return;
    results.replaceChildren(notice("Could not load contested fields. Reload to try again.", "error"));
  }
}

accountNav();
if (screen === "signup" || screen === "login") authPage(screen);
else if (!session()) guest();
else if (screen === "list") listPage();
else if (screen === "detail") detailPage();
else if (screen === "evidence") evidencePage();
else if (screen === "contested") contestedPage();

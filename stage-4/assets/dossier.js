const FIELDS = [
  ["legal_name", "Legal name"],
  ["hq_city", "Headquarters"],
  ["ceo", "Chief executive"],
  ["founded_year", "Founded"],
  ["headcount_range", "Headcount"],
  ["funding_total", "Equity funding"],
];
const KINDS = {
  own: "Company site",
  filing: "Filing",
  news: "News",
  aggregator: "Aggregator",
};
const EXECUTIVES = [
  ["cfo", "Chief financial officer"],
  ["coo", "Chief operating officer"],
  ["cto", "Chief technology officer"],
];
const SESSION = "dossier.session";
const root = document.querySelector("#main");
const topbar = document.querySelector("#topbar");
const path = window.location.pathname;
const number = new Intl.NumberFormat("en-US");
const dollars = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });
const dates = new Intl.DateTimeFormat("en-US", { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" });

function el(tag, attrs = {}, ...content) {
  const element = document.createElement(tag);
  for (const [attribute, value] of Object.entries(attrs)) {
    if (value !== null && value !== undefined) element.setAttribute(attribute, value);
  }
  for (const child of content.flat(Infinity)) {
    if (child !== null && child !== undefined) element.append(child);
  }
  return element;
}

const test = (name) => ({ "data-testid": name });
const button = (text, classes, attrs = {}) => el("button", { type: "button", class: classes, ...attrs }, text);
const link = (text, href, classes = "", attrs = {}) => el("a", { href, class: classes, ...attrs }, text);
const div = (classes, ...children) => el("div", { class: classes }, ...children);
const message = (text, type, id) => el("p", { class: "message " + type, role: type === "bad" ? "alert" : "status", ...(id ? test(id) : {}) }, text);
const empty = (title, description, id) => el("div", { class: "empty", ...(id ? test(id) : {}) }, el("strong", {}, title), el("p", {}, description));
const loading = (label) => message(label, "loading");

function savedSession() {
  try {
    const value = JSON.parse(localStorage.getItem(SESSION));
    return value && typeof value.token === "string" && typeof value.display_name === "string" ? value : null;
  } catch {
    return null;
  }
}

let session = savedSession();

function nextPath() {
  const next = new URLSearchParams(window.location.search).get("next");
  if (!next || !next.startsWith("/") || next.startsWith("//")) return "/";
  const target = new URL(next, window.location.origin);
  return target.origin === window.location.origin && target.pathname !== "/login" && target.pathname !== "/signup"
    ? target.pathname + target.search + target.hash : "/";
}

function loginPath() {
  return "/login?next=" + encodeURIComponent(path + window.location.search);
}

function navLink(text, url, active) {
  return link(text, url, "nav-link", active ? { "aria-current": "page" } : {});
}

function header() {
  const logo = el("a", { class: "brand", href: "/", "aria-label": "Dossier home" },
    el("span", { class: "brand-icon", "aria-hidden": "true" }), el("span", {}, "Dossier"));
  const nav = el("nav", { class: "navigation", "aria-label": "Main" },
    navLink("Dossiers", "/", path === "/" || path.startsWith("/dossiers/")),
    navLink("Contested", "/contested", path === "/contested"));
  const user = div("account");
  if (session) {
    const logout = button("Sign out", "sign-out", test("logout-button"));
    logout.addEventListener("click", () => {
      localStorage.removeItem(SESSION);
      window.location.assign("/login");
    });
    user.append(el("span", { class: "current-user", ...test("current-user") }, session.display_name), logout);
  } else {
    user.append(navLink("Log in", "/login", path === "/login"), navLink("Sign up", "/signup", path === "/signup"));
  }
  topbar.replaceChildren(div("topbar-inner", logo, session ? nav : null, user));
}

class Refused extends Error {
  constructor(status, detail) {
    super(detail || "The service refused the request.");
    this.status = status;
  }
}

async function api(url, { body, key, method = "GET", authenticated = true } = {}) {
  const headers = { Accept: "application/json" };
  if (authenticated && session) headers.Authorization = "Bearer " + session.token;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (key) headers["Idempotency-Key"] = key;
  const response = await fetch(url, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  const payload = await response.json();
  if (!response.ok) {
    if (response.status >= 400 && response.status < 500 && payload.error) {
      throw new Refused(response.status, payload.error.message);
    }
    throw new Error("The service did not confirm this request.");
  }
  return payload;
}

function handleSession(error) {
  if (!(error instanceof Refused) || error.status !== 401) return false;
  localStorage.removeItem(SESSION);
  window.location.replace(loginPath());
  return true;
}

function key() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function domainPath(domain) {
  const segment = domain.startsWith("www.") ? "www." + domain : domain;
  return "/dossiers/" + encodeURIComponent(segment);
}

function fieldValue(field, value) {
  if (field === "funding_total") return dollars.format(value);
  if (field === "headcount_range") return value.split("-").map((part) => part.endsWith("+")
    ? number.format(Number(part.slice(0, -1))) + "+" : number.format(Number(part))).join("–");
  return String(value);
}

function date(value) {
  return dates.format(new Date(value)) + " UTC";
}

function stateChip(state, attrs = {}) {
  return el("span", { class: "chip " + state, ...attrs }, el("span", { class: "chip-dot", "aria-hidden": "true" }), state);
}

function titleBlock(heading, summary) {
  return div("title-block", el("h1", {}, heading), summary ? el("p", {}, summary) : null);
}

function input(labelText, id, attributes = {}) {
  const control = el("input", { id, ...test(id), ...attributes });
  return [el("label", { for: id }, labelText), control];
}

function authScreen(signup) {
  const type = signup ? "signup" : "login";
  const [emailLabel, email] = input("Email", type + "-email", { type: "email", autocomplete: "email", required: "" });
  const [passwordLabel, password] = input("Password", type + "-password", { type: "password", autocomplete: signup ? "new-password" : "current-password", required: "" });
  const [nameLabel, name] = input("Display name", "signup-display-name", { autocomplete: "nickname", maxlength: "100", required: "" });
  const submit = button(signup ? "Create account" : "Log in", "primary", { ...test(type + "-submit"), type: "submit" });
  const feedback = div("feedback");
  const form = el("form", { class: "auth-form", novalidate: "" },
    signup ? div("input-stack", nameLabel, name) : null,
    div("input-stack", emailLabel, email),
    div("input-stack", passwordLabel, password),
    feedback, submit);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    submit.disabled = true;
    feedback.replaceChildren(loading("Signing in…"));
    const body = { email: email.value, password: password.value };
    if (signup) body.display_name = name.value;
    try {
      const result = await api("/auth/" + type, { method: "POST", body, authenticated: false });
      localStorage.setItem(SESSION, JSON.stringify(result));
      window.location.assign(nextPath());
    } catch (error) {
      feedback.replaceChildren(message(error instanceof Refused ? error.message : "Couldn't reach the service. Try again.", "bad", "auth-error"));
      submit.disabled = false;
    }
  });
  const alternative = signup ? "/login" : "/signup";
  const target = new URLSearchParams(window.location.search).get("next");
  root.append(el("section", { class: "auth-card surface" },
    titleBlock(signup ? "Create your account" : "Log in to Dossier", signup ? "Start researching companies and comparing their sources." : "Continue to your company research."),
    form,
    el("p", { class: "auth-switch" }, signup ? "Already have an account? " : "Need an account? ",
      link(signup ? "Log in" : "Sign up", alternative + (target ? "?next=" + encodeURIComponent(target) : ""), "text-link"))));
}

async function dossierList(search) {
  const dossiers = [];
  const limit = 200;
  for (let offset = 0; ; offset += limit) {
    const query = new URLSearchParams({ q: search, limit: String(limit), offset: String(offset) });
    const page = await api("/dossiers?" + query);
    dossiers.push(...page.dossiers);
    if (!page.has_more) return dossiers;
  }
}

function writeAction({ trigger, submit, feedback, name, endpoint, body, completed, inputControl }) {
  let pending;
  let sending = false;
  const label = trigger.textContent;

  submit.addEventListener(submit === trigger ? "click" : "submit", async (event) => {
    event.preventDefault();
    if (sending) return;
    sending = true;
    trigger.disabled = true;
    pending ||= { key: key(), body: body() };
    feedback.replaceChildren(loading(name === "research" ? "Submitting research…" : "Submitting refresh…"));
    try {
      const result = await api(endpoint, { method: "POST", ...pending });
      pending = null;
      trigger.textContent = label;
      if (inputControl) inputControl.readOnly = false;
      feedback.replaceChildren();
      completed(result);
    } catch (error) {
      if (handleSession(error)) return;
      if (error instanceof Refused) {
        pending = null;
        trigger.textContent = label;
        if (inputControl) inputControl.readOnly = false;
        feedback.replaceChildren(message(error.message, "bad", name + "-error"));
      } else {
        trigger.textContent = name === "research" ? "Retry research" : "Retry refresh";
        if (inputControl) inputControl.readOnly = true;
        feedback.replaceChildren(message("The response was lost. Retry to recover the original request.", "uncertain", name + "-uncertain"));
      }
    } finally {
      sending = false;
      trigger.disabled = false;
    }
  });
}

function listScreen() {
  const [domainLabel, domain] = input("Company domain", "research-domain", { placeholder: "example.com", autocomplete: "off", autocapitalize: "none", spellcheck: "false" });
  const start = button("Research company", "primary", { ...test("research-submit"), type: "submit" });
  const writeFeedback = div("feedback");
  const form = el("form", { class: "research-form" }, div("research-input", domainLabel, domain), start);
  const hero = el("section", { class: "list-hero surface" },
    titleBlock("Company dossiers", "Research a company and trace each fact back to its source."),
    form, writeFeedback);
  const [searchLabel, search] = input("Search dossiers", "dossier-search", { type: "search", placeholder: "Domain or legal name" });
  const listing = div("listing", loading("Loading dossiers…"));
  root.append(hero, el("section", { class: "list-section", "aria-labelledby": "your-dossiers" },
    div("section-top", el("h2", { id: "your-dossiers" }, "Dossiers"), div("list-search", searchLabel, search)), listing));

  writeAction({
    trigger: start, submit: form, feedback: writeFeedback, name: "research", endpoint: "/dossiers",
    body: () => ({ domain: domain.value }), inputControl: domain,
    completed: (result) => window.location.assign(domainPath(result.domain)),
  });

  let sequence = 0;
  let timer;
  async function read() {
    const thisRead = ++sequence;
    try {
      const dossiers = await dossierList(search.value);
      if (thisRead !== sequence) return;
      if (!dossiers.length) {
        listing.replaceChildren(empty(search.value ? "No matching dossiers" : "No dossiers yet",
          search.value ? "Try another domain or company name." : "Research a company to create your first dossier.", "empty-dossiers"));
        return;
      }
      const rows = dossiers.map((item) => link([
        div("dossier-row-name", el("strong", {}, item.legal_name || item.domain), item.legal_name ? el("span", {}, item.domain) : null),
        stateChip(item.state),
        el("span", { class: "chevron", "aria-hidden": "true" }, "↗"),
      ], domainPath(item.domain), "dossier-row", { ...test("dossier-item-" + item.domain), "data-state": item.state }));
      listing.replaceChildren(el("div", { class: "surface dossier-list", ...test("dossier-list") }, rows));
    } catch (error) {
      if (thisRead === sequence && !handleSession(error)) listing.replaceChildren(message("Couldn't load dossiers. Try the search again.", "bad"));
    }
  }
  search.addEventListener("input", () => {
    sequence += 1;
    window.clearTimeout(timer);
    timer = window.setTimeout(read, 160);
  });
  read();
}

function citationLink(url) {
  try {
    const address = new URL(url);
    if (address.protocol === "https:" || address.protocol === "http:") {
      return link(address.hostname, url, "source-link", { target: "_blank", rel: "noopener noreferrer" });
    }
  } catch { /* A malformed imported source stays readable as text. */ }
  return el("span", { class: "source-link" }, url);
}

function quote(citation, attrs) {
  return el("div", { class: "citation", ...attrs },
    el("blockquote", {}, el("q", {}, citation.excerpt)),
    div("source-meta", citationLink(citation.url), el("span", { class: "provider" }, citation.provider)));
}

function dossierFields(data) {
  const cards = FIELDS.map(([name, label]) => {
    const field = data.fields[name];
    const marker = field.status === "contested" ? test("field-contested-" + name) : {};
    return el("article", { class: "field-card surface", ...test("field-" + name), "data-status": field.status },
      div("card-head", el("h3", {}, label), stateChip(field.status, marker)),
      field.value === null ? el("p", { class: "unknown-value" }, "Unknown")
        : el("p", { class: "field-value", ...test("field-value-" + name), "data-value": String(field.value) }, fieldValue(name, field.value)),
      el("div", { class: "citations", ...test("field-citations-" + name) },
        field.citations.map((citation, index) => quote(citation, { ...test("citation-" + name + "-" + (index + 1)), "data-provider": citation.provider }))),
      field.citations.length ? null : el("p", { class: "empty-source" }, "No supporting source yet."));
  });
  return el("section", { class: "fields", "aria-label": "Dossier fields" }, cards);
}

function executivePanel(field) {
  if (!field) return null;
  const people = new Map((field.value || []).map((member) => [member.title, member.name]));
  return el("section", { class: "executive-panel surface", "aria-label": "Executives" },
    div("card-head", el("h2", {}, "Executives"), stateChip(field.status)),
    people.size ? div("executive-grid", EXECUTIVES.filter(([role]) => people.has(role)).map(([role, label]) =>
      div("executive-member", el("h3", {}, label), el("p", { class: "field-value" }, people.get(role)),
        field.candidates.filter((candidate) => candidate.title === role && candidate.value === people.get(role))
          .map((candidate) => quote(candidate, {})))))
      : el("p", { class: "empty-source" }, "No supporting executive sources yet."));
}

function investorPanel(field) {
  if (!field) return null;
  return el("section", { class: "executive-panel surface", "aria-label": "Investors" },
    div("card-head", el("h2", {}, "Investors"), stateChip(field.status)),
    field.value ? div("executive-grid", field.value.map((name) => div("executive-member",
      el("h3", {}, name), field.candidates.filter((candidate) => candidate.selected && candidate.value === name)
        .map((candidate) => quote(candidate, {})))))
      : el("p", { class: "empty-source" }, "No investors meet the source requirements yet."));
}

function detailScreen(domainRoute) {
  const refresh = button("Refresh dossier", "primary", test("dossier-refresh"));
  const reload = button("Reload", "secondary", test("dossier-reload"));
  refresh.disabled = true;
  const title = div("title-block", el("h1", {}, "Dossier"));
  const meta = div("detail-meta");
  const content = div("detail-content", loading("Loading dossier…"));
  const writes = div("feedback");
  const reads = div("feedback");
  const evidence = link("View evidence", domainRoute + "/evidence", "secondary control", test("dossier-evidence-link"));
  evidence.hidden = true;
  root.append(div("breadcrumb", link("All dossiers", "/", "text-link")),
    el("section", { class: "detail-hero surface" }, div("detail-top", title, div("detail-actions", refresh, reload, evidence)), meta, writes, reads),
    content);

  let poll;
  let received = 0;
  let requested = 0;
  function polling(active) {
    if (active && !poll) poll = window.setInterval(read, 1000);
    if (!active && poll) {
      window.clearInterval(poll);
      poll = undefined;
    }
  }

  async function read() {
    const sequence = ++requested;
    try {
      const data = await api(domainRoute);
      if (sequence < received) return;
      received = sequence;
      title.replaceChildren(el("h1", test("dossier-domain"), data.domain));
      if (data.fields.legal_name.value) title.append(el("p", {}, data.fields.legal_name.value));
      meta.replaceChildren(
        stateChip(data.state, test("dossier-state")),
        el("span", { class: "metric", ...test("dossier-spent"), "data-units": String(data.spent_units) }, number.format(data.spent_units), " units"),
        data.researched_at ? el("span", { class: "metric", ...test("dossier-researched-at"), title: data.researched_at }, "Researched " + date(data.researched_at)) : null,
      );
      refresh.disabled = false;
      evidence.hidden = false;
      evidence.href = domainPath(data.domain) + "/evidence";
      reads.replaceChildren();
      const notice = data.state === "building" ? message("Research is running. Previously verified fields stay visible.", "loading")
        : data.state === "failed" ? message("The latest research attempt failed. You can refresh to try again.", "bad") : null;
      content.replaceChildren(...[notice, dossierFields(data), executivePanel(data.fields.executives), investorPanel(data.fields.investors)].filter(Boolean));
      polling(data.state === "building");
    } catch (error) {
      if (sequence < received || handleSession(error)) return;
      received = sequence;
      if (error instanceof Refused && error.status === 404) {
        content.replaceChildren(empty("Dossier not found", "Start research from the dossier list.", "dossier-not-found"));
        meta.replaceChildren();
        refresh.disabled = true;
        evidence.hidden = true;
        polling(false);
      } else {
        reads.replaceChildren(message("Couldn't read the dossier. Try reloading it.", "bad"));
      }
    }
  }

  reload.addEventListener("click", read);
  writeAction({
    trigger: refresh, submit: refresh, feedback: writes, name: "refresh", endpoint: domainRoute + "/refresh",
    body: () => undefined,
    completed: () => {
      writes.replaceChildren(message("Refresh confirmed.", "success"));
      read();
    },
  });
  read();
}

function candidateCard(name, candidate, index, withSelector = true) {
  const kind = KINDS[candidate.kind] || "Source kind unavailable";
  const attrs = {
    ...(withSelector ? test("candidate-" + name + "-" + (index + 1)) : {}),
    "data-value": String(candidate.value),
    "data-provider": candidate.provider,
    "data-kind": candidate.kind || "",
    "data-url": candidate.url,
    "data-published-at": candidate.published_at || "",
    "data-selected": String(candidate.selected),
  };
  return el("article", { class: "candidate" + (candidate.selected ? " selected" : ""), ...attrs },
    div("candidate-top", el("strong", {}, fieldValue(name, candidate.value)), candidate.selected ? el("span", { class: "selected-label" }, "Selected") : null),
    quote(candidate, {}),
    div("source-dates", el("span", {}, kind),
      el("span", {}, candidate.published_at ? "Published " + date(candidate.published_at) : "Publication date unavailable"),
      el("span", {}, "Retrieved " + date(candidate.retrieved_at)),
      candidate.origin ? el("span", {}, "Origin " + candidate.origin) : null));
}

async function evidenceScreen(domainRoute) {
  const backlink = link("Back to dossier", domainRoute, "text-link");
  const heading = titleBlock("Evidence", "Sources ranked by authority, publication time and URL.");
  const content = div("evidence-content", loading("Loading evidence…"));
  root.append(div("breadcrumb", backlink), heading, content);
  try {
    const data = await api(domainRoute);
    heading.replaceChildren(el("h1", {}, "Evidence"), el("p", {}, data.domain));
    backlink.href = domainPath(data.domain);
    const groups = FIELDS.map(([name, label]) => {
      const candidates = data.fields[name].candidates;
      return el("section", { class: "evidence-section surface", ...test("evidence-" + name) },
        el("h2", {}, label), candidates.length ? candidates.map((item, index) => candidateCard(name, item, index))
          : el("p", { class: "empty-source", ...test("evidence-empty-" + name) }, "No supporting candidates."));
    });
    const leadership = data.fields.executives;
    if (leadership) {
      const roles = EXECUTIVES.map(([title, label]) => {
        const options = leadership.candidates.filter((candidate) => candidate.title === title);
        return options.length ? div("executive-evidence-group", el("h3", {}, label),
          options.map((candidate, index) => candidateCard(title, candidate, index, false))) : null;
      }).filter(Boolean);
      groups.push(el("section", { class: "evidence-section surface" }, el("h2", {}, "Executives"),
        roles.length ? roles : el("p", { class: "empty-source" }, "No supporting executive candidates.")));
    }
    const investors = data.fields.investors;
    if (investors) {
      groups.push(el("section", { class: "evidence-section surface" }, el("h2", {}, "Investors"),
        investors.candidates.length
          ? investors.candidates.map((candidate, index) => candidateCard("investors", candidate, index, false))
          : el("p", { class: "empty-source" }, "No investor candidates.")));
    }
    content.replaceChildren(...groups);
  } catch (error) {
    if (!handleSession(error)) content.replaceChildren(message(error instanceof Refused ? error.message : "Couldn't load evidence.", "bad"));
  }
}

async function contestedScreen() {
  const content = div("contested-content", loading("Checking dossiers for competing values…"));
  root.append(titleBlock("Contested fields", "Compare the values sources disagree on across all dossiers."), content);
  try {
    const dossiers = await dossierList("");
    const items = [];
    for (let index = 0; index < dossiers.length; index += 12) {
      const details = await Promise.all(dossiers.slice(index, index + 12).map((item) => api(domainPath(item.domain))));
      for (const item of details) {
        for (const [field, label] of FIELDS) {
          const data = item.fields[field];
          if (data.status !== "contested") continue;
          const values = [...new Set(data.candidates.map((candidate) => candidate.value))];
          items.push(link([
            div("contested-name", el("strong", {}, label), el("span", {}, item.domain)),
            div("competing-values", values.map((value) => el("span", { class: value === data.value ? "is-selected" : "" }, fieldValue(field, value)))),
            el("span", { class: "chevron", "aria-hidden": "true" }, "↗"),
          ], domainPath(item.domain) + "/evidence", "contested-row", {
            ...test("contested-item-" + item.domain + "-" + field), "data-value": String(data.value),
          }));
        }
      }
    }
    content.replaceChildren(items.length
      ? el("div", { class: "surface contested-list", ...test("contested-list") }, items)
      : empty("No contested fields", "Dossiers with competing source values will appear here.", "empty-contested"));
  } catch (error) {
    if (!handleSession(error)) content.replaceChildren(message("Couldn't load contested fields. Reload to try again.", "bad"));
  }
}

function start() {
  if (path !== "/login" && path !== "/signup" && !session) {
    window.location.replace(loginPath());
    return;
  }
  header();
  if (path === "/login" || path === "/signup") {
    authScreen(path === "/signup");
  } else if (path === "/") {
    listScreen();
  } else if (path === "/contested") {
    contestedScreen();
  } else if (path.endsWith("/evidence")) {
    evidenceScreen(path.slice(0, -"/evidence".length));
  } else {
    detailScreen(path);
  }
}

start();

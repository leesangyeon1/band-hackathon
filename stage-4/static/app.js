const FIELDS = [
  ['legal_name', 'Legal name'], ['hq_city', 'Headquarters'], ['ceo', 'CEO'],
  ['founded_year', 'Founded'], ['headcount_range', 'Headcount'], ['funding_total', 'Total funding'],
];
const PAGE_KIND = {own: 'Company website', filing: 'Registry filing', news: 'News report', aggregator: 'Aggregator'};
const PROVIDER = {nimble: 'Nimble', tavily: 'Tavily', kernel: 'Kernel', browserbase: 'Browserbase'};
const SESSION_KEY = 'dossier.session.v1';
const main = document.querySelector('#main');
const {screen, domain} = document.body.dataset;
const currency = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD', maximumFractionDigits: 0});
const numbers = new Intl.NumberFormat('en-US');
const times = new Intl.DateTimeFormat('en-US', {dateStyle: 'medium', timeStyle: 'short', timeZone: 'UTC'});
let session = readSession();

function el(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attributes)) {
    if (value !== null && value !== undefined) node.setAttribute(key, String(value));
  }
  for (const child of children.flat()) {
    if (child !== null && child !== undefined) node.append(child);
  }
  return node;
}

function test(tag, id, attributes = {}, ...children) {
  return el(tag, {'data-testid': id, ...attributes}, ...children);
}

function pathFor(value) {
  return '/dossiers/' + encodeURIComponent(value);
}

function identityKey() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');
}

function readSession() {
  try {
    const data = JSON.parse(localStorage.getItem(SESSION_KEY));
    return typeof data?.token === 'string' && typeof data?.display_name === 'string' ? data : null;
  } catch {
    return null;
  }
}

function signOut() {
  localStorage.removeItem(SESSION_KEY);
  location.assign('/login');
}

class Refusal extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

async function api(path, {method = 'GET', body, key} = {}) {
  const headers = {Accept: 'application/json'};
  if (session) headers.Authorization = 'Bearer ' + session.token;
  if (key) headers['Idempotency-Key'] = key;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const response = await fetch(path, {
    method, headers, cache: 'no-store',
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const result = await response.json();
  if (!response.ok) {
    if (response.status >= 400 && response.status < 500 && result?.error?.message) {
      throw new Refusal(response.status, result.error.message);
    }
    throw new Error('The service response could not be confirmed.');
  }
  return result;
}

function button(id, label, primary = false, type = 'button') {
  return test('button', id, {type, class: 'button' + (primary ? ' button-primary' : '')}, label);
}

function link(label, url, primary = false) {
  return el('a', {href: url, class: 'button' + (primary ? ' button-primary' : '')}, label);
}

function badge(state, id = null, label = state) {
  return test('span', id, {class: 'badge ' + state}, label);
}

function heading(title, subtitle = null) {
  return el('div', {class: 'page-heading'}, el('h1', {}, title), subtitle && el('p', {}, subtitle));
}

function timeLabel(value) {
  return value ? times.format(new Date(value)) + ' UTC' : 'Date unavailable';
}

function format(field, value) {
  if (field === 'funding_total') return currency.format(value);
  if (field === 'headcount_range') {
    return value.split('-').map(unit => numbers.format(Number(unit.replace('+', ''))) +
      (unit.endsWith('+') ? '+' : '')).join('–');
  }
  return String(value);
}

function loading(message) {
  return el('p', {class: 'loading', role: 'status'}, message);
}

function notice(type, message, id = null) {
  return test('p', id, {class: 'notice ' + type, role: type === 'error' ? 'alert' : 'status'}, message);
}

function empty(id, message) {
  return test('p', id, {class: 'empty'}, message);
}

function showReadError(slot, error, retry) {
  if (error instanceof Refusal && error.status === 401) {
    signOut();
    return;
  }
  const again = button(null, 'Try again');
  again.addEventListener('click', retry);
  slot.replaceChildren(notice('error', error instanceof Refusal ? error.message :
    'The data could not be loaded.'), again);
}

function header() {
  const nav = document.querySelector('#primary-nav');
  const area = document.querySelector('#account');
  nav.append(
    el('a', {href: '/', 'aria-current': screen === 'home' ? 'page' : null}, 'Dossiers'),
    el('a', {href: '/contested', 'aria-current': screen === 'contested' ? 'page' : null}, 'Contested fields'),
  );
  if (session) {
    const logout = button('logout-button', 'Sign out');
    logout.addEventListener('click', signOut);
    area.append(test('span', 'current-user', {class: 'account-name'}, session.display_name), logout);
  } else {
    area.append(el('a', {href: '/login'}, 'Sign in'), link('Sign up', '/signup'));
  }
}

function fieldInput(id, label, attrs = {}) {
  return el('div', {class: 'field-input'}, el('label', {for: id}, label),
    test('input', id, {id, ...attrs}));
}

function showAuth(signup) {
  document.title = 'Dossier · ' + (signup ? 'Sign up' : 'Sign in');
  const prefix = signup ? 'signup' : 'login';
  const email = fieldInput(prefix + '-email', 'Email', {type: 'email', autocomplete: 'email'});
  const password = fieldInput(prefix + '-password', 'Password', {
    type: 'password', autocomplete: signup ? 'new-password' : 'current-password',
  });
  const name = signup ? fieldInput('signup-display-name', 'Display name', {autocomplete: 'name'}) : null;
  const submit = button(prefix + '-submit', signup ? 'Create account' : 'Sign in', true, 'submit');
  const status = el('div');
  const form = el('form', {novalidate: '', class: 'stack'}, name, email, password, submit, status);
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (submit.disabled) return;
    submit.disabled = true;
    status.replaceChildren(loading(signup ? 'Creating account…' : 'Signing in…'));
    const body = {email: email.querySelector('input').value,
      password: password.querySelector('input').value};
    if (signup) body.display_name = name.querySelector('input').value;
    try {
      session = await api('/auth/' + prefix, {method: 'POST', body});
      localStorage.setItem(SESSION_KEY, JSON.stringify(session));
      location.assign('/');
    } catch (error) {
      status.replaceChildren(notice('error', error instanceof Refusal ? error.message :
        'The service could not confirm your request. Try again.', 'auth-error'));
    } finally {
      submit.disabled = false;
    }
  });
  main.replaceChildren(el('section', {class: 'panel auth-card'},
    heading(signup ? 'Create an account' : 'Sign in', signup ? 'Access the shared company dossiers.' : 'Open the shared company dossiers.'),
    form, el('p', {class: 'inline-note'},
      signup ? 'Already have an account? ' : 'New to Dossier? ',
      el('a', {href: signup ? '/login' : '/signup'}, signup ? 'Sign in' : 'Sign up'))));
}

async function allDossiers(query = '') {
  const rows = [];
  let hasMore = true;
  while (hasMore) {
    const params = new URLSearchParams({q: query, limit: '200', offset: String(rows.length)});
    const page = await api('/dossiers?' + params);
    rows.push(...page.dossiers);
    hasMore = page.has_more;
  }
  return rows;
}

function bindWrite({id, endpoint, trigger, status, body, input, done}) {
  let pending = null;
  return async event => {
    event.preventDefault();
    if (trigger.disabled || trigger.dataset.sending) return;
    const action = pending || {key: identityKey(), body: body?.()};
    pending = action;
    trigger.disabled = true;
    trigger.dataset.sending = 'true';
    if (input) {
      input.value = action.body.domain;
      input.readOnly = true;
    }
    status.replaceChildren(loading('Sending request…'));
    try {
      const result = await api(endpoint, {method: 'POST', ...action});
      pending = null;
      trigger.textContent = id === 'research' ? 'Research' : 'Refresh';
      status.replaceChildren();
      done(result);
    } catch (error) {
      if (error instanceof Refusal) {
        pending = null;
        trigger.textContent = id === 'research' ? 'Research' : 'Refresh';
        status.replaceChildren(notice('error', error.message, id + '-error'));
      } else {
        trigger.textContent = id === 'research' ? 'Retry research' : 'Retry refresh';
        const message = input ? 'The outcome for ' + action.body.domain.trim() + ' is unknown.' :
          'The refresh outcome is unknown.';
        status.replaceChildren(notice('uncertain',
          message + ' Retry to recover the same request.', id + '-uncertain'));
      }
    } finally {
      delete trigger.dataset.sending;
      trigger.disabled = false;
      if (input) input.readOnly = false;
    }
  };
}

function showHome() {
  document.title = 'Dossier · Company dossiers';
  if (!session) {
    main.replaceChildren(el('section', {class: 'hero'},
      el('div', {}, el('h1', {}, 'Company dossiers'),
        el('p', {}, 'Research companies by domain and trace profile details to their sources.')),
      el('div', {class: 'actions'}, link('Sign up', '/signup', true), link('Sign in', '/login'))));
    return;
  }
  const input = test('input', 'research-domain', {id: 'research-domain', inputmode: 'url',
    autocomplete: 'off', placeholder: 'example.com'});
  const submit = button('research-submit', 'Research', true, 'submit');
  const status = el('div');
  const form = el('form', {class: 'entry stack', novalidate: ''}, el('label', {for: input.id}, 'Company domain'),
    el('div', {class: 'entry-controls'}, input, submit), status);
  form.addEventListener('submit', bindWrite({id: 'research', endpoint: '/dossiers', trigger: submit,
    status, input, body: () => ({domain: input.value}), done: result => location.assign(pathFor(result.domain))}));

  const filter = fieldInput('dossier-search', 'Search dossiers', {type: 'search', placeholder: 'Domain or company name'});
  filter.classList.add('filter');
  const slot = el('div', {}, loading('Loading dossiers…'));
  const filterInput = filter.querySelector('input');
  let sequence = 0;
  let debounce;
  async function read(query = filterInput.value, readId = ++sequence) {
    try {
      const rows = await allDossiers(query);
      if (readId !== sequence) return;
      if (!rows.length) {
        slot.replaceChildren(empty('empty-dossiers', query ? 'No dossiers match this search.' :
          'No dossiers yet. Research a company to get started.'));
        return;
      }
      const entries = rows.map(row => test('a', 'dossier-item-' + row.domain, {class: 'dossier-row',
        href: pathFor(row.domain), 'data-state': row.state},
      el('span', {}, el('strong', {}, row.domain),
        row.legal_name && el('span', {class: 'secondary'}, row.legal_name)), badge(row.state)));
      slot.replaceChildren(test('div', 'dossier-list', {class: 'dossier-list'}, entries));
    } catch (error) {
      if (readId === sequence) showReadError(slot, error, () => read());
    }
  }
  filterInput.addEventListener('input', () => {
    clearTimeout(debounce);
    const readId = ++sequence;
    debounce = setTimeout(() => read(filterInput.value, readId), 150);
  });
  main.replaceChildren(el('section', {class: 'hero'},
    el('div', {}, el('h1', {}, 'Company dossiers'),
      el('p', {}, 'Research a company by domain, then review the sources behind its profile.')), form),
  el('section', {class: 'panel'},
    el('div', {class: 'section-heading'}, el('h2', {}, 'Dossier library'), filter), slot));
  read();
}

function sourceLink(url) {
  try {
    const parsed = new URL(url);
    if (parsed.protocol === 'https:' || parsed.protocol === 'http:') {
      return el('a', {href: url, target: '_blank', rel: 'noopener noreferrer'}, parsed.hostname + parsed.pathname);
    }
  } catch {
    // A snapshot URL is data. Only HTTP(S) links can navigate from the UI.
  }
  return el('span', {}, url);
}

function quote(citation, id, candidate = {}) {
  const metadata = [PROVIDER[citation.provider] || citation.provider];
  if (candidate.origin) metadata.push('Origin ' + candidate.origin);
  if (candidate.kind) metadata.push(PAGE_KIND[candidate.kind]);
  if (candidate.published_at) metadata.push(timeLabel(candidate.published_at));
  return test('div', id, {class: 'quote', 'data-provider': citation.provider},
    el('blockquote', {}, '“' + citation.excerpt + '”'),
    el('div', {class: 'meta'}, sourceLink(citation.url), el('span', {}, metadata.join(' · '))));
}

function renderFields(fields) {
  const articles = FIELDS.map(([name, label]) => {
    const field = fields[name];
    const status = field.status;
    const citations = field.citations.map((citation, index) => quote(citation,
      'citation-' + name + '-' + (index + 1),
      field.candidates.find(candidate => candidate.url === citation.url &&
        candidate.provider === citation.provider && candidate.excerpt === citation.excerpt)));
    return test('article', 'field-' + name, {class: 'panel', 'data-status': status},
      el('div', {class: 'field-heading'}, el('h2', {}, label),
        badge(status, status === 'contested' ? 'field-contested-' + name : null)),
      field.value === null ? el('p', {class: 'field-unknown'}, 'No supported value') :
        test('p', 'field-value-' + name, {class: 'field-value', 'data-value': field.value}, format(name, field.value)),
      test('div', 'field-citations-' + name, {class: 'citations'}, citations));
  });
  const executives = fields.executives;
  if (executives) {
    const members = (executives.value || []).map(member =>
      el('li', {}, el('strong', {}, member.title.toUpperCase()), ' · ' + member.name));
    articles.push(el('article', {class: 'panel'},
      el('div', {class: 'field-heading'}, el('h2', {}, 'Executives'), badge(executives.status)),
      members.length ? el('ul', {class: 'executive-members'}, members) :
        el('p', {class: 'field-unknown'}, 'No supported executives'),
      el('div', {class: 'citations'}, executives.citations.map(citation => quote(citation, null)))));
  }
  const investors = fields.investors;
  if (investors) {
    const members = (investors.value || []).map(name => el('li', {}, name));
    articles.push(el('article', {class: 'panel'},
      el('div', {class: 'field-heading'}, el('h2', {}, 'Investors'), badge(investors.status)),
      members.length ? el('ul', {class: 'executive-members'}, members) :
        el('p', {class: 'field-unknown'}, 'No qualifying investors'),
      el('div', {class: 'citations'}, investors.citations.map(citation =>
        quote(citation, null, investors.candidates.find(candidate => candidate.url === citation.url &&
          candidate.provider === citation.provider && candidate.excerpt === citation.excerpt))))));
  }
  return articles;
}

function showDossier() {
  document.title = 'Dossier · ' + domain;
  const path = pathFor(domain);
  const metadata = el('div', {class: 'meta', 'aria-live': 'polite'});
  const refresh = button('dossier-refresh', 'Refresh', true);
  refresh.disabled = true;
  const reload = button('dossier-reload', 'Reload');
  const status = el('div');
  const contents = el('div', {}, loading('Loading dossier…'));
  const evidence = test('a', 'dossier-evidence-link', {class: 'button', href: path + '/evidence'}, 'View evidence');
  const back = el('div', {class: 'breadcrumb'}, el('a', {href: '/'}, 'Dossiers'), el('span', {'aria-hidden': 'true'}, '›'));
  main.replaceChildren(el('header', {class: 'page-heading'},
    back, el('div', {class: 'split-heading'},
      el('div', {class: 'heading-main'}, test('h1', 'dossier-domain', {}, domain), metadata),
      el('div', {class: 'actions'}, refresh, reload, evidence)), status), contents);

  let issued = 0;
  let rendered = 0;
  let polling = null;
  let fieldsVersion = null;

  function follow(state) {
    if (state === 'building' && polling === null) polling = setInterval(read, 1500);
    if (state !== 'building' && polling !== null) {
      clearInterval(polling);
      polling = null;
    }
  }

  async function read() {
    const id = ++issued;
    try {
      const dossier = await api(path);
      if (id < rendered) return;
      rendered = id;
      if (!refresh.dataset.sending) refresh.disabled = false;
      metadata.replaceChildren(badge(dossier.state, 'dossier-state'),
        test('span', 'dossier-spent', {'data-units': dossier.spent_units}, numbers.format(dossier.spent_units) + ' units'));
      if (dossier.researched_at) metadata.append(test('time', 'dossier-researched-at',
        {datetime: dossier.researched_at}, 'Researched ' + timeLabel(dossier.researched_at)));
      const version = JSON.stringify(dossier.fields);
      if (fieldsVersion !== version) {
        contents.replaceChildren(el('div', {class: 'field-grid'}, renderFields(dossier.fields)));
        fieldsVersion = version;
      }
      follow(dossier.state);
    } catch (error) {
      if (id < rendered) return;
      rendered = id;
      fieldsVersion = null;
      if (error instanceof Refusal && error.status === 404) {
        follow(null);
        refresh.disabled = true;
        metadata.replaceChildren();
        contents.replaceChildren(empty('dossier-not-found', 'No dossier exists for this domain.'));
      } else {
        showReadError(contents, error, read);
      }
    }
  }

  reload.addEventListener('click', read);
  refresh.addEventListener('click', bindWrite({id: 'refresh', endpoint: path + '/refresh',
    trigger: refresh, status, done: result => {
      status.replaceChildren(notice('success', 'Refresh request confirmed.'));
      follow(result.state);
      read();
    }}));
  read();
}

function showEvidence() {
  document.title = 'Dossier · Evidence for ' + domain;
  const slot = el('div', {}, loading('Loading evidence…'));
  const back = el('div', {class: 'breadcrumb'}, el('a', {href: pathFor(domain)}, domain), el('span', {'aria-hidden': 'true'}, '›'));
  main.replaceChildren(back, heading('Evidence', 'Candidates appear in selection order, with supporting excerpts and source details.'), slot);

  async function read() {
    try {
      const dossier = await api(pathFor(domain));
      const sections = FIELDS.map(([field, label]) => {
        const candidates = dossier.fields[field].candidates;
        const rows = candidates.map((candidate, index) => test('article', 'candidate-' + field + '-' + (index + 1),
          {class: 'candidate' + (candidate.selected ? ' is-selected' : ''), 'data-value': candidate.value,
            'data-provider': candidate.provider, 'data-kind': candidate.kind ?? '',
            'data-url': candidate.url, 'data-published-at': candidate.published_at ?? '',
            'data-selected': candidate.selected},
          el('div', {class: 'field-heading'}, el('h3', {}, format(field, candidate.value)),
            badge(candidate.selected ? 'selected' : 'alternative', null, candidate.selected ? 'Selected' : 'Alternative')),
          el('div', {class: 'meta'}, PAGE_KIND[candidate.kind] || 'Kind unavailable',
            el('span', {}, candidate.published_at ? 'Published ' + timeLabel(candidate.published_at) : 'Publication date unavailable')),
          quote(candidate, null)));
        const section = test('div', 'evidence-' + field, {class: 'candidates'},
          rows.length ? rows : empty('evidence-empty-' + field, 'No supported candidates.'));
        return el('section', {class: 'panel'}, el('h2', {}, label), section);
      });
      if (dossier.fields.executives) {
        const rows = dossier.fields.executives.candidates.map(candidate => el('article',
          {class: 'candidate' + (candidate.selected ? ' is-selected' : '')},
          el('div', {class: 'field-heading'},
            el('h3', {}, candidate.title.toUpperCase() + ' · ' + candidate.value),
            badge(candidate.selected ? 'selected' : 'alternative', null, candidate.selected ? 'Selected' : 'Alternative')),
          quote(candidate, null, candidate)));
        sections.push(el('section', {class: 'panel'}, el('h2', {}, 'Executives'),
          el('div', {class: 'candidates'}, rows.length ? rows : empty(null, 'No supported candidates.'))));
      }
      if (dossier.fields.investors) {
        const rows = dossier.fields.investors.candidates.map(candidate => el('article',
          {class: 'candidate' + (candidate.selected ? ' is-selected' : '')},
          el('div', {class: 'field-heading'}, el('h3', {}, candidate.value),
            badge(candidate.selected ? 'selected' : 'alternative', null,
              candidate.selected ? 'Member' : 'Unconfirmed')),
          quote(candidate, null, candidate)));
        sections.push(el('section', {class: 'panel'}, el('h2', {}, 'Investors'),
          el('div', {class: 'candidates'}, rows.length ? rows : empty(null, 'No supported candidates.'))));
      }
      slot.replaceChildren(el('div', {class: 'evidence-groups'}, sections));
    } catch (error) {
      if (error instanceof Refusal && error.status === 404) {
        slot.replaceChildren(empty('dossier-not-found', 'No dossier exists for this domain.'));
      } else {
        showReadError(slot, error, read);
      }
    }
  }
  read();
}

function showContested() {
  document.title = 'Dossier · Contested fields';
  const slot = el('div', {class: 'panel'}, loading('Loading contested fields…'));
  main.replaceChildren(heading('Contested fields', 'Compare the values supported by different sources.'), slot);

  async function read() {
    try {
      const rows = await allDossiers();
      const items = [];
      for (let index = 0; index < rows.length; index += 8) {
        const batch = await Promise.all(rows.slice(index, index + 8).map(async row => {
          try {
            return await api(pathFor(row.domain));
          } catch (error) {
            if (error instanceof Refusal && error.status === 404) return null;
            throw error;
          }
        }));
        for (const dossier of batch.filter(Boolean)) {
          for (const [field, label] of FIELDS) {
            const current = dossier.fields[field];
            if (current.status !== 'contested') continue;
            const values = [...new Set(current.candidates.map(candidate => candidate.value))];
            items.push(test('a', 'contested-item-' + dossier.domain + '-' + field,
              {href: pathFor(dossier.domain) + '/evidence', class: 'contested-row', 'data-value': current.value},
              el('strong', {}, dossier.domain + ' · ' + label),
              el('span', {class: 'contested-values'}, values.map(value => format(field, value)).join(' · '))));
          }
        }
      }
      slot.replaceChildren(items.length ? test('div', 'contested-list', {}, items) :
        empty('empty-contested', 'No contested fields to review.'));
    } catch (error) {
      showReadError(slot, error, read);
    }
  }
  read();
}

header();
if (screen === 'signup' || screen === 'login') showAuth(screen === 'signup');
else if (screen === 'home') showHome();
else if (!session) location.replace('/login');
else if (screen === 'dossier') showDossier();
else if (screen === 'evidence') showEvidence();
else if (screen === 'contested') showContested();

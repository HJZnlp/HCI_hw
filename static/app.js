import { el, button, evidenceCard, ruleCard, listText, displayText } from './records.js';

const $ = id => document.getElementById(id);
const draft = $('draft');
const reviewer = $('reviewer');
const review = $('result-content');
const state = {
  token: '', health: null, profiles: [], demos: [], details: new Map(), version: 0,
  selection: null, pending: null, suggestion: null, undo: null, view: 'changes', libraryTab: 'rules', feedback: null
};
const demos = {
  operational_constraint: ['A parameter lower bound', 'Turn a parameter into a condition the reader can apply.'],
  aggregation_operand: ['An averaged measurement', 'Clarify what is averaged and compared.'],
  missing_context: ['A missing definition', 'See how a reviewer handles a parameter with no definition.'],
  already_clear: ['A clear evaluation statement', 'Check a sentence that may already read well.'],
  unicode_offsets: ['A selection after an emoji', 'Revise a constraint using its surrounding context.']
};
function deskStatus() {
  if (!state.health.ready) return ['attention', 'Polishing is unavailable'];
  if (state.pending) return ['working', 'Polishing with ' + currentProfile().display_name + '…'];
  if (state.suggestion) {
    const {request, envelope} = state.suggestion;
    if (!snapshotMatches(request)) return ['attention', 'Suggestion out of date. Polish again.'];
    if (envelope.result.status === 'needs_context') return ['attention', 'More context needed'];
    if (envelope.result.status === 'revised' && !envelope.integrity.allow_accept) {
      return ['attention', 'Check the flagged changes'];
    }
    if (state.feedback) return state.feedback;
    return envelope.result.status === 'no_change'
      ? ['success', 'No changes suggested']
      : ['success', 'Suggestion ready to review'];
  }
  if (state.feedback) return state.feedback;
  if (state.selection) return ['neutral', 'Ready to polish with ' + currentProfile().display_name];
  return ['neutral', draft.value.trim() ? 'Select a passage to polish' : 'Ready to write'];
}

function syncStatus() {
  if (!state.health) return;
  const [tone, message] = deskStatus();
  const status = $('status');
  if (status.dataset.tone !== tone) status.dataset.tone = tone;
  // A selection can fire several events. Announce each distinct state once.
  const label = $('status-message');
  if (label.textContent !== message) label.textContent = message;
}

function announce(message, tone = 'neutral') {
  state.feedback = [tone, message];
  syncStatus();
}
function currentProfile() { return state.profiles.find(p => p.profile_id === reviewer.value); }

async function api(path, options = {}) {
  const response = await fetch('/api/' + path, {
    cache: 'no-store', credentials: 'omit', ...options,
    headers: { Authorization: 'Bearer ' + state.token, ...options.headers }
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const error = new Error(data.message || 'The workspace could not complete this request. Try again.');
    error.status = response.status;
    throw error;
  }
  return response.status === 204 ? null : response.json();
}
function loadDetail(id) {
  if (!state.details.has(id)) {
    state.details.set(id, api('profiles/' + encodeURIComponent(id)).catch(error => {
      state.details.delete(id);
      throw error;
    }));
  }
  return state.details.get(id);
}
function showProvider(health) {
  const labels = { live: 'Live (OpenAI API)', mock: 'Mock', replay: 'Replay' };
  $('provider-text').textContent = labels[health.mode] || 'Unavailable';
  $('provider').dataset.mode = health.mode;
  $('data-flow').textContent = health.mode === 'mock'
    ? 'Mock suggestions run locally with synthetic demo cases. Historical evidence stays in this workspace.'
    : health.historical_excerpts_included
      ? 'This selection, nearby context, applicable rules and eligible authorized excerpts may be sent for a suggestion.'
      : 'Live suggestions send the selection, nearby context and applicable rules. Historical excerpts stay local.';
}
$('access-form').addEventListener('submit', async event => {
  event.preventDefault();
  if ($('unlock').disabled) return;
  $('unlock').disabled = true;
  $('auth-error').hidden = true;
  state.token = $('token').value.trim();
  // Never forward a provider credential entered in the app-token field.
  if (state.token.startsWith('sk-')) {
    $('token').value = ''; state.token = '';
    $('auth-error').textContent = 'Use the workspace app token. Keep your API key on the server.';
    $('auth-error').hidden = false; $('unlock').disabled = false; return;
  }
  try {
    const health = await api('health');
    const [profiles, cases] = await Promise.all([api('profiles'), api('demo-cases')]);
    state.health = health; state.profiles = profiles.profiles; state.demos = cases.cases;
    for (const node of [reviewer, $('library-reviewer')]) {
      node.replaceChildren(...state.profiles.map(p => new Option(p.display_name, p.profile_id)));
    }
    $('demo-case').replaceChildren(...state.demos.map(c => new Option(demos[c.case_id]?.[0] || c.case_id, c.case_id)));
    $('token').value = ''; $('access-form').hidden = true;
    $('status-wrap').hidden = false;
    showProvider(health); sync(); draft.focus();
  } catch (error) {
    state.token = '';
    $('auth-error').textContent = error.status === 401 ? 'That app token was not accepted. Check the token and try again.' : error.message;
    $('auth-error').hidden = false;
  } finally { $('unlock').disabled = false; }
});

function captureSelection() {
  const start = draft.selectionStart, end = draft.selectionEnd;
  const text = draft.value.slice(start, end);
  const selection = start < end && text.trim() ? { start_utf16: start, end_utf16: end, text } : null;
  if (selection !== state.selection && !sameRange(selection, state.selection)) state.feedback = null;
  state.selection = selection;
  sync();
}
function sameRange(a, b) {
  return a && b && a.start_utf16 === b.start_utf16 && a.end_utf16 === b.end_utf16 && a.text === b.text;
}
function snapshotMatches(request) {
  return state.version === request.document_version && draft.value === request.document_text &&
    currentProfile()?.profile_id === request.profile_id && currentProfile()?.profile_version === request.profile_version &&
    sameRange(request.selection, state.selection) &&
    draft.value.slice(request.selection.start_utf16, request.selection.end_utf16) === request.selection.text;
}
function canPolish() {
  return Boolean(state.health?.ready && state.selection && currentProfile() && !state.pending);
}
function sync() {
  const s = state.selection;
  const count = draft.value.trim() ? draft.value.trim().split(/\s+/u).length : 0;
  $('word-count').textContent = count + (count === 1 ? ' word' : ' words');
  $('selection-preview').textContent = s?.text || 'Highlight a sentence or passage in your draft.';
  $('selection-preview').classList.toggle('placeholder', !s);
  $('selection-count').textContent = s ? Array.from(s.text).length + ' characters' : '';
  reviewer.disabled = !state.health || Boolean(state.pending);
  $('undo').disabled = !state.undo || state.version !== state.undo.version || draft.value !== state.undo.after;
  $('clear').disabled = !draft.value || Boolean(state.pending);
  $('copy-draft').disabled = !draft.value;
  $('open-demo').disabled = !state.demos.length || Boolean(state.pending);
  $('library-nav').disabled = !state.health;
  $('polish').disabled = !canPolish();
  if (state.suggestion) {
    const accept = $('accept');
    if (accept) accept.disabled = !snapshotMatches(state.suggestion.request) || !state.suggestion.envelope.integrity.allow_accept;
    const stale = $('stale');
    if (stale) stale.hidden = snapshotMatches(state.suggestion.request);
    if ($('rerun')) $('rerun').disabled = !canPolish();
  }
  syncStatus();
}
function edited() {
  state.version++;
  state.undo = null; state.selection = null; state.feedback = null;
  $('sample-label').hidden = true;
  captureSelection();
}
draft.addEventListener('input', edited);
for (const name of ['select', 'pointerup', 'keyup', 'selectionchange']) {
  draft.addEventListener(name, () => { if (document.activeElement === draft) captureSelection(); });
}
document.addEventListener('selectionchange', () => { if (document.activeElement === draft) captureSelection(); });
reviewer.addEventListener('change', () => {
  state.feedback = state.selection ? null : ['neutral', currentProfile().display_name + ' selected'];
  sync();
});
draft.addEventListener('keydown', event => {
  if (!event.isComposing && event.key === 'Enter' && (event.ctrlKey || event.metaKey) && canPolish()) {
    event.preventDefault(); polish();
  }
});

function emptyResult(title = 'Your next revision', body = 'Select a passage and choose a reviewer to see a suggested edit and its evidence.', mark = '¶') {
  $('result-reviewer').textContent = '';
  const box = el('div', 'empty-result');
  const icon = el('div', 'empty-icon', mark);
  icon.setAttribute('aria-hidden', 'true');
  box.append(icon, el('h3', '', title), el('p', '', body));
  review.replaceChildren(box);
}
function showPending(task) {
  $('result-reviewer').textContent = currentProfile().display_name;
  const box = el('div', 'empty-result');
  box.append(el('h3', '', 'Preparing a suggestion…'), el('p', '', 'You can keep editing while you wait.'),
    button('Cancel request', 'outlined', () => cancel(task), 'cancel-request'));
  review.replaceChildren(box);
}
async function cancel(task) {
  if (state.pending !== task) return;
  task.controller.abort();
  state.pending = null;
  state.suggestion = null;
  emptyResult('Request dismissed', 'The draft is unchanged. Select a passage to request another revision.');
  announce('Request canceled'); sync();
  // Best-effort cleanup. A late response can never modify the draft.
  try { await api('polish/' + encodeURIComponent(task.request.request_id) + '/cancel', {method:'POST'}); }
  catch { /* Closing the fetch also signals a disconnected client. */ }
}
async function polish() {
  if (!canPolish()) return;
  const profile = currentProfile();
  const request = {request_id: crypto.randomUUID(), profile_id: profile.profile_id, profile_version: profile.profile_version,
    document_version: state.version, document_text: draft.value, selection: {...state.selection}};
  const task = {request, controller: new AbortController()};
  state.pending = task; state.suggestion = null; state.feedback = null;
  sync(); showPending(task);
  try {
    const data = await api('polish', {method:'POST', signal:task.controller.signal,
      headers:{'Content-Type':'application/json'}, body:JSON.stringify(request)});
    if (state.pending !== task) return;
    if (data.request_id !== request.request_id || data.document_version !== request.document_version ||
        data.profile?.profile_id !== request.profile_id || data.profile?.profile_version !== request.profile_version ||
        data.original_text !== request.selection.text) throw new Error('The suggestion does not match the requested passage. Select the text and try again.');
    state.suggestion = {request, envelope:data}; state.view = 'changes';
    state.feedback = null; renderResult();
  } catch (error) {
    if (state.pending !== task) return;
    $('result-reviewer').textContent = profile.display_name;
    review.replaceChildren(el('h3', '', 'Suggestion unavailable'), el('p', 'error-message', error.message));
    announce('Couldn’t get a suggestion. Try again.', 'error');
  } finally {
    if (state.pending === task) { state.pending = null; sync(); }
  }
}
$('polish').addEventListener('click', polish);

function renderResult() {
  const {request, envelope} = state.suggestion;
  const result = envelope.result;
  $('result-reviewer').textContent = envelope.profile.display_name;
  review.replaceChildren();
  const stale = el('div', 'notice'); stale.id = 'stale';
  stale.append(el('p', '', 'This suggestion belongs to an earlier draft, selection or reviewer.'),
    button('Run again on current text', 'plain', polish, 'rerun')); review.append(stale);
  const orig = el('details', 'original'); orig.append(el('summary', '', 'Original selection'), el('p', 'reading-text', envelope.original_text)); review.append(orig);
  if (result.status === 'revised') {
    const row = el('div', 'label-row'); row.append(el('h3', '', 'Suggested revision'));
    const tabs = el('div', 'segments');
    const text = el('p', 'reading-text'); text.id = 'suggested-text';
    const draw = view => {
      state.view = view; text.replaceChildren();
      for (const b of tabs.children) b.setAttribute('aria-pressed', String(b.dataset.view === view));
      if (view === 'clean') { text.textContent = result.revised_text; return; }
      for (const segment of envelope.diff) {
        if (segment.op === 'equal') text.append(document.createTextNode(segment.text));
        else if (segment.op === 'insert' || segment.op === 'delete') text.append(el(segment.op === 'insert' ? 'ins' : 'del', '', segment.text));
      }
    };
    for (const [id, label] of [['changes','Changes'], ['clean','Clean text']]) {
      const tab = button(label, '', () => draw(id)); tab.dataset.view = id; tabs.append(tab);
    }
    row.append(tabs); review.append(row, text); draw(state.view);
    const actions = el('div', 'result-actions');
    actions.append(button('Accept', 'primary', accept, 'accept'), button('Copy', 'outlined', () => copyText(result.revised_text), 'copy-suggestion'),
      button('Reject', 'outlined reject', reject, 'reject')); review.append(actions);
  } else {
    review.append(el('h3','', result.status === 'needs_context' ? 'More context needed' : 'No change suggested'));
    listText(review, result.missing_information.map(displayText));
    review.append(button('Dismiss', 'plain', reject, 'reject'));
  }
  const warnings = [...new Set([...result.warnings, ...(envelope.integrity.warnings || [])])];
  if (result.status === 'revised' && !envelope.integrity.allow_accept && !warnings.length) warnings.push('The integrity check blocked acceptance.');
  for (const warning of warnings) review.append(el('p','notice',displayText(warning)));
  const why = el('div','why-section');
  why.append(el('h3','',result.status === 'revised' ? 'Why this suggestion?' : 'Reviewer guidance'));
  listText(why,result.explanation.map(displayText),'reason-list');
  for (const rule of envelope.rule_evidence) {
    if (result.applied_rule_ids.includes(rule.rule_id)) why.append(ruleCard(rule, request.profile_id, loadDetail, true));
  }
  review.append(why); sync();
}
function accept() {
  const item = state.suggestion;
  if (!item || !snapshotMatches(item.request) || !item.envelope.integrity.allow_accept || item.envelope.result.status !== 'revised') return;
  const sel = item.request.selection, before = draft.value, scrollTop = draft.scrollTop;
  draft.setRangeText(item.envelope.result.revised_text, sel.start_utf16, sel.end_utf16, 'end');
  state.version++; state.undo = {before, after:draft.value, version:state.version, selection:sel, scrollTop};
  state.selection = null; state.suggestion = null;
  draft.focus({preventScroll:true}); draft.scrollTop = scrollTop;
  emptyResult('Revision accepted', 'Your draft contains the suggested edit. Use Undo last change to restore the original.');
  announce('Revision accepted', 'success'); sync();
}
function reject() {
  const revised = state.suggestion?.envelope.result.status === 'revised';
  state.suggestion = null;
  announce(revised ? 'Suggestion rejected. Original wording kept.' : 'Review dismissed');
  emptyResult(); sync();
  ($('polish').disabled ? draft : $('polish')).focus();
}
$('undo').addEventListener('click', () => {
  const undo = state.undo;
  if (!undo || undo.version !== state.version || draft.value !== undo.after) return;
  draft.value = undo.before; state.undo = null; state.version++; state.suggestion = null;
  draft.focus({preventScroll:true}); draft.setSelectionRange(undo.selection.start_utf16, undo.selection.end_utf16);
  draft.scrollTop = undo.scrollTop; captureSelection(); emptyResult('Original passage restored', 'Your last accepted edit has been undone.');
  announce('Original wording restored', 'success');
});
async function copyText(text) {
  try { await navigator.clipboard.writeText(text); announce('Copied to clipboard', 'success'); }
  catch {
    $('copy-text').value = text; $('copy-dialog').showModal(); $('copy-text').focus(); $('copy-text').select();
  }
}
$('copy-draft').addEventListener('click', () => copyText(draft.value));

function selectedDemo() {
  return state.demos.find(item => item.case_id === $('demo-case').value);
}
function updateDemoDescription() {
  const item = selectedDemo();
  $('demo-description').textContent = demos[item?.case_id]?.[1] || '';
}
$('open-demo').addEventListener('click', () => {
  $('demo-dialog').returnValue = 'cancel'; $('demo-replace').hidden = !draft.value;
  updateDemoDescription(); $('demo-dialog').showModal();
});
$('demo-case').addEventListener('change', updateDemoDescription);
$('demo-dialog').addEventListener('close', () => {
  const item = selectedDemo();
  if ($('demo-dialog').returnValue !== 'load' || !item || state.pending) return;
  const request = item.request;
  showWorkspace(false);
  state.feedback = null;
  draft.value = request.document_text; state.version++; state.undo = null; state.suggestion = null;
  reviewer.value = request.profile_id;
  $('sample-label').textContent = 'Synthetic example · ' + (demos[item.case_id]?.[0] || item.case_id);
  $('sample-label').hidden = false;
  draft.focus({preventScroll:true});
  draft.setSelectionRange(request.selection.start_utf16, request.selection.end_utf16);
  draft.scrollTop = 0; captureSelection(); emptyResult();
});
$('clear').addEventListener('click', () => {
  $('clear-dialog').returnValue = 'cancel'; $('clear-dialog').showModal();
});
$('clear-dialog').addEventListener('close', () => {
  if ($('clear-dialog').returnValue !== 'clear' || state.pending) return;
  draft.value = ''; state.suggestion = null; edited(); draft.focus(); emptyResult(); announce('Draft cleared');
});

function showWorkspace(library) {
  if (library && !state.health) return;
  $('desk').hidden = library; $('library').hidden = !library;
  $('desk-nav').removeAttribute('aria-current'); $('library-nav').removeAttribute('aria-current');
  $(library ? 'library-nav' : 'desk-nav').setAttribute('aria-current', 'page');
  if (library) {
    $('library-reviewer').value = reviewer.value;
    $('library-search').value = ''; renderLibrary();
  }
}
$('desk-nav').addEventListener('click', () => showWorkspace(false));
$('library-nav').addEventListener('click', () => showWorkspace(true));
document.querySelector('.wordmark').addEventListener('click', event => {event.preventDefault(); showWorkspace(false);});
let librarySequence = 0;
async function renderLibrary() {
  const sequence = ++librarySequence;
  const id = $('library-reviewer').value;
  const profile = state.profiles.find(item => item.profile_id === id);
  $('version').textContent = profile ? ' Profile version ' + profile.profile_version + '.' : '';
  $('show-rules').setAttribute('aria-pressed', String(state.libraryTab === 'rules'));
  $('show-evidence').setAttribute('aria-pressed', String(state.libraryTab === 'evidence'));
  const list = $('library-list');
  list.replaceChildren(el('p','source-meta','Loading records…'));
  try {
    const detail = await loadDetail(id);
    if (sequence !== librarySequence) return;
    $('library-summary').textContent = detail.style_summary;
    const filter = searchText($('library-search').value.trim());
    const isRule = state.libraryTab === 'rules';
    const entries = detail[state.libraryTab].filter(item => {
      const fields = [item.rule_id || item.evidence_id, item.title, item.observed_change, item.comment_text];
      return fields.some(value => typeof value === 'string' && searchText(value).includes(filter));
    });
    list.replaceChildren();
    list.append(el('p','details-meta', entries.length + ' ' + (isRule ? 'rules' : 'records') + ' · Candidate knowledge'));
    for (const entry of entries) list.append(isRule ? ruleCard(entry,id,loadDetail) : evidenceCard(entry));
    if (!entries.length) list.append(el('p','filtered-empty','No matching records.'));
  } catch (error) {
    if (sequence === librarySequence) list.replaceChildren(el('p','error-message',error.message),button('Retry','outlined',renderLibrary));
  }
}
function searchText(value) {
  return value.toLowerCase().replace(/\bjz-/g, 'z-').replace(/\blp-/g, 'p-');
}
$('library-reviewer').addEventListener('change', renderLibrary);
$('library-search').addEventListener('input', renderLibrary);
for (const [id, tab] of [['show-rules','rules'],['show-evidence','evidence']]) {
  $(id).addEventListener('click', () => {state.libraryTab=tab;renderLibrary();});
}
emptyResult(); sync();

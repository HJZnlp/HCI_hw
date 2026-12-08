// The server provides screen-ready records. Source text always goes into text nodes.
export function displayText(text) {
  return String(text).replace(/\bJZ-(?=[A-Za-z0-9])/g, 'Z-').replace(/\bLP-(?=[A-Za-z0-9])/g, 'P-');
}

export function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

export function button(label, className, action, id) {
  const node = el('button', className, label);
  node.type = 'button';
  if (id) node.id = id;
  node.addEventListener('click', action);
  return node;
}

function disclosure(title, className = 'record') {
  const node = el('details', className);
  node.append(el('summary', '', title));
  return node;
}

function sourceLabel(source) {
  if (!source) return '';
  const version = source.version || source.version_label || source.archive_id;
  const lines = source.line_start === source.line_end ? source.line_start : [source.line_start, source.line_end].filter(Boolean).join('–');
  return [version && 'Version ' + version, source.file_path, lines && 'line ' + lines].filter(Boolean).join(' · ');
}

function quote(body, label, content, source) {
  if (typeof content !== 'string') return;
  const group = el('div');
  group.append(el('p', 'source-heading', label), el('blockquote', 'source-quote', content));
  const location = sourceLabel(source);
  if (location) group.append(el('p', 'source-meta', displayText(location)));
  body.append(group);
}

export function listText(parent, values, cls = 'detail-list') {
  if (!Array.isArray(values) || !values.length) return;
  const list = el('ul', cls);
  for (const item of values) list.append(el('li', '', item));
  parent.append(list);
}

function detailValues(parent, title, value) {
  if (!value || (Array.isArray(value) && !value.length)) return;
  const group = el('div');
  group.append(el('p', 'source-heading', title));
  if (Array.isArray(value)) listText(group, value.map(displayText));
  else group.append(el('p', '', displayText(value)));
  parent.append(group);
}

export function evidenceCard(record) {
  const isComment = record.evidence_type === 'review_comment';
  const typeName = isComment ? 'Review comment' : 'Observed revision';
  const heading = displayText([record.evidence_id, record.title || typeName].join(' · '));
  const card = disclosure(heading);
  card.dataset.evidenceId = record.evidence_id;
  card.addEventListener('toggle', () => {
    if (!card.open || card.childElementCount > 1) return;
    const body = el('div', 'record-body');
    body.append(el('p', 'details-meta', [typeName, record.data_origin === 'synthetic' ? 'Synthetic example' : 'Candidate evidence'].join(' · ')));
    if (record.display_redacted) body.append(el('p', 'details-meta', 'Reviewer identifiers in this display use aliases.'));
    if (isComment) {
      quote(body, 'Original reviewer comment', record.comment_text);
      for (const occurrence of record.occurrences || []) {
        const where = [sourceLabel(occurrence.source), occurrence.source_activity?.replaceAll('_', ' ')].filter(Boolean);
        if (where.length) body.append(el('p', 'source-meta', displayText(where.join(' · '))));
        if (occurrence.context?.text) quote(body, 'Comment context', occurrence.context.text, occurrence.context);
      }
    } else {
      quote(body, 'Before', record.before_text, record.before_source);
      quote(body, 'After', record.after_text, record.after_source);
    }
    if (record.contexts?.length) {
      const context = disclosure('Surrounding source text', 'more-evidence');
      for (const source of record.contexts) quote(context, 'Source context', source.text, source);
      body.append(context);
    }
    detailValues(body, 'Interpretation of the revision', record.proposed_rationale);
    detailValues(body, 'Attribution basis', record.attribution_basis?.replaceAll('_', ' '));
    detailValues(body, 'Attribution limit', record.attribution_limit);
    if (record.requires_content_review) body.append(el('p', 'notice', 'Check scientific content before reusing this example.'));
    detailValues(body, 'Limitations', record.limitations);
    card.append(body);
  });
  return card;
}

async function fillEvidence(container, profileId, ids, loadDetail) {
  const detail = await loadDetail(profileId);
  const byId = new Map(detail.evidence.map(item => [item.evidence_id, item]));
  const children = ids.map(id => {
    if (!byId.has(id)) return el('p', 'error-message', 'Record ' + displayText(id) + ' is unavailable.');
    return evidenceCard(byId.get(id));
  });
  container.replaceChildren(...children);
}

export function ruleCard(rule, profileId, loadDetail, fromSuggestion = false) {
  const card = fromSuggestion ? el('div', 'record') : disclosure(displayText(rule.rule_id + ' · ' + rule.title));
  card.dataset.ruleId = rule.rule_id;
  const build = () => {
    if (card.querySelector('.record-body')) return;
    const body = el('div', 'record-body');
    if (fromSuggestion) body.append(el('h3', '', rule.title));
    body.append(el('p', 'details-meta', (fromSuggestion ? displayText(rule.rule_id) + ' · ' : '') + 'Candidate rule'));
    body.append(el('p', '', displayText(rule.instruction)));
    const scope = disclosure('When this rule applies', 'more-evidence');
    detailValues(scope, 'Applies when', rule.applies_when);
    detailValues(scope, 'Exceptions', rule.do_not_apply_when);
    body.append(scope);
    const evidence = disclosure('View historical evidence (' + rule.supporting_evidence_ids.length + ')', 'more-evidence');
    const items = el('div');
    evidence.append(items);
    let loading = false;
    const load = async () => {
      if (loading) return;
      loading = true;
      items.replaceChildren(el('p', 'source-meta', 'Loading evidence…'));
      try { await fillEvidence(items, profileId, rule.supporting_evidence_ids, loadDetail); }
      catch (error) {
        loading = false;
        items.replaceChildren(el('p', 'error-message', error.message), button('Retry evidence', 'plain', load));
      }
    };
    evidence.addEventListener('toggle', () => { if (evidence.open) load(); });
    body.append(evidence);
    card.append(body);
  };
  if (fromSuggestion) build();
  else card.addEventListener('toggle', () => { if (card.open) build(); });
  return card;
}

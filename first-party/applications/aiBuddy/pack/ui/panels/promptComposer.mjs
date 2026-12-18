// file: first-party/applications/aiBuddy/pack/ui/panels/promptComposer.mjs ; version: 3
import {h, replace} from '../dom.mjs';
import {pretty} from '../model.mjs';
import {act} from './common.mjs';

const GROUPS = ['templates', 'parts', 'phrases'];
const CAPABILITY = 'aiBuddy.debug.prompt.composer.';
const has = (object, key) => Object.hasOwn(object, key);
const own = (object, key) => has(object, key) ? object[key] : undefined;
const put = (object, key, value) => Object.defineProperty(object, key,
  {value, enumerable: true, configurable: true, writable: true});
const copy = value => value === undefined ? undefined : structuredClone(value);
const patchKeys = (...objects) => [...new Set(objects.flatMap(object => Object.keys(object)))].sort();
const count = patch => GROUPS.reduce((total, group) => total + Object.keys(patch[group]).length, 0);

// Object property order is not a content change; array order is.
export function sameDefinition(a, b) {
  if (a === b) return true;
  if (a === null || b === null || typeof a !== 'object' || typeof b !== 'object') return false;
  if (Array.isArray(a) !== Array.isArray(b)) return false;
  return Object.keys(a).length === Object.keys(b).length
    && Object.keys(a).every(key => has(b, key) && sameDefinition(a[key], b[key]));
}

const effective = (snapshot, patch, group, name) =>
  has(patch[group], name) ? patch[group][name] : own(snapshot.diskDefinitions[group], name);
const changes = (before, after) => GROUPS.flatMap(group =>
  patchKeys(before[group], after[group])
    .filter(name => has(before[group], name) !== has(after[group], name)
      || !sameDefinition(own(before[group], name), own(after[group], name)))
    .map(name => ({group, name})));

// Merge only the local delta, not the complete old active overlay. Conflicting
// definitions are returned for explicit confirmation, never silently replaced.
export function rebaseDraft(previous, draft, current) {
  const merged = copy(current.appliedOverrides);
  const conflicts = [];
  for (const {group, name} of changes(previous.appliedOverrides, draft)) {
    if (!sameDefinition(effective(previous, previous.appliedOverrides, group, name),
      effective(current, current.appliedOverrides, group, name))
      || !sameDefinition(own(previous.diskDefinitions[group], name), own(current.diskDefinitions[group], name))
      || has(previous.appliedOverrides[group], name) !== has(current.appliedOverrides[group], name)
      || own(previous.diskConfiguration.definitionSources[group], name)
        !== own(current.diskConfiguration.definitionSources[group], name)) {
      conflicts.push(group + '.' + name);
    }
    if (has(draft[group], name)) put(merged[group], name, copy(draft[group][name]));
    else delete merged[group][name];
  }
  return {merged, conflicts};
}

const options = (values, selected) => values.map(value => h('option', {value, selected: value === selected}, value));
const select = (values, selected, change, label) => h('select', {
  'aria-label': label, onchange: event => change(event.target.value),
}, ...options(values, selected));
const button = (label, action, attrs = {}) => h('button', {onclick: action, ...attrs}, label);
const format = value => value === undefined ? '(not defined)' : pretty(value);
const activeIdentity = value => Object.fromEntries(
  ['applicationRunId', 'configurationSha256', 'revision', 'activationToken'].map(key => [key, value[key]]));

/** The draft lives in this page only. Nothing writes files; only Apply is a Job. */
export function promptComposer(session, provideDraft) {
  let snapshot = null, draft = null, group = 'templates', name = 'active';
  let busy = false, stale = false, rawDirty = false, rawText = '', rawInput = null, visual = null;
  let workId = '', workList = [], sourceInfo = null, resetButton = null;
  let pendingSave = null, savedStatus = null, saveButton = null, resetSavedButton = null, resetAllSavedButton = null;
  const note = h('p', {class: 'note', id: 'composer-note'});
  const summary = h('p', {class: 'note', id: 'composer-summary'});
  const body = h('div');
  const previewNote = h('p', {class: 'note', id: 'composer-preview-note'});
  const previewText = h('pre', {id: 'composer-preview-text'});
  const previewEvidence = h('pre', {id: 'composer-preview-evidence'});
  const root = h('section', {class: 'composer', id: 'prompt-composer'}, h('h2', {}, 'Prompt Composer'),
    note, summary, body, previewNote, previewText,
    h('details', {}, h('summary', {}, 'Draft rendering evidence'), previewEvidence));

  const dirty = () => snapshot && (rawDirty || changes(snapshot.appliedOverrides, draft).length > 0);
  const names = selectedGroup => patchKeys(snapshot.diskDefinitions[selectedGroup], draft[selectedGroup]);
  const current = () => effective(snapshot, draft, group, name);
  const partNames = () => names('parts');
  const setNote = (text, error = false) => { note.className = error ? 'error' : 'note'; note.textContent = text; };
  const clearPreview = () => {
    previewText.textContent = ''; previewEvidence.textContent = '';
    previewNote.textContent = 'Preview not current. Render the draft again.';
  };
  const requireParsed = () => {
    if (!rawDirty) return true;
    setNote('Use or discard the unparsed JSON5 text first.', true);
    return false;
  };
  const refreshSelection = () => {
    if (!names(group).includes(name)) name = names(group)[0] ?? '';
    rawDirty = false; rawText = format(current());
  };
  const adopt = fresh => {
    snapshot = fresh; draft = copy(fresh.appliedOverrides); stale = false; pendingSave = null;
    workList = fresh.openWork; if (!workList.some(work => work.id === workId)) workId = '';
    refreshSelection(); clearPreview();
  };
  const describe = () => act(session, note, 'aiBuddy.read', {capability: CAPABILITY + 'describe@1'});

  async function run(operation) {
    if (busy) return;
    busy = true; draw();
    try { await operation(); }
    catch (error) {
      if (/Active prompt configuration changed/.test(error.message ?? '')) stale = true;
      if (error.code === 'invalid-result') setNote('Browser response exceeds its limits. Large configurations must be edited in files.', true);
      else setNote(error.message || error.code || 'Composer request failed.', true);
    } finally { busy = false; draw(); }
  }
  function updateSummary() {
    if (!snapshot) { summary.textContent = 'Load the active configuration to start editing.'; return; }
    const local = changes(snapshot.appliedOverrides, draft).length;
    summary.textContent = 'Loaded active revision ' + snapshot.identity.revision + ' (' + snapshot.identity.configurationSha256.slice(0, 12)
      + ') | Applied unsaved definitions: ' + count(snapshot.appliedOverrides)
      + ' | Local draft changes: ' + local + (rawDirty ? ' + unparsed JSON5' : '')
      + (stale ? ' | Active changed: rebase or discard before preview/apply.' : '');
    if (sourceInfo) {
      const role = own(snapshot.diskConfiguration.definitionSources[group], name);
      const path = role ? snapshot.diskConfiguration.files[role] : null;
      const changed = has(draft[group], name) !== has(snapshot.appliedOverrides[group], name)
        || !sameDefinition(own(draft[group], name), own(snapshot.appliedOverrides[group], name));
      const layer = changed ? (has(draft[group], name) ? 'Local draft replacement (not active)' : 'Local draft reset (not active)')
        : has(snapshot.appliedOverrides[group], name) ? 'Active unsaved composer replacement' : 'Accepted disk definition';
      sourceInfo.textContent = layer + ' | Underlying: ' + (role ? role + (path ? ' - ' + path : '') : 'none');
    }
    if (resetButton) resetButton.disabled = busy || !!pendingSave || !has(draft[group], name);
    if (savedStatus) {
      const file = snapshot.editorFile;
      const enabled = snapshot.diskConfiguration.editorEnabled;
      savedStatus.textContent = 'Saved editor layer: ' + (enabled ? count(snapshot.savedOverrides) + ' accepted definitions' : 'disabled')
        + ' | ' + file.path + ' | ' + file.state
        + (enabled ? (file.matchesAccepted ? ' (matches accepted disk snapshot)' : ' (differs from accepted disk; reload first)') : '')
        + (file.acceptedSha256 ? ' | Accepted SHA-256 ' + file.acceptedSha256.slice(0, 12) : '')
        + (file.observedSha256 ? ' | Observed SHA-256 ' + file.observedSha256.slice(0, 12) : '')
        + (file.safePath === false ? ' | Aliased path: writes refused.' : '')
        + (pendingSave ? ' | Write completed; reconciliation pending.' : '');
      const blocked = busy || stale || dirty() || pendingSave || !enabled || !file.matchesAccepted || !file.safePath;
      saveButton.disabled = !!blocked || count(snapshot.appliedOverrides) === 0;
      resetSavedButton.disabled = !!blocked || !has(snapshot.savedOverrides[group], name);
      resetAllSavedButton.disabled = !!blocked || count(snapshot.savedOverrides) === 0;
    }
  }
  function setDefinition(value, redraw = true) {
    if (sameDefinition(value, own(snapshot.diskDefinitions[group], name))) delete draft[group][name];
    else put(draft[group], name, copy(value));
    rawText = format(value); rawDirty = false;
    if (rawInput) rawInput.value = rawText;
    clearPreview(); updateSummary();
    if (redraw) draw();
  }
  function nodeAt(path) {
    return path.reduce((value, key) => value?.[key], current());
  }
  function setNode(path, value, redraw = true) {
    if (rawDirty || busy || pendingSave) return;
    if (!path.length) { setDefinition(value, redraw); return; }
    const rootValue = copy(current());
    let owner = rootValue;
    for (const key of path.slice(0, -1)) owner = owner[key];
    owner[path.at(-1)] = value;
    setDefinition(rootValue, redraw);
  }
  function chooseDefinition(nextGroup, nextName) {
    if (rawDirty && !globalThis.confirm('Discard the unparsed JSON5 text for this definition?')) { draw(); return; }
    group = nextGroup; name = nextName; refreshSelection(); draw();
  }
  function newNode(kind) {
    if (kind === 'Reference') return {ref: partNames()[0] ?? ''};
    if (kind === 'Condition') return {if: snapshot.facts[0], then: [], else: []};
    if (kind === 'Group') return [];
    return '';
  }
  function nodeEditor(value, path, depth = 0, textOnly = false) {
    // Deeper/unusual constructs remain editable via the advanced JSON5 field.
    if (depth > 12) return h('p', {class: 'note'}, 'Deep node: use advanced JSON5.');
    if (typeof value === 'string') return h('textarea', {
      class: 'composer-text', rows: 2, value, 'aria-label': 'Text',
      oninput: event => setNode(path, event.target.value, false),
    });
    if (Array.isArray(value)) {
      const updateArray = (index, destination) => {
        const updated = copy(nodeAt(path) ?? []);
        const [item] = updated.splice(index, 1);
        if (destination !== null) updated.splice(destination, 0, item);
        setNode(path, updated);
      };
      const addKind = h('select', {'aria-label': 'New node type'},
        ...options(textOnly ? ['Text', 'Group'] : ['Reference', 'Text', 'Condition', 'Group'], textOnly ? 'Text' : 'Reference'));
      return h('div', {class: 'composer-list'},
        ...value.map((node, index) => h('div', {class: 'composer-node'},
          h('div', {class: 'row'}, h('span', {class: 'note'}, String(index + 1)),
            button('Up', () => updateArray(index, index - 1), {disabled: index === 0}),
            button('Down', () => updateArray(index, index + 1), {disabled: index === value.length - 1}),
            button('Remove', () => updateArray(index, null)),
            textOnly ? null : button('If...', () => setNode([...path, index],
              {if: snapshot.facts[0], then: copy(nodeAt([...path, index])), else: []}))),
          nodeEditor(node, [...path, index], depth + 1, textOnly))),
        h('div', {class: 'row'}, addKind,
          button('Add node', () => setNode(path, [...(nodeAt(path) ?? []), newNode(addKind.value)]))));
    }
    if (value && typeof value === 'object') {
      if (has(value, 'ref') && Object.keys(value).length === 1) {
        const available = patchKeys(Object.fromEntries(partNames().map(part => [part, true])), {[value.ref]: true});
        return h('div', {class: 'row'}, h('span', {}, 'Part'),
          select(available, value.ref, ref => setNode(path, {ref}), 'Named part reference'),
          button('Edit part', () => chooseDefinition('parts', value.ref), {disabled: !partNames().includes(value.ref)}));
      }
      if (has(value, 'if') && has(value, 'then') && Object.keys(value).every(key => ['if', 'then', 'else'].includes(key))) {
        const facts = [...new Set([value.if, ...snapshot.facts])];
        return h('div', {class: 'composer-condition'},
          h('div', {class: 'row'}, h('span', {}, 'If'),
            select(facts, value.if, fact => setNode(path, {...nodeAt(path), if: fact}), 'Condition'),
            button('Keep then only', () => setNode(path, copy(nodeAt(path).then)))),
          h('p', {class: 'note'}, 'Then'), nodeEditor(value.then, [...path, 'then'], depth + 1),
          h('p', {class: 'note'}, 'Else'),
          nodeEditor(value.else ?? [], [...path, 'else'], depth + 1));
      }
      if (has(value, 'data') && Object.keys(value).length === 1) {
        return h('div', {class: 'row'}, h('span', {}, 'Data source'),
          select([...new Set([value.data, ...snapshot.dataSources])], value.data, data => setNode(path, {data}), 'Data source'));
      }
      if (has(value, 'action') && has(value, 'text') && Object.keys(value).length === 2) {
        return h('div', {}, h('p', {class: 'note'}, 'Action: ' + [].concat(value.action).join(', ') + ' (tags editable in JSON5)'),
          nodeEditor(value.text, [...path, 'text'], depth + 1, true));
      }
      if (has(value, 'items')) {
        return h('div', {}, h('p', {class: 'note'}, 'Item source: ' + value.items + ' (source and separator editable in JSON5)'),
          h('label', {}, 'Item format', h('input', {value: value.format ?? '',
            oninput: event => setNode([...path, 'format'], event.target.value, false)})),
          h('p', {class: 'note'}, 'Heading'), nodeEditor(value.heading ?? [], [...path, 'heading'], depth + 1),
          h('p', {class: 'note'}, 'When empty'), nodeEditor(value.empty ?? [], [...path, 'empty'], depth + 1));
      }
    }
    return h('div', {}, h('p', {class: 'note'}, 'Use advanced JSON5 to edit this node.'), h('pre', {}, format(value)));
  }
  function resetDefinition() {
    if (!requireParsed()) return;
    if (has(draft[group], name)) delete draft[group][name];
    refreshSelection(); clearPreview(); draw();
  }
  async function rebase() {
    if (!requireParsed()) return;
    const fresh = await describe();
    const {merged, conflicts} = rebaseDraft(snapshot, draft, fresh);
    if (conflicts.length && !globalThis.confirm('These definitions changed underneath your draft:\n'
      + conflicts.join('\n') + '\n\nKeep your local replacements/resets on the new active configuration?')) {
      stale = !sameDefinition(fresh.identity, snapshot.identity);
      if (stale) clearPreview();
      setNote('Rebase cancelled. Your draft is unchanged.', true); return;
    }
    adopt(fresh); draft = merged; refreshSelection();
    setNote(conflicts.length ? 'Rebased with confirmed definition conflicts. Preview again.' : 'Draft rebased on current active configuration.');
  }
  async function reload(reset = false) {
    if (reset && !globalThis.confirm('Reset active unsaved composer edits and reload files? Local draft edits, if any, stay in this page.')) return;
    const wasDirty = dirty();
    const wasStale = stale;
    const payload = reset ? {discardComposer: true, expected: snapshot.identity} : {};
    await act(session, note, 'aiBuddy.intervene', {capability: 'aiBuddy.debug.prompt.reload@1', payload});
    stale = true;
    const fresh = await describe();
    if (wasDirty && !sameDefinition(snapshot.identity, fresh.identity)) {
      stale = true; clearPreview();
      setNote('Reload accepted. Local draft preserved; rebase or discard it before preview/apply.');
    } else if (!wasDirty) {
      adopt(fresh);
      setNote(reset ? 'Applied composer edits cleared; accepted disk configuration loaded.'
        : 'Reload accepted. Applied composer replacements keep precedence over disk.');
    } else { stale = wasStale; setNote('Reload accepted; the active configuration is unchanged.'); }
  }
  async function apply() {
    if (!requireParsed() || stale) return;
    const value = await act(session, note, 'aiBuddy.intervene', {
      capability: CAPABILITY + 'apply@1', payload: {expected: snapshot.identity, overrides: draft},
    });
    // Accepted, but another tab might have changed active before this read.
    stale = true;
    const fresh = await describe();
    adopt(fresh);
    setNote(sameDefinition(activeIdentity(value), fresh.identity)
      ? 'Applied for this run only. Existing prepared/generated inferences are unchanged.'
      : 'Apply accepted, but active changed again before inspection. Latest active loaded.');
  }
  async function reconcileSave() {
    if (!pendingSave) return;
    const pending = pendingSave;
    let active;
    try {
      active = await act(session, note, 'aiBuddy.intervene', {
        capability: CAPABILITY + 'reconcileSave@1', payload: pending,
      });
    } catch (error) {
      stale = true;
      setNote('Editor write completed, but active reconciliation failed: ' + (error.message || error.code)
        + '. Retry reconciliation without rewriting, or reload disk explicitly.', true);
      return;
    }
    try {
      const fresh = await describe();
      adopt(fresh);
      setNote(sameDefinition(activeIdentity(active), fresh.identity)
        ? 'Saved editor file and active configuration reconciled. Existing inference records are unchanged.'
        : 'Save and reconciliation completed; active subsequently changed. Latest active loaded.');
    } catch (error) {
      stale = true; pendingSave = null;
      setNote('Editor write and reconciliation completed, but active inspection failed. Load active before continuing.', true);
    }
  }
  async function save(mode) {
    if (stale || dirty() || pendingSave) return;
    const prompt = mode === 'save' ? 'Save all applied composer replacements to the fixed editor file?'
      : mode === 'resetAll' ? 'Clear all saved editor definitions? Applied unsaved edits remain.'
        : 'Clear this saved editor definition? Any applied unsaved replacement remains.';
    if (!globalThis.confirm(prompt)) return;
    const expected = snapshot.identity;
    let result;
    try {
      result = await act(session, note, 'aiBuddy.intervene', {
        capability: CAPABILITY + 'save@1', payload: {expected, mode,
          ...(mode === 'resetDefinition' ? {group, name} : {})},
      });
    } catch (error) {
      stale = true; clearPreview();
      setNote('Save not confirmed: ' + (error.message || error.code)
        + '. No active reconciliation performed. Inspect editor file and reload; restart if the runtime reports unsafe authority.', true);
      return;
    }
    pendingSave = {expected, editorSha256: result.editorSha256, mode: result.mode};
    stale = true; clearPreview();
    await reconcileSave();
  }

  async function preview() {
    if (!requireParsed() || stale) return;
    const payload = {expected: snapshot.identity, overrides: draft, ...(workId ? {workId} : {})};
    clearPreview();
    const value = await act(session, note, 'aiBuddy.read', {capability: CAPABILITY + 'preview@1', payload});
    const {prompt, openWork, ...evidence} = value;
    workList = openWork; if (!workList.some(work => work.id === workId)) workId = '';
    previewText.textContent = prompt ?? ''; previewEvidence.textContent = pretty(evidence);
    previewNote.textContent = value.available
      ? 'Draft rendered: ' + value.rendering.root + ' / ' + value.workId + ' | ' + value.characters + ' characters; tokens unavailable. Not applied.'
      : 'Draft passed validation probes. ' + value.reason;
    setNote('Preview completed against committed state; active configuration unchanged.');
  }

  function draw() {
    rawInput = visual = sourceInfo = resetButton = savedStatus = saveButton = resetSavedButton = resetAllSavedButton = null;
    const controls = h('div', {class: 'row'},
      button(snapshot ? 'Discard draft / load active' : 'Load active', () => run(async () => {
        if (dirty() && !globalThis.confirm('Discard all local draft edits and load the current active configuration?')) return;
        if (pendingSave && !globalThis.confirm('Forget pending reconciliation? The saved file is not reverted.')) return;
        adopt(await describe()); setNote('Loaded active configuration. No files written.');
      }), {disabled: busy, id: 'composer-load'}),
      snapshot ? button('Rebase draft', () => run(rebase), {disabled: busy || !!pendingSave, id: 'composer-rebase'}) : null,
      snapshot ? button('Reload disk (keep applied)', () => run(() => reload()), {disabled: busy, id: 'composer-reload'}) : null,
      snapshot ? button('Reset applied edits / reload', () => run(() => reload(true)), {disabled: busy, id: 'composer-reset-active'}) : null);
    if (!snapshot) { replace(body, controls); updateSummary(); return; }

    const activeMasks = GROUPS.flatMap(key => snapshot.activeConfiguration.composerMasks[key].map(item => key + '.' + item));
    sourceInfo = h('p', {class: 'note'});
    const nameInput = h('input', {placeholder: 'new part identifier', 'aria-label': 'New part name'});
    const definition = current();
    visual = h('fieldset', {disabled: busy || rawDirty || !!pendingSave},
      ...(group === 'templates' && !Array.isArray(definition)
        ? [button('Convert to ordered list', () => setDefinition([copy(current())]))] : []),
      nodeEditor(definition, []));
    rawInput = h('textarea', {class: 'code composer-json', rows: 10, value: rawText,
      spellcheck: false, id: 'composer-json5', disabled: busy || !!pendingSave, oninput: event => {
        rawText = event.target.value; rawDirty = true; visual.disabled = true; clearPreview(); updateSummary();
      }});
    const workSelect = h('select', {id: 'composer-work', 'aria-label': 'Draft preview work', disabled: busy,
      onchange: event => { workId = event.target.value; clearPreview(); }},
      h('option', {value: '', selected: !workId}, 'Selected/current work (fresh render)'),
      ...workList.map(work => h('option', {value: work.id, selected: work.id === workId},
        work.id + ' - ' + work.kind + (work.purpose ? ': ' + work.purpose.slice(0, 80) : ''))));

    resetButton = button('Reset draft definition to accepted disk', resetDefinition,
      {disabled: busy || !has(draft[group], name)});
    savedStatus = h('p', {class: 'note', id: 'composer-saved-status'});
    saveButton = button('Save applied edits', () => run(() => save('save')), {id: 'composer-save'});
    resetSavedButton = button('Clear this saved definition', () => run(() => save('resetDefinition')), {id: 'composer-reset-saved'});
    resetAllSavedButton = button('Clear all saved definitions', () => run(() => save('resetAll')), {id: 'composer-reset-all-saved'});
    replace(body, controls,
      activeMasks.length ? h('details', {}, h('summary', {}, 'Applied overrides mask disk definitions (' + activeMasks.length + ')'),
        h('pre', {}, activeMasks.join('\n'))) : null,
      h('div', {class: 'row'},
        h('label', {}, 'Definition group'),
        select(GROUPS, group, next => chooseDefinition(next, next === 'templates' ? 'active' : names(next)[0]), 'Definition group'),
        h('label', {}, 'Definition'),
        select(names(group), name, next => chooseDefinition(group, next), 'Definition name')),
      group === 'parts' ? h('div', {class: 'row'}, nameInput, button('Add named part', () => {
        if (!requireParsed()) return;
        const id = nameInput.value.trim();
        if (!id || id.length > 256 || names('parts').includes(id)) { setNote('Provide a new unique part identifier (max 256 characters).', true); return; }
        name = id; put(draft.parts, id, []); refreshSelection(); clearPreview(); draw();
      }, {disabled: busy || !!pendingSave})) : null,
      sourceInfo,
      h('div', {class: 'row'}, resetButton, resetSavedButton),
      h('details', {}, h('summary', {}, 'Underlying disk definition'),
        h('pre', {}, format(own(snapshot.diskDefinitions[group], name)))) ,
      visual,
      h('details', {open: rawDirty}, h('summary', {}, 'Advanced JSON5 (selected definition)'), rawInput,
        h('div', {class: 'row'}, button('Use JSON5 in draft', () => run(async () => {
          const parsed = await act(session, note, 'aiBuddy.read', {capability: CAPABILITY + 'parse@1', payload: {text: rawText}});
          setDefinition(parsed.value, false); setNote('Parsed into local draft. Preview or Apply validates the complete configuration.');
        }), {disabled: busy || !!pendingSave}), button('Discard JSON5 text', () => {
          rawDirty = false; rawText = format(current()); draw();
        }, {disabled: busy || !!pendingSave}))),
      h('div', {class: 'row'}, workSelect,
        button('Refresh work list', () => run(async () => {
          const fresh = await describe(); workList = fresh.openWork;
          if (!workList.some(work => work.id === workId)) workId = '';
          if (!sameDefinition(fresh.identity, snapshot.identity)) { stale = true; clearPreview(); setNote('Active changed. Rebase or discard your draft.', true); }
          else { snapshot.editorFile = fresh.editorFile; setNote('Work list and editor file status refreshed.'); }
        }), {disabled: busy})),
      h('div', {class: 'row'},
        button('Preview draft', () => run(preview), {disabled: busy || stale, id: 'composer-preview'}),
        button('Apply for this run', () => run(apply), {disabled: busy || stale, class: 'primary', id: 'composer-apply'}),
        saveButton, resetAllSavedButton),
      savedStatus,
      h('p', {class: 'note'}, 'Save/clear saved definitions require no local draft changes. Apply or discard your draft first.'),
      pendingSave ? button('Retry saved-file reconciliation (no write)', () => run(reconcileSave),
        {disabled: busy, id: 'composer-reconcile-save'}) : null);
    // Section navigation must also be frozen during asynchronous operations.
    if (busy) for (const control of body.querySelectorAll('input, textarea, select, button')) control.disabled = true;
    updateSummary();
  }
  provideDraft?.(() => {
    if (!snapshot) throw new Error('Load active definitions in Prompt Composer first.');
    if (busy || pendingSave || stale) throw new Error('Finish or rebase the Composer draft first.');
    if (rawDirty) throw new Error('Use JSON5 in draft or discard the unparsed text first.');
    return structuredClone({expected: snapshot.identity, overrides: draft});
  });
  draw();
  return root;
}

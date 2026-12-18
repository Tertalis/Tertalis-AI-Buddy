// file: first-party/applications/aiBuddy/pack/ui/panels/records.mjs ; version: 11
import {h, replace} from '../dom.mjs';
import {inferencePerformance, pretty, recordView} from '../model.mjs';
import {act} from './common.mjs';

const controls = [
  ['temperature', 'Temperature', 0], ['maxTokens', 'Max tokens', 1, null, true],
  ['seed', 'Seed', null, null, true], ['topP', 'Top P', 0, 1],
  ['topK', 'Top K', 1, null, true], ['minP', 'Min P', 0, 1],
  ['repeatPenalty', 'Repeat penalty', 0], ['timeoutSeconds', 'Timeout (s)', 0],
];

const maxRuns = 50;

function sourceOf(record) {
  return {id: record.id, submittedPromptSha256: record.submittedPromptSha256,
    provider: record.provider ?? null, model: record.model ?? null};
}

function download(name, data) {
  const url = URL.createObjectURL(new Blob([pretty(data)], {type: 'application/json'}));
  try { h('a', {href: url, download: name}).click(); }
  finally { setTimeout(() => URL.revokeObjectURL(url), 30000); }
}

function validateCount(count) {
  if (!Number.isInteger(count) || count < 1 || count > maxRuns) {
    throw new Error('Choose a whole number of runs from 1 to ' + maxRuns + '.');
  }
  return count;
}

function validateControls(values) {
  if (!values || typeof values !== 'object' || Array.isArray(values)
      || Object.keys(values).length !== controls.length) throw new Error('Invalid experiment settings.');
  for (const [key, label, min, max, integer] of controls) {
    const value = values[key];
    if (value === null) continue;
    if (!Number.isFinite(value) || (integer && !Number.isSafeInteger(value))
        || (min != null && value < min) || (max != null && value > max)
        || (value === 0 && ['timeoutSeconds', 'repeatPenalty'].includes(key))) {
      throw new Error('Invalid value for ' + label + '.');
    }
  }
}

export function validateExperiment(data, record) {
  if (data?.format !== 'aiBuddy.experiment@1') throw new Error('Unsupported experiment file.');
  if (Object.entries(sourceOf(record)).some(([key, value]) => data.source?.[key] !== value)) {
    throw new Error('Open the original inference for this experiment.');
  }
  if (typeof data.prompt !== 'string' || !data.prompt.trim()) throw new Error('Experiment prompt is empty.');
  validateControls(data.controls);
  validateCount(data.count);
  if (data.experimentalModel !== undefined && (typeof data.experimentalModel !== 'string'
      || !data.experimentalModel.trim())) throw new Error('Invalid experiment model.');
}

function experimentEditor(session, record, base, run, batch, stop, status, busy) {
  const model = h('select', {title: 'Experimental model'});
  const modelRow = h('div', {});
  let names = [];
  function choose(name) {
    const models = name && !names.includes(name) ? [name, ...names] : names;
    replace(model, h('option', {value: ''}, 'Original model'),
      ...models.map(value => h('option', {value}, value)));
    model.value = name || '';
    replace(modelRow, models.length ? h('label', {}, 'Model ', model) : null,
      models.length ? h('div', {class: 'note'},
        'Another model reloads the shared server. The selected profile is restored after each run.') : null);
  }
  const listModels = h('button', {onClick: async () => {
    busy(true);
    try {
      const info = await act(session, status, 'aiBuddy.read', {capability: 'aiBuddy.debug.llm.describe@1'});
      names = info.models.map(item => item.name);
      choose(model.value);
      if (!names.length) status.textContent = 'Model selection requires a managed llama.cpp catalog.';
    } catch { /* The read reports errors in the editor. */ }
    finally { busy(false); }
  }}, 'List models');
  const prompt = h('textarea', {class: 'code', rows: 10, spellcheck: false,
    style: 'display:block;width:100%;box-sizing:border-box'});
  const inputs = controls.map(([key, label, min, max, integer]) => {
    const field = h('input', {type: 'number', min, max, step: integer ? 1 : 'any',
      placeholder: 'Default', style: 'display:block;width:9em'});
    return {key, label, field};
  });
  const count = h('input', {type: 'number', min: 1, max: maxRuns, step: 1, style: 'width:5em'});
  let sourceText;
  function populate(text, values, repeats, target) {
    choose(target);
    sourceText = text;
    prompt.value = text;
    count.value = repeats;
    for (const {key, field} of inputs) field.value = values[key] ?? '';
  }
  const reset = () => populate(record.submittedPrompt, base, 3);
  reset();
  if (record.savedCount) count.value = record.savedCount;
  if (record.experimentalModel) choose(record.experimentalModel);
  function snapshot() {
    if (!prompt.value.trim()) throw new Error('Enter a prompt before running.');
    const values = {};
    for (const {key, label, field} of inputs) {
      if (!field.checkValidity()) throw new Error('Invalid value for ' + label + '.');
      values[key] = field.value === '' ? null : field.valueAsNumber;
    }
    validateControls(values);
    const text = prompt.value === sourceText.replace(/\r\n?/g, '\n') ? sourceText : prompt.value;
    return {format: 'aiBuddy.experiment@1', source: sourceOf(record), prompt: text, controls: values,
      snapshot: record.snapshot, experimentalModel: model.value || undefined};
  }
  function draft() {
    const data = snapshot();
    const overrides = {};
    for (const [key, value] of Object.entries(data.controls)) {
      if (record.snapshot || value !== (base[key] ?? null)) overrides[key] = value;
    }
    return {prompt: data.prompt, overrides, ...(data.experimentalModel ? {experimentalModel: data.experimentalModel} : {})};
  }
  const repetitions = () => validateCount(count.valueAsNumber);
  const file = h('input', {type: 'file', accept: '.json,application/json', hidden: true});
  const load = h('button', {onClick: () => file.click()}, 'Load experiment');
  const save = h('button', {onClick: () => {
    try {
      download(record.id + '-experiment.json', {...snapshot(), count: repetitions()});
      status.className = 'note'; status.textContent = 'Experiment download requested.';
    } catch (error) { status.className = 'error'; status.textContent = error.message; }
  }}, 'Save experiment');
  const resetButton = h('button', {onClick: reset}, 'Reset draft');
  file.addEventListener('change', async () => {
    const selected = file.files?.[0];
    file.value = '';
    if (!selected || load.disabled) return;
    busy(true);
    try {
      const data = JSON.parse(await selected.text());
      validateExperiment(data, record);
      populate(data.prompt, data.controls, data.count, data.experimentalModel);
      status.className = 'note'; status.textContent = 'Loaded ' + selected.name + '. Review before running.';
    } catch (error) { status.className = 'error'; status.textContent = error.message; }
    finally { busy(false); }
  });
  const element = h('div', {},
    h('label', {}, 'Experimental prompt', prompt),
    h('div', {class: 'row'}, ...inputs.map(({label, field}) => h('label', {}, label, field))),
    h('div', {class: 'note'}, 'Blank uses the provider default. Repeat penalty and timeout must be positive.'),
    h('div', {class: 'row'}, listModels, modelRow),
    h('div', {class: 'row'}, run, resetButton, save, load, file),
    h('div', {class: 'row'}, h('label', {}, 'Runs (1-50) ', count), batch, stop),
    h('div', {class: 'note'}, 'Files contain plain text. Stop waits for the current request to finish.'));
  function lock(value) {
    for (const field of [prompt, count, save, load, model, listModels, resetButton, ...inputs.map(input => input.field)]) {
      field.disabled = value;
    }
  }
  return {element, draft, repetitions, lock};
}

function interpretation(preview) {
  if (!preview) return null;
  const {status, actions, warnings, error, contract} = preview;
  const heading = status === 'invalid' ? 'Invalid response format'
    : status === 'parsed' ? 'Parsed response' : 'Interpretation unavailable';
  return h('div', {},
    h('h3', {}, heading + ' \u00b7 ' + contract),
    error ? h('div', {class: 'error'}, error) : null,
    status === 'parsed' ? h('div', {class: 'note'},
      'Uses captured permissions, even for edited prompts. No actions run. ',
      'Passing this check does not guarantee execution. State and resource limits still apply.') : null,
    preview.nativeArtifacts ? h('div', {class: 'note'}, 'Native reasoning artifacts detected.') : null,
    status === 'parsed' && !actions.length ? h('div', {}, 'No commands found.') : null,
    ...actions.map(({tag, value, ignoredBecause}) => h('div', {},
      h('strong', {}, '<' + tag + '> \u00b7 ' + (ignoredBecause ? 'Ignored \u00b7 ' + ignoredBecause : 'Passes initial checks')),
      value ? h('pre', {}, value) : null)),
    ...warnings.map(warning => h('div', {class: 'note'}, warning)));
}

function comparison(record) {
  const element = h('div', {});
  const original = {model: record.model, name: 'Original generation', prompt: record.submittedPrompt, output: record.generatedOutput,
    metrics: record.metrics, options: record.replayOptions, optionsSource: 'recorded'};
  const runs = record.snapshot ? [] : [original];
  const expanded = new Set(['Raw responses']);
  let left = 0;
  let right = 0;

  function clear() {
    runs.length = record.snapshot ? 0 : 1;
    left = right = 0;
    delete original.preview;
    replace(element);
  }

  function picker(label, selected, change) {
    const menu = h('select', {}, ...runs.map((run, i) => h('option', {value: String(i)}, run.name)));
    menu.value = String(selected);
    menu.addEventListener('change', () => { change(Number(menu.value)); render(); });
    return h('label', {}, label + ' ', menu);
  }

  function exportResults() {
    try {
      download(record.id + '-results.json', {format: 'aiBuddy.results@1', source: sourceOf(record), snapshot: record.snapshot, runs});
      exportStatus.className = 'note'; exportStatus.textContent = 'Results download requested.';
    } catch (error) { exportStatus.className = 'error'; exportStatus.textContent = error.message; }
  }
  const exportStatus = h('span', {class: 'note', role: 'status'});
  function render() {
    exportStatus.textContent = '';
    const pair = runs.length === 1 ? [runs[0]] : [runs[left], runs[right]];
    const count = value => Number.isSafeInteger(value) && value >= 0 ? String(value) : '\u2014';
    const row = (label, read) => h('tr', {}, h('th', {scope: 'row'}, label), ...pair.map(run => h('td', {}, read(run))));
    const text = value => h('pre', {style: 'overflow-wrap:anywhere'}, value ?? '\u2014');
    const columns = read => h('div', {
      style: 'display:grid;grid-template-columns:repeat(' + pair.length + ',minmax(0,1fr));gap:12px'},
      ...pair.map(run => h('div', {style: 'min-width:0;overflow-wrap:anywhere'}, read(run))));
    const section = (name, read) => {
      const details = h('details', {open: expanded.has(name)}, h('summary', {}, name), columns(read));
      details.addEventListener('toggle', () => {
        if (details.open) expanded.add(name);
        else expanded.delete(name);
      });
      return details;
    };
    replace(element,
      h('h3', {}, pair.length === 1 ? 'First run' : 'Compare runs'),
      h('div', {class: 'row'}, picker('A', left, index => { left = index; }),
        pair.length > 1 ? picker('B', right, index => { right = index; }) : null, h('button', {onClick: exportResults}, 'Export results'),
        h('button', {onClick: clear}, 'Clear runs'), exportStatus),
      h('div', {style: 'overflow-x:auto'}, h('table', {},
        h('thead', {}, h('tr', {}, h('th', {}, 'Metric'), h('th', {}, 'A \u00b7 ' + pair[0].name),
          pair[1] ? h('th', {}, 'B \u00b7 ' + pair[1].name) : null)),
        h('tbody', {},
          row('Model', run => run.model ?? 'Server default'),
          row('Prompt tokens', run => count(run.usage?.prompt_tokens)),
          row('Completion tokens', run => count(run.usage?.completion_tokens)),
          row('Total tokens', run => count(run.usage?.total_tokens)),
          row('Generated (timings)', run => count(run.metrics?.generatedTokens)),
          row('First generation', run => h('span', {title: inferencePerformance(run).title}, inferencePerformance(run).first)),
          row('Generation speed', run => h('span', {title: inferencePerformance(run).title}, inferencePerformance(run).rate))))),
      h('div', {class: 'note'}, '\u2014 means unavailable. Usage and generation timings are reported separately.'),
      section('Thinking', run => text(run.preview?.thinking)),
      section('Raw responses', run => text(run.output)),
      section('Submitted prompts', run => text(run.prompt)),
      section('Request settings', run => h('div', {},
        run.options == null ? (run === original ? 'Original settings unavailable' : 'Custom options hidden')
          : 'Base settings \u00b7 ' + run.optionsSource,
        text(pretty(run.options ?? run.controls ?? {})))),
      columns(run => interpretation(run.preview)));
  }

  function add(response, prompt, edited) {
    const {originalPreview, ...run} = response;
    original.preview = originalPreview;
    right = runs.length;
    runs.push({...run, prompt, name: (edited ? 'Experiment ' : 'Replay ') + (record.snapshot ? right + 1 : right)});
    render();
  }
  return {element, add};
}

function laboratory(session, record, current) {
  if ((!record.snapshot && (record.id?.[0] !== 'i' || typeof record.generatedOutput !== 'string'))
      || typeof record.submittedPrompt !== 'string' || !record.submittedPromptSha256) return null;
  const replay = h('button', {}, 'Replay submitted prompt');
  const edit = h('button', {}, 'Edit experiment');
  const run = h('button', {}, 'Run experiment');
  const status = h('span', {class: 'note', role: 'status'});
  const editor = h('div', {});
  const results = comparison(record);
  const batch = h('button', {}, 'Run batch');
  const stop = h('button', {hidden: true}, 'Stop batch');
  let stopping = false;
  let fields;
  stop.addEventListener('click', () => {
    stopping = true;
    stop.disabled = true;
    status.textContent = 'Stopping after this request...';
  });
  function busy(value) {
    replay.disabled = edit.disabled = run.disabled = batch.disabled = value;
    fields?.lock(value);
  }
  async function generate(draft, repetitions) {
    status.className = 'note'; status.textContent = '';
    busy(true);
    stopping = false;
    let completed = 0;
    const attached = editor.isConnected;
    const active = () => current() && (!attached || editor.isConnected);
    try {
      const total = repetitions ? repetitions() : 1;
      const payload = record.snapshot ? {snapshot: record.snapshot}
        : {id: record.id, submittedPromptSha256: record.submittedPromptSha256};
      if (draft) Object.assign(payload, draft());
      stop.hidden = total === 1;
      stop.disabled = false;
      while (active() && !stopping && completed < total) {
        status.textContent = 'Running ' + (completed + 1) + ' of ' + total + '...';
        const response = await act(session, null, 'aiBuddy.intervene', {
          capability: record.snapshot ? 'aiBuddy.debug.laboratory.runSnapshot@1'
            : draft ? 'aiBuddy.debug.laboratory.experiment@1' : 'aiBuddy.debug.laboratory.replay@1',
          payload,
        });
        if (!active()) return;
        results.add(response, payload.prompt ?? record.submittedPrompt, Boolean(draft));
        completed++;
      }
      status.textContent = (completed < total ? 'Stopped after ' : 'Completed ') + completed + ' of ' + total + '.';
    } catch (error) {
      status.className = 'error';
      const reason = error.code === 'unknown' ? 'Outcome unknown. Check the connection before retrying.'
        : error.message || error.code;
      status.textContent = (completed ? 'Stopped after ' + completed + ' completed. ' : '') + reason;
    } finally { stop.hidden = true; busy(false); }
  }
  replay.addEventListener('click', () => generate(null));
  async function startEditor() {
    busy(true);
    try {
      const base = record.replayOptions ?? await act(session, status, 'aiBuddy.read', {
        capability: 'aiBuddy.debug.laboratory.defaults@1', payload: {},
      });
      if (!current()) return;
      fields = experimentEditor(session, record, base, run, batch, stop, status, busy);
      const {element, draft, repetitions} = fields;
      batch.addEventListener('click', () => generate(draft, repetitions));
      run.addEventListener('click', () => generate(draft));
      replace(editor, element);
      edit.hidden = true;
    } catch { /* The status reports the failed read. Allow retry. */ }
    finally { busy(false); }
  }
  edit.addEventListener('click', startEditor);
  if (record.snapshot) startEditor();
  return h('div', {}, h('h3', {}, record.snapshot ? 'Captured experiment' : 'Inference Laboratory'),
    h('div', {}, record.provider + ' / ' + (record.model ?? 'external server default')),
    h('div', {class: 'note'}, record.snapshot
      ? 'Captured prompt and permissions. Later changes to Buddy do not refresh this draft.'
      : record.replayOptions == null
      ? 'Recorded options unavailable. Replay and experiments start from current settings.'
      : 'Replay and experiments start from recorded settings.'),
    h('div', {class: 'note'}, 'Responses are parsed only. Closing discards the draft and all runs.'),
    record.snapshot ? null : h('div', {class: 'row'}, replay, edit), editor, status, results.element);
}

function snapshotRecord(snapshot, prompt, values, savedCount) {
  return {id: 'snapshot', snapshot, submittedPrompt: prompt, submittedPromptSha256: snapshot.digest,
    provider: snapshot.provider, model: snapshot.model, replayOptions: values, savedCount};
}

function retrievalComparison(session, data, current) {
  const report = data.comparison;
  const ids = list => list.join(', ') || '-';
  const hitIds = part => ids(part.rankedSelection.map(hit => hit.id));
  const rows = [
    ['Selected before budget', hitIds],
    ['Removed for budget', part => ids(part.omittedForBudget)],
    ['Omitted by composer', part => ids(part.notRenderedByComposer)],
    ['In memories section', part => ids(part.renderedMemories)],
    ['Revision notices', part => ids(part.revisionNotices)],
    ['Characters', part => part.characters],
  ];
  if (report.options.targetId) rows.push(
    ['Target before budget', part => part.target.reason],
    ['All target routes', part => ids(part.targetRoutes)]);
  const context = report.context;
  const budget = report.tokenBudget;
  if (budget) rows.push(['Estimated input tokens', part => part.inputTokens],
    ['Input tokens left', part => part.remainingInput]);
  const table = h('table', {},
    h('thead', {}, h('tr', {}, ...['Evidence', 'Current', context ? 'Context' : 'Unicode + cues'].map(t => h('th', {}, t)))),
    h('tbody', {}, ...rows.map(([label, value]) => h('tr', {},
      h('th', {}, label), h('td', {}, value(report.baseline)), h('td', {}, value(report.challenger))))));
  function capture(title, item) {
    if (!item) return h('div', {class: 'error'},
      'Required context exceeds the challenger budget even with automatic hits removed.');
    const editor = h('div');
    const open = h('button', {onClick: () => {
      open.disabled = true;
      replace(editor, laboratory(session, snapshotRecord(item.snapshot, item.prompt, item.controls), current));
    }}, 'Open ' + title + ' experiment');
    if (budget && title === 'Current' && !report.baseline.fitsTokens) {
      open.disabled = true;
      open.textContent = 'Current prompt exceeds the input budget';
    }
    return h('details', {}, h('summary', {}, title + ' prompt and experiment'),
      h('pre', {}, item.prompt),
      h('details', {}, h('summary', {}, 'Composition evidence'),
        h('pre', {}, pretty({inputs: item.inputs, rendering: item.rendering}))), open, editor);
  }
  function paths(row) {
    return row.paths.map(path => {
      if (path.channel === 'association') return path.edge + ' from ' + path.from;
      if (path.channel === 'work') return ids(path.workIds) + ' (' + ids(path.terms) + ')';
      return 'Query #' + path.rank;
    }).join(' / ');
  }
  const routeTable = context && h('details', {open: true},
    h('summary', {}, 'Candidate paths in final order'),
    h('p', {class: 'note'}, 'Paths show possible relevance. Shared sources can defer a result. '
      + 'A shared subject or source does not establish agreement.'),
    h('table', {}, h('thead', {}, h('tr', {}, ...['ID', 'Routes', 'Age boost', 'Shared roots deferred']
      .map(t => h('th', {}, t)))),
    h('tbody', {}, ...context.candidates.map(row => h('tr', {},
      h('td', {}, row.id), h('td', {}, paths(row)),
      h('td', {}, (100 * row.recencyBoost).toFixed(1) + '%'),
      h('td', {}, row.deferredForSharedRoots ? ids(row.rootsConsidered) : '-'))))));
  const packing = budget && h('div', {},
    h('p', {}, (budget.model || budget.provider + ' default') + ' / ' + budget.contextTokens
      + ' context - ' + budget.outputTokens + ' output - ' + budget.marginTokens
      + ' margin = ' + budget.inputLimit + ' input tokens'),
    h('p', {class: 'note'}, 'Provider estimates apply to the captured prompt and model. '
      + 'Pack again after changes. Estimator calls: ' + budget.estimatorCalls),
    budget.skippedPrefixes ? h('p', {class: 'note'}, 'Skipped ' + budget.skippedPrefixes
      + ' intermediate sizes to limit provider calls.') : null,
    h('details', {}, h('summary', {}, 'Packing attempts and revision notices'), h('pre', {}, pretty(budget.attempts))));
  return h('div', {}, packing, table, routeTable,
    h('div', {class: 'note'}, 'Lexical index matched the full scan. Added terms: ' + ids(report.expandedTerms)
      + '. Character counts include revision notices. ' + (report.tokenCountStatus || '')),
    h('details', {}, h('summary', {}, 'Scores, exclusions and cold index costs'), h('pre', {}, pretty(report))),
    capture('Current', data), capture('Challenger', data.challenger));
}


export function laboratoryPanel(session, readDraft) {
  const compare = h('input', {type: 'checkbox'});
  const aliases = h('input', {type: 'text', placeholder: '{"vet":"Miso cat"}', 'aria-label': 'Alias JSON'});
  const cue = h('input', {placeholder: 'Optional context cue', 'aria-label': 'Context cue'});
  const target = h('input', {placeholder: 'Example m000001', 'aria-label': 'Target ID'});
  const cap = h('input', {type: 'number', min: 1, placeholder: 'Character budget', 'aria-label': 'Challenger character budget'});
  const switches = [
    ['workCues', 'Use eligible work purposes'],
    ['associations', 'Follow one association'],
    ['recency', 'Favor recent records'],
    ['diversity', 'Defer repeated sources'],
  ].map(([name, label]) => ({name, label, input: h('input', {type: 'checkbox', 'aria-label': label})}));
  const tokenField = (label, value, min) => h('input', {type: 'number', min, step: 1, value,
    'aria-label': label, style: 'width:7em'});
  const windowSize = tokenField('Context tokens', '', 1);
  const output = tokenField('Output tokens', '1536', 1);
  const margin = tokenField('Margin tokens', '512', 0);
  const packWork = h('button', {onClick: () => inspect({workId: work.value || null}, true)}, 'Pack work');
  const packMessage = h('button', {onClick: () => inspect({text: message.value}, true)}, 'Pack message');
  const options = h('div', {hidden: true},
    h('div', {class: 'row'}, ...switches.map(({label, input}) => h('label', {}, input, ' ' + label))),
    h('div', {class: 'note'}, 'Any switch enables context ranking with up to 20 matches per channel.'),
    h('div', {class: 'note'}, 'Compare automatic retrieval for active work or a message. '
      + 'Each alias expands one query term. Cues always apply. Only the challenger uses these settings.'),
    h('label', {}, 'Aliases (JSON) ', aliases), h('div', {class: 'row'}, cue, target, cap),
    h('details', {}, h('summary', {}, 'Pack with the selected model tokenizer'),
      h('p', {class: 'note'}, 'Pack sends full prompts to the configured provider for token estimates. '
        + 'It can load the selected model. No response is generated. Leave context blank for the configured limit.'),
      h('div', {class: 'row'}, h('label', {}, 'Context ', windowSize), h('label', {}, 'Output ', output),
        h('label', {}, 'Margin ', margin), packWork, packMessage)));
  compare.addEventListener('change', () => { options.hidden = !compare.checked; });
  const composer = h('input', {type: 'checkbox'});
  const note = h('div', {class: 'note', role: 'status'});
  const work = h('select', {}, h('option', {value: ''}, 'Current selection'));
  const message = h('textarea', {rows: 3, placeholder: 'Hypothetical message to Buddy',
    style: 'width:100%;box-sizing:border-box'});
  const body = h('div', {});
  const file = h('input', {type: 'file', accept: '.json,application/json', hidden: true});
  let revision = 0;
  let pending = false;
  const refresh = h('button', {onClick: () => inspect({})}, 'List open work');
  const capture = h('button', {onClick: () => inspect({workId: work.value || null})}, 'Preview work');
  const simulate = h('button', {onClick: () => inspect({text: message.value})}, 'Preview message');
  const load = h('button', {onClick: () => file.click()}, 'Open saved snapshot');
  const close = h('button', {onClick: () => {
    revision++;
    replace(body);
    close.hidden = true;
    note.textContent = '';
    lock(false);
  }}, 'Close experiment');
  close.hidden = true;
  function lock(value) {
    for (const control of [refresh, capture, simulate, load, work, message, composer, compare, aliases, cue, target, cap,
      windowSize, output, margin, packWork, packMessage, ...switches.map(s => s.input)]) control.disabled = value;
  }
  function show(record, label, evidence) {
    const mine = ++revision;
    close.hidden = false;
    note.className = 'note';
    note.textContent = label;
    replace(body, evidence ? h('details', {}, h('summary', {}, 'Retrieval and composition evidence'),
      h('pre', {}, pretty(evidence))) : null, laboratory(session, record, () => revision === mine));
  }
  async function inspect(payload, pack = false) {
    if (pending || !close.hidden) return;
    pending = true;
    lock(true);
    try {
      if (compare.checked && Object.keys(payload).length) {
        payload.comparison = {aliases: JSON.parse(aliases.value.trim() || '{}'), cue: cue.value};
        if (target.value.trim()) payload.comparison.targetId = target.value.trim();
        if (cap.value) payload.comparison.maxCharacters = Number(cap.value);
        for (const {name, input} of switches) if (input.checked) payload.comparison[name] = true;
      }
      if (composer.checked && Object.keys(payload).length) payload.composer = readDraft();
      if (pack) {
        if (!output.value || !margin.value) throw new Error('Enter output and margin token counts.');
        payload.budget = {outputTokens: Number(output.value), marginTokens: Number(margin.value)};
        if (windowSize.value) payload.budget.contextTokens = Number(windowSize.value);
      }
      const data = await act(session, note, pack ? 'aiBuddy.intervene' : 'aiBuddy.read', {
        capability: pack ? 'aiBuddy.debug.laboratory.pack@1' : 'aiBuddy.debug.laboratory.source@1', payload});
      if (data.openWork) {
        replace(work, h('option', {value: ''}, 'Current selection'), ...data.openWork.map(item =>
          h('option', {value: item.id}, item.id + ' / ' + item.kind + ' / ' + (item.purpose || item.state))));
        note.textContent = data.openWork.length + ' open work items.';
      } else if (!data.available) note.textContent = data.reason;
      else if (data.comparison) {
        const mine = ++revision;
        close.hidden = false;
        note.textContent = (data.workId || 'Hypothetical input') + ' / ' + data.observedAt
          + (data.snapshot.composerDraft ? ' / Composer draft' : ' / Active configuration');
        replace(body, retrievalComparison(session, data, () => mine === revision));
      } else show(snapshotRecord(data.snapshot, data.prompt, data.controls),
        (data.workId || 'Hypothetical input') + ' / ' + data.observedAt
          + (data.snapshot.composerDraft ? ' / Composer draft' : ' / Active configuration'),
        {configurationSha256: data.configurationSha256, inputs: data.inputs, rendering: data.rendering});
    } catch (error) { note.className = 'error'; note.textContent = error.message || error.code; }
    finally { pending = false; lock(!close.hidden); }
  }
  file.addEventListener('change', async () => {
    const selected = file.files?.[0];
    file.value = '';
    if (!selected || pending || !close.hidden) return;
    pending = true;
    lock(true);
    try {
      const data = JSON.parse(await selected.text());
      if (typeof data?.snapshot?.digest !== 'string' || !/^[a-f0-9]{64}$/.test(data.snapshot.digest)
          || typeof data.snapshot.provider !== 'string' || !Array.isArray(data.snapshot.offered)
          || typeof data.snapshot.kind !== 'string' || typeof data.snapshot.recall !== 'boolean'
          || typeof data.snapshot.moves !== 'boolean') {
        throw new Error('Choose a saved snapshot experiment. Historical drafts open in their original record.');
      }
      const record = snapshotRecord(data.snapshot, data.prompt, data.controls, data.count);
      validateExperiment(data, record);
      record.experimentalModel = data.experimentalModel;
      show(record, 'Saved snapshot / ' + selected.name + ' / permissions from file', data.snapshot);
    } catch (error) { note.className = 'error'; note.textContent = error.message; }
    finally { pending = false; lock(!close.hidden); }
  });
  return h('section', {}, h('h2', {}, 'Inference Laboratory'),
    h('div', {class: 'note'}, 'Preview fresh work or try a message without sending it. Preview never calls a model.'),
    readDraft ? h('label', {}, composer, ' Use unapplied Prompt Composer draft') : null,
    h('label', {}, compare, ' Compare retrieval'), options,
    h('div', {class: 'row'}, refresh, work, capture), message,
    h('div', {class: 'row'}, simulate, load, file, close), note, body);
}

/** Only read on request, and ignore completions belonging to a closed viewer. */
function decisionTrail(session, id, current, open) {
  const target = h('input', {'aria-label': 'Memory or experience ID', placeholder: 'Optional m000001 or e000001'});
  const request = h('input', {type: 'number', min: 0, step: 1, value: '0', 'aria-label': 'Recall number'});
  const note = h('span', {class: 'note'});
  const result = h('div');
  const inspect = h('button', {onclick: async () => {
    const payload = {id, targetId: target.value.trim() || null, recall: Number(request.value)};
    inspect.disabled = true;
    replace(result);
    try {
      const trail = await act(session, note, 'aiBuddy.read', {capability: 'aiBuddy.debug.trail@1', payload});
      if (!current()) return;
      const link = key => h('button', {onclick: () => open(key)}, key);
      const links = new Set([trail.inferenceId, trail.workId, trail.workOrigin?.inferenceId,
        trail.previousWorkAttempt, trail.nextWorkAttempt, ...(trail.workAttempts || []), ...(trail.workOrigin?.sourceIds || []),
        ...(trail.recordOrigin?.sourceIds || []), ...(trail.recordOrigin?.sourceExperienceIds || []),
        ...(Array.isArray(trail.primaryMaterialIds) ? trail.primaryMaterialIds : []),
        ...(Array.isArray(trail.frozenInputs) ? trail.frozenInputs : []),
        ...(Array.isArray(trail.delivery) ? trail.delivery.map(row => row.experienceId) : [])]);
      links.delete(id);
      const lookup = trail.lookup;
      const summary = lookup ? [lookup.targetId, lookup.basis, lookup.reason,
        lookup.eligibleRank ? 'rank ' + lookup.eligibleRank : null].filter(Boolean).join(' | ') : trail.reason;
      replace(result,
        h('p', {}, [trail.inferenceId, trail.state, trail.workKind, summary].filter(Boolean).join(' | ')),
        h('div', {class: 'row'}, ...[...links].filter(Boolean).slice(0, 24).map(link)),
        lookup ? h('pre', {}, pretty(lookup)) : null,
        ...[['Work and frozen inputs', ['recordOrigin', 'workOrigin', 'workPurposeNow', 'frozenInputs', 'primaryMaterialIds', 'additionalInputsNow', 'times', 'supersededBy']],
            ['Selection and rendering', ['preparation', 'recordedAutomaticHits', 'exposure', 'coverage', 'targetRoutes']],
            ['Submission and response', ['built', 'submitted', 'submissionEdited', 'generated', 'finalOutput', 'outputEdited', 'interventions', 'thinkingSource', 'interpretedThinking']],
            ['Recall after generation', ['recallReceipt', 'recallsAfterGeneration']],
            ['Effects, delivery and save', ['committedEffects', 'delivery', 'save']]]
          .map(([label, fields]) => h('details', {}, h('summary', {}, label),
            h('pre', {}, pretty(Object.fromEntries(fields.map(key => [key, trail[key]])))))),
        h('p', {class: 'note'}, trail.limits),
        h('details', {}, h('summary', {}, 'Full decision trail'), h('pre', {}, pretty(trail))));
    } catch (error) {
      if (current() && !note.textContent) note.textContent = error.message || 'Trail unavailable';
    }
    finally { inspect.disabled = false; }
  }}, 'Inspect decision');
  return h('details', {}, h('summary', {}, 'Decision trail and missing memories'),
    h('p', {class: 'note'}, 'Enter a target ID to explain selection. Use 0 for preparation or 1 for the first recall.'),
    h('div', {class: 'row'}, target, request, inspect, note), result);
}

/**
 * Shows one stored record, loaded on demand from AI Buddy state (aiBuddy.read).
 * Only the open record is held; Close (or opening another) releases it.
 */
export function recordViewer(session) {
  const title = h('h2', {}, 'Record');
  const note = h('span', {class: 'note'});
  const body = h('div', {id: 'record-body'});
  const close = h('button', {id: 'record-close'}, 'Close');
  const element = h('section', {class: 'viewer hidden', id: 'record-viewer'}, h('div', {class: 'row'}, title, h('span', {class: 'spacer'}), note, close), body);
  let request = 0;
  const release = () => { request++; replace(body); element.classList.add('hidden'); };
  close.addEventListener('click', release);
  async function open(id) {
    const mine = ++request;
    element.classList.remove('hidden');
    title.textContent = 'Record ' + id;
    replace(body, h('div', {class: 'note'}, 'loading...'));
    element.scrollIntoView?.({block: 'nearest'});
    let record;
    try {
      record = await act(session, note, 'aiBuddy.read', {capability: 'aiBuddy.debug.record.describe@1', payload: {id}});
    } catch { if (mine === request) replace(body); return; }
    if (mine !== request) return;
    const view = recordView(record);
    if (view.kind === 'missing') { replace(body, h('div', {class: 'note'}, 'No such record.')); return; }
    replace(body,
      view.meta.length ? h('dl', {}, ...view.meta.flatMap(([name, value]) => [h('dt', {}, name), h('dd', {}, value)])) : null,
      ...view.sections.map(section => [h('h3', {}, section.title), h('pre', {}, section.text)]),
      laboratory(session, record, () => mine === request),
      decisionTrail(session, id, () => mine === request, open),
      h('details', {}, h('summary', {}, 'Full record (JSON)'), h('pre', {}, pretty(view.json))));
  }
  return {element, open};
}

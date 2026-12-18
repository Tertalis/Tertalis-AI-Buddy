// file: tests/first_party/applications/aiBuddy/ui.test.mjs ; version: 17
import {laboratoryPanel, recordViewer, validateExperiment} from '../../../../first-party/applications/aiBuddy/pack/ui/panels/records.mjs';
import test from 'node:test';
import assert from 'node:assert/strict';
import {sameDefinition, rebaseDraft, promptComposer} from '../../../../first-party/applications/aiBuddy/pack/ui/panels/promptComposer.mjs';
import {tools} from '../../../../first-party/applications/aiBuddy/pack/ui/panels/tools.mjs';
import {conversation} from '../../../../first-party/applications/aiBuddy/pack/ui/panels/conversation.mjs';
import {readFileSync, readdirSync} from 'node:fs';
import {breakpointModel, connectionLabel, inferencePerformance, inferenceSummary, INTERVENTIONS, lifecycleText, loopBadges, modelChoices, openWork, parsePayload, READS, recordView, splitRecordIds} from '../../../../first-party/applications/aiBuddy/pack/ui/model.mjs';

const UI = new URL('../../../../first-party/applications/aiBuddy/pack/ui/', import.meta.url);
const PACK = new URL('../../../../first-party/applications/aiBuddy/pack/', import.meta.url);

test('draft presence signals immediately, renews without text, clears after send and restores on failure', async () => {
  const saved = Object.fromEntries(['document', 'Node', 'window', 'setInterval', 'clearInterval'].map(key => [key, globalThis[key]]));
  const elements = new Map(), timers = new Map(), calls = [], page = new Map();
  let stateListener, timerId = 0, failSend = false, rejectPending;
  class Element {
    constructor() { this.value = ''; this.listeners = new Map(); this.children = []; this.scrollHeight = this.scrollTop = this.clientHeight = 0; }
    addEventListener(name, callback) { this.listeners.set(name, callback); }
    setAttribute(name, value) { elements.set(value, this); }
    append(child) { this.children.push(child); }
    replaceChildren() { this.children = []; }
  }
  Object.assign(globalThis, {
    Node: Element,
    document: {createElement: () => new Element(), createTextNode: text => text},
    window: {addEventListener: (name, callback) => page.set(name, callback)},
    setInterval: (callback, ms) => { assert.equal(ms, 10000); timers.set(++timerId, callback); return timerId; },
    clearInterval: id => timers.delete(id),
  });
  try {
    const session = {
      tracks: {watch: (_name, callback) => callback(null)},
      onState: callback => { stateListener = callback; callback('connected'); },
      invoke: (target, args) => {
        calls.push([target, args]);
        if (target === 'aiBuddy.say' && args.text === 'pending A') {
          return new Promise((_resolve, reject) => { rejectPending = reject; });
        }
        return target === 'aiBuddy.say' && failSend ? Promise.reject(Error('failed')) : Promise.resolve();
      },
    };
    conversation(session);
    const input = elements.get('say-text');
    input.value = 'private unfinished draft'; input.listeners.get('input')();
    assert.equal(calls.length, 1); assert.equal(calls[0][1].active, true);
    assert.deepEqual(Object.keys(calls[0][1]).sort(), ['active', 'clientId']);
    for (let n = 0; n < 100; n++) input.listeners.get('input')();
    assert.equal(calls.length, 1, 'keystrokes must not flood the bridge');
    for (const renew of timers.values()) renew();
    assert.equal(calls.length, 2);
    stateListener('connected'); assert.equal(calls.length, 3);
    await input.listeners.get('keydown')({key: 'Enter', shiftKey: false, preventDefault() {}});
    // The key handler launches the async send; flush its completion.
    await Promise.resolve(); await Promise.resolve();
    assert.equal(calls.at(-1)[1].active, false); assert.equal(timers.size, 0);
    input.value = 'retry draft'; input.listeners.get('input')(); failSend = true;
    input.listeners.get('keydown')({key: 'Enter', shiftKey: false, preventDefault() {}});
    await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
    assert.equal(input.value, 'retry draft'); assert.equal(timers.size, 1);
    page.get('pagehide')(); assert.equal(calls.at(-1)[1].active, false); assert.equal(timers.size, 0);
    page.get('pageshow')(); assert.equal(calls.at(-1)[1].active, true);
    input.value = ''; input.listeners.get('input')(); assert.equal(calls.at(-1)[1].active, false);
    input.value = 'pending A'; input.listeners.get('input')();
    input.listeners.get('keydown')({key: 'Enter', shiftKey: false, preventDefault() {}});
    input.value = 'newer B'; input.listeners.get('input')();
    rejectPending(Error('failed A'));
    await Promise.resolve(); await Promise.resolve();
    assert.equal(input.value, 'newer B');
    assert.equal(elements.get('Unsent message').value, 'pending A');
    assert.equal(timers.size, 1);
    for (const renew of timers.values()) renew();
    assert.equal(calls.at(-1)[1].active, true);
  } finally { Object.assign(globalThis, saved); }
});

test('loop badges and labels', () => {
  assert.deepEqual(loopBadges(null), [['starting', 'muted']]);
  assert.deepEqual(loopBadges({busy: true, breakpoints: true}), [['working', 'live'], ['breakpoints on', 'warn']]);
  assert.deepEqual(loopBadges({quiescent: true, paused: true}), [['quiescent', 'warn']]);
  assert.match(connectionLabel('unauthorized'), /newest launch link/);
  assert.equal(lifecycleText({buddy: {lifecycle: {state: 'resting', reason: 'tired'}}}), 'resting (tired)');
  assert.deepEqual(openWork({}), []);
});
test('breakpoint model maps phases to the right action', () => {
  assert.equal(breakpointModel(null), null);
  const prompt = breakpointModel({pauseId: 'p1', phase: 'prompt', inferenceId: 'i1', text: 'P'});
  assert.equal(prompt.prompt, true); assert.equal(prompt.text, 'P'); assert.equal(prompt.canAccept, false);
  assert.equal('replaceTarget' in prompt, false, 'Continue sends an edited prompt; there is no Replace button');
  const output = breakpointModel({pauseId: 'p2', phase: 'output', inferenceId: 'i1', text: null});
  assert.equal(output.output, true); assert.equal(output.text, ''); assert.equal(output.hasReply, false);
  const invalid = breakpointModel({pauseId: 'p3', phase: 'output', inferenceId: 'i1', text: 'x', formatError: 'bad'});
  assert.equal(invalid.canAccept, true); assert.equal(invalid.title, 'Invalid response - no actions applied');
  const replied = breakpointModel({pauseId: 'p4', phase: 'output', inferenceId: 'i1', text: 'R',
    followUp: [{role: 'user', content: 'Why?'}, {role: 'assistant', content: 'Because.'}]});
  assert.equal(replied.hasReply, true); assert.equal(replied.conversation, '--- You ---\nWhy?\n--- Model ---\nBecause.');
  const asking = breakpointModel({pauseId: 'p5', phase: 'follow-up', inferenceId: 'i1', text: '',
    conversation: [{role: 'user', content: 'PROMPT'}, {role: 'assistant', content: 'R'}]});
  assert.equal(asking.followUp, true); assert.equal(asking.title, 'Follow up - message to the model about its response');
  assert.equal(asking.conversation, '--- Prompt ---\n(6 characters, as sent)\n--- Model ---\nR');
});
test('inference summary and payload parsing', () => {
  assert.deepEqual(inferenceSummary({id: 'i1', state: 'completed', durationNs: 1.5e9, workId: 'w1', purpose: 'task', promptEdited: true, outputEdited: false, at: 'T'}),
    {id: 'i1', state: 'completed', seconds: '1.50 s', workId: 'w1', purpose: 'task', edits: ['prompt edited'], error: null, at: 'T'});
  assert.equal(parsePayload('  '), null);
  assert.deepEqual(parsePayload('{"a": 1}'), {a: 1});
  assert.throws(() => parsePayload('[1]'), SyntaxError);
  assert.throws(() => parsePayload('{'), SyntaxError);
});
test('tool lists match the bridge allow-lists', () => {
  const bridge = readFileSync(new URL('../../../../first-party/applications/aiBuddy/host/frontendBridge.py', import.meta.url), 'utf8');
  for (const [capability] of [...READS, ...INTERVENTIONS]) assert.ok(bridge.includes('"' + capability + '"'), capability);
});

test('generation performance preserves zero, missing and invalid evidence', () => {
  assert.equal(inferencePerformance({}).first, '\u2014');
  assert.equal(inferencePerformance({}).rate, '\u2014');
  const zero = inferencePerformance({metrics: {firstGenerationNs: 0, tokensPerSecond: 0}});
  assert.equal(zero.first, '0.00 s');
  assert.equal(zero.rate, '0.00 tok/s');
  assert.equal(inferenceSummary({durationNs: 0}).seconds, '0.00 s');
  for (const value of [-1, NaN, Infinity, '10', null, true]) {
    const invalid = inferencePerformance({metrics: {firstGenerationNs: value, tokensPerSecond: value}});
    assert.equal(invalid.first, '\u2014');
    assert.equal(invalid.rate, '\u2014');
  }
  const measured = inferencePerformance({metrics: {firstGenerationNs: 1.25e9, tokensPerSecond: 40}});
  assert.match(measured.label, /1.25 s.*40.00 tok\/s/);
  assert.match(measured.title, /excludes model loading/);
});

test('record details identify composition and metric provenance', () => {
  const record = recordView({id: 'i000001', metrics: {firstGenerationNs: 2e9, tokensPerSecond: 30,
    firstGenerationKind: 'reasoning', throughputSource: 'provider'},
    rendering: {root: 'active', configurationSha256: 'digest', sections: ['situation', 'actions']}});
  assert.ok(record.meta.some(([key, value]) => key === 'time to generation (observed)' && value === '2.00 s'));
  assert.ok(record.meta.some(([key, value]) => key === 'speed source' && value === 'provider'));
  assert.ok(record.meta.some(([key, value]) => key === 'configuration SHA-256' && value === 'digest'));
});

test('invalid thought framing exposes repair state and explicit thought is separate from actions', () => {
  const invalid = breakpointModel({phase: 'output', pauseId: 'p1', text: 'invalid', formatError: 'Missing thinking'});
  assert.equal(invalid.formatError, 'Missing thinking');
  assert.match(invalid.title, /no actions applied/);
  const view = recordView({id: 'i000001', resultContract: 'aibuddy.result.tags@7',
    interpretation: {contract: 'aibuddy.result.tags@7', thinking: 'Consider the latest experience.', actionText: '<say>Hello</say>'}});
  assert.deepEqual(view.sections.map(item => item.title), ['Explicit thinking', 'Action suffix']);
  assert.equal(view.sections[0].text, 'Consider the latest experience.');
  const failed = recordView({id: 'i000001', formatError: 'Unclosed thinking'});
  assert.match(failed.sections[0].title, /no actions applied/);
});
test('every UI module is declared, and sources stay text-only and ASCII', () => {
  const manifest = JSON.parse(readFileSync(new URL('manifest.json', PACK), 'utf8'));
  const declared = new Set(manifest.codeEntries.map(entry => entry.source));
  const files = [...readdirSync(UI).filter(name => name.endsWith('.mjs')).map(name => 'ui/' + name),
    ...readdirSync(new URL('panels/', UI)).filter(name => name.endsWith('.mjs')).map(name => 'ui/panels/' + name)];
  for (const file of files) {
    assert.ok(declared.has(file), file + ' is not declared');
    const source = readFileSync(new URL(file, PACK), 'utf8');
    assert.doesNotMatch(source, /innerHTML|outerHTML|insertAdjacentHTML|localStorage|sessionStorage|document\.cookie|console\.|eval\(/, file);
    assert.doesNotMatch(source, /[^\x00-\x7F]/, file + ' must be ASCII');
  }
});

test('record ids in diagnostics become references', () => {
  assert.deepEqual(splitRecordIds('inference i000012 for w000003 done'),
    [{text: 'inference '}, {id: 'i000012'}, {text: ' for '}, {id: 'w000003'}, {text: ' done'}]);
  assert.deepEqual(splitRecordIds('no ids here 1234567'), [{text: 'no ids here 1234567'}]);
});
test('inference records show what was sent and received, and developer edits', () => {
  const plain = recordView({id: 'i000001', state: 'completed', builtPrompt: 'P', prompt: 'P', submittedPrompt: 'P', generatedOutput: 'O', rawOutput: 'O', timing: {durationNs: 2e9}});
  assert.deepEqual(plain.sections.map(section => section.title), ['Sent to the model', 'Received from the model']);
  assert.ok(plain.meta.some(([name, value]) => name === 'duration' && value === '2.00 s'));
  const edited = recordView({id: 'i000002', builtPrompt: 'P', prompt: 'E', submittedPrompt: 'E', generatedOutput: 'O', rawOutput: 'R'});
  assert.deepEqual(edited.sections.map(section => section.text), ['E', 'P', 'O', 'R']);
  const prepared = recordView({id: 'i000003', state: 'prepared', builtPrompt: 'P', prompt: 'P'});
  assert.deepEqual(prepared.sections.map(section => section.title), ['Prompt (not sent yet)']);
  assert.equal(recordView({id: 'w000001'}).kind, 'record');
  assert.equal(recordView(null).kind, 'missing');
});

test('the model selector appears only for the managed server', () => {
  assert.equal(modelChoices(null), null);
  assert.equal(modelChoices({mode: 'external', models: []}), null);
  assert.deepEqual(modelChoices({mode: 'managed', selected: 'B', models: [{name: 'A', contextWindowTokens: 4096}, {name: 'B'}]}),
    {selected: 'B', options: [{name: 'A', label: 'A (4096 tokens)'}, {name: 'B', label: 'B'}]});
});

test('rule-based play: rule pauses are labelled and moves name their rule', async () => {
  const {breakpointModel, gameMoveLines, loopBadges} = await import('../../../../first-party/applications/aiBuddy/pack/ui/model.mjs');
  const rule = breakpointModel({pauseId: 'p1', phase: 'prompt', inferenceId: 'i000003', reason: 'rule', text: 'prompt'});
  assert.equal(rule.rule, true);
  assert.equal(rule.title, 'Rule work: About to run inference');
  assert.equal(breakpointModel({pauseId: 'p2', phase: 'output', inferenceId: 'i1', text: 'x'}).title, 'Response received, not yet acted on');
  assert.deepEqual(gameMoveLines({moves: [
    {op: 'reveal', row: 3, column: 4, ruleName: 'opening', ruleMatched: true, outcome: 'revealed 9 cells'},
    {op: 'flag', row: 1, column: 1, ruleName: 'corner one', ruleMatched: false, outcome: 'flagged'},
    {op: 'reveal', row: 2, column: 2, outcome: 'revealed 1 cell'},
  ]}), ["reveal 3,4 by rule 'opening' [pattern fits]: revealed 9 cells",
        "flag 1,1 by rule 'corner one' [pattern does NOT fit]: flagged", 'reveal 2,2: revealed 1 cell']);
  assert.deepEqual(gameMoveLines(null), []);
  assert.deepEqual(loopBadges({ruleBreakpoints: true}), [['idle', 'muted'], ['rule breakpoints on', 'muted']]);
});


test('preview controls request read-only current or specific work and expose frozen/fresh outcomes', async () => {
  const saved = {document: globalThis.document, Node: globalThis.Node};
  const elements = new Map(), calls = [];
  class Element {
    constructor() { this.value = ''; this.disabled = false; this.children = []; this.listeners = new Map(); }
    addEventListener(name, callback) { this.listeners.set(name, callback); }
    setAttribute(name, value) { if (name === 'id') elements.set(value, this); }
    append(child) { this.children.push(child); }
    replaceChildren(...children) { this.children = children; }
  }
  Object.assign(globalThis, {Node: Element, document: {
    createElement: () => new Element(), createTextNode: text => text,
  }});
  try {
    let overflow = false;
    tools({invoke: async (target, args) => {
      calls.push([target, args]);
      if (overflow) throw Object.assign(Error('cannot represent'), {code: 'invalid-result'});
      const fresh = !!args.payload.workId;
      return {
        available: true, mode: fresh ? 'fresh-current-state' : 'frozen', workId: 'w1', inferenceId: 'i1',
        activeConfiguration: {revision: 2}, openWork: [{id: 'w1', kind: 'task', purpose: 'Experiment'}],
        rendering: {configurationRevision: fresh ? 2 : 1, configurationSha256: 'abc'},
        prompt: fresh ? 'new text' : 'frozen text', characters: 10, modelTokens: null,
      };
    }});
    const button = elements.get('prompt-preview-run'), selection = elements.get('prompt-preview-work');
    const text = elements.get('prompt-preview-text'), note = elements.get('prompt-preview-note');
    const running = button.listeners.get('click')();
    assert.equal(button.disabled, true);
    await running;
    assert.equal(button.disabled, false);
    assert.deepEqual(calls[0], ['aiBuddy.read', {capability: 'aiBuddy.debug.prompt.preview@1', payload: {}}]);
    assert.equal(text.textContent, 'frozen text');
    assert.match(note.textContent, /Frozen i1.*active revision 2.*revision 1/);
    assert.equal(selection.children.length, 2);
    selection.value = 'w1';
    await button.listeners.get('click')();
    assert.deepEqual(calls[1][1].payload, {workId: 'w1'});
    assert.equal(text.textContent, 'new text');
    assert.match(note.textContent, /Fresh current-state render of w1/);
    overflow = true;
    await button.listeners.get('click')();
    assert.equal(text.textContent, '');
    assert.match(note.textContent, /\/prompt-preview w1/);
  } finally { Object.assign(globalThis, saved); }
});

const composerFixture = (patch = {}, definitions = {}) => ({
  identity: {configurationSha256: 'digest0123456789', revision: 1, applicationRunId: 'run', activationToken: 'token'},
  diskDefinitions: {templates: {active: ['old text', {ref: 'p'}]}, parts: {p: 'original', q: 'q'}, phrases: {}, ...definitions},
  diskConfiguration: {editorEnabled: true, definitionSources: {templates: {active: 'template'}, parts: {p: 'parts', q: 'parts'}, phrases: {}}, files: {}},
  activeConfiguration: {composerMasks: {templates: [], parts: [], phrases: []}},
  appliedOverrides: {templates: {}, parts: {}, phrases: {}, ...patch},
  savedOverrides: {templates: {}, parts: {}, phrases: {}},
  editorFile: {path: "prompt-editor.local.json5", state: "missing", matchesAccepted: true, safePath: true},
  facts: ['hasSteps'], dataSources: ['situation'], openWork: [],
});

test('composer rebase keeps unrelated active edits and discloses conflicting replacements and resets', () => {
  const prior = composerFixture({parts: {p: 'old applied'}});
  const local = {templates: {}, parts: {r: 'local addition'}, phrases: {}};
  const latest = composerFixture({parts: {p: 'new applied', q: 'unrelated active'}});
  const result = rebaseDraft(prior, local, latest);
  assert.deepEqual(result.conflicts, ['parts.p']);
  assert.deepEqual(result.merged.parts, {q: 'unrelated active', r: 'local addition'});
  assert.equal(sameDefinition({a: 1, b: 2}, {b: 2, a: 1}), true);
  assert.equal(sameDefinition(['a', 'b'], ['b', 'a']), false);
  const ownName = JSON.parse('{"__proto__":"local"}');
  const unusual = rebaseDraft(prior, {...prior.appliedOverrides, parts: ownName}, prior);
  assert.equal(Object.hasOwn(unusual.merged.parts, '__proto__'), true);
  assert.equal(unusual.merged.parts.__proto__, 'local');
  assert.equal(Object.getPrototypeOf(unusual.merged.parts), Object.prototype);
});

function installPanelDom() {
  const saved = Object.fromEntries(['document', 'Node', 'confirm'].map(key => [key, globalThis[key]]));
  class Element {
    constructor(tag) {
      this.tag = tag; this.children = []; this.listeners = new Map(); this.attributes = {};
      this.classList = {add() {}, remove() {}};
      this.value = ''; this.disabled = false; this.textContent = '';
    }
    append(child) { this.children.push(child); }
    replaceChildren() { this.children = []; }
    addEventListener(name, callback) { this.listeners.set(name, callback); }
    setAttribute(name, value) { this.attributes[name] = value; }
    get valueAsNumber() { return Number(this.value); }
    checkValidity() { return true; }
    querySelectorAll() { return this.all(e => ['input', 'textarea', 'select', 'button'].includes(e.tag)); }
    all(predicate) {
      return (predicate(this) ? [this] : []).concat(
        this.children.flatMap(child => child instanceof Element ? child.all(predicate) : []));
    }
  }
  Object.assign(globalThis, {Node: Element, confirm: () => true, document: {createElement: tag => new Element(tag), createTextNode: text => text}});
  return saved;
}

test('composer typing/reordering, applying and retrying reconciliation without rewriting', async () => {
  const saved = installPanelDom();
  try {
    const calls = [];
    const fixture = composerFixture();
    let reconcileAttempts = 0;
    const session = {invoke: async (target, args) => {
      calls.push([target, structuredClone(args)]);
      if (args.capability.endsWith('describe@1')) return structuredClone(fixture);
      if (args.capability.endsWith('preview@1')) return {available: false, reason: 'No existing work', openWork: []};
      if (args.capability.endsWith('apply@1')) {
        fixture.appliedOverrides = structuredClone(args.payload.overrides);
        fixture.identity = {...fixture.identity, revision: 2, activationToken: 'applied'};
        return fixture.identity;
      }
      if (args.capability.endsWith('save@1')) return {editorSha256: 'written', mode: 'save'};
      if (args.capability.endsWith('reconcileSave@1')) {
        reconcileAttempts++;
        if (reconcileAttempts === 1) throw Error('reconciliation unavailable');
        fixture.savedOverrides = fixture.appliedOverrides;
        fixture.appliedOverrides = {templates: {}, parts: {}, phrases: {}};
        fixture.identity = {...fixture.identity, activationToken: 'saved'};
        return fixture.identity;
      }
      throw Error('Unexpected capability');
    }};
    const panel = promptComposer(session);
    const byId = id => panel.all(e => e.attributes.id === id)[0];
    const click = element => element.listeners.get('click')();
    await click(byId('composer-load'));
    const text = panel.all(e => e.tag === 'textarea' && e.attributes['aria-label'] === 'Text')[0];
    text.listeners.get('input')({target: {value: 'edited before moving'}});
    await click(panel.all(e => e.tag === 'button' && e.children.includes('Down'))[0]);
    await click(byId('composer-preview'));
    assert.equal(calls.length, 2);
    assert.deepEqual(calls[1], ['aiBuddy.read', {capability: 'aiBuddy.debug.prompt.composer.preview@1',
      payload: {expected: fixture.identity, overrides: {templates: {active: [{ref: 'p'}, 'edited before moving']}, parts: {}, phrases: {}}}}]);
    assert.deepEqual(fixture.diskDefinitions.templates.active, ['old text', {ref: 'p'}]);
    assert.equal(byId('composer-save').disabled, true, 'unsaved draft cannot be saved directly');
    await click(byId('composer-apply'));
    assert.equal(byId('composer-save').disabled, false);
    await click(byId('composer-save'));
    assert.match(byId('composer-note').textContent, /write completed, but active reconciliation failed/i);
    assert.ok(byId('composer-reconcile-save'));
    await click(byId('composer-reconcile-save'));
    assert.equal(calls.filter(([, args]) => args.capability.endsWith('.save@1')).length, 1);
    assert.equal(reconcileAttempts, 2);
    assert.match(byId('composer-note').textContent, /Saved editor file and active configuration reconciled/);
    assert.equal(byId('composer-reconcile-save'), undefined);
  } finally { Object.assign(globalThis, saved); }
});

test('Laboratory drafts survive runs, reset to source and never modify ordinary replay', async () => {
  const saved = installPanelDom();
  try {
    const record = {id: 'i000001', submittedPrompt: 'original', submittedPromptSha256: 'digest',
      generatedOutput: 'source', replayOptions: {temperature: 0.6, seed: 42}};
    const calls = [];
    const viewer = recordViewer({invoke: async (target, args) => {
      if (target === 'aiBuddy.read') return record;
      calls.push(structuredClone(args));
      if (calls.length === 4) throw Error('Provider failed');
      return {output: 'raw ' + calls.length, optionsSource: 'recorded', options: {},
        usage: {prompt_tokens: 0, completion_tokens: 9}, metrics: {tokensPerSecond: 12.5},
        originalPreview: {status: 'parsed', contract: 'aibuddy.result.tags@7',
          actions: [], warnings: [], thinking: 'original thought'}, preview: {
        status: 'parsed', contract: 'aibuddy.result.tags@7', thinking: 'private draft', warnings: [],
        actions: [{tag: 'say', value: 'sample', ignoredBecause: 'Not offered'}],
      }};
    }});
    await viewer.open(record.id);
    const find = tag => viewer.element.all(e => e.tag === tag);
    const click = label => find('button').find(e => e.children.includes(label)).listeners.get('click')();
    await click('Edit experiment');
    const [prompt] = find('textarea');
    const [temperature, , seed] = find('input');
    assert.equal(prompt.value, 'original');
    prompt.value = 'draft';
    temperature.value = '0';
    seed.value = '';
    await click('Run experiment');
    assert.ok(find('strong').some(e => e.children.includes('<say> · Ignored · Not offered')));
    assert.ok(find('pre').some(e => e.children.includes('private draft')));
    assert.ok(find('pre').some(e => e.children.includes('original thought')));
    assert.ok(find('span').some(e => e.children.includes('12.50 tok/s')));
    assert.ok(find('td').some(e => e.children.includes('0')));
    assert.ok(find('td').some(e => e.children.includes('—')));
    assert.equal(calls[0].capability, 'aiBuddy.debug.laboratory.experiment@1');
    assert.deepEqual(calls[0].payload.overrides, {temperature: 0, seed: null});
    assert.equal(calls[0].payload.prompt, 'draft');
    await click('Replay submitted prompt');
    assert.deepEqual(calls[1].payload, {id: record.id, submittedPromptSha256: 'digest'});
    assert.equal(prompt.value, 'draft');
    await click('Reset draft');
    assert.equal(prompt.value, 'original');
    assert.equal(seed.valueAsNumber, 42);
    await click('Run experiment');
    assert.deepEqual(calls[2].payload.overrides, {});
    const [left, right] = find('select');
    assert.equal(left.value, '0');
    assert.equal(right.value, '3');
    left.value = '1';
    left.listeners.get('change')();
    const visible = value => find('pre').some(e => e.children.includes(value));
    assert.ok(visible('raw 1') && visible('raw 3') && visible('draft'));
    assert.ok(!visible('raw 2'));
    await click('Run experiment');
    assert.ok(visible('raw 1') && visible('raw 3'));
    await click('Clear runs');
    assert.equal(find('select').length, 0);
    assert.ok(!visible('raw 1'));
    assert.equal(find('textarea')[0], prompt);
    await click('Close');
    assert.equal(find('textarea').length, 0);
  } finally { Object.assign(globalThis, saved); }
});

test('Laboratory files are tied to the submission and contain only valid controls', () => {
  const source = {id: 'i000001', submittedPromptSha256: 'digest', provider: 'llama', model: 'one'};
  const data = {format: 'aiBuddy.experiment@1', source, prompt: 'draft', count: 2,
    controls: {seed: 0, temperature: 0, topP: 1, topK: null, minP: 0, repeatPenalty: 1,
      maxTokens: 42, timeoutSeconds: 30}};
  validateExperiment(data, source);
  for (const change of [{format: 'aiBuddy.results@1'}, {prompt: ' '}, {count: 0}, {count: 51}, {count: 2.5},
    {source: {...source, model: 'two'}}, {source: {...source, submittedPromptSha256: 'other'}},
    {controls: {...data.controls, topP: 2}}, {controls: {...data.controls, extra: true}}]) {
    assert.throws(() => validateExperiment({...data, ...change}, source));
  }
});

test('Laboratory loads without generating, runs serially and stops on failure, stop or close', async () => {
  const saved = installPanelDom();
  try {
    const source = {id: 'i000001', submittedPromptSha256: 'digest', provider: 'llama', model: 'one'};
    const record = {...source, submittedPrompt: 'original', generatedOutput: 'source', replayOptions: {seed: 22}};
    const data = {format: 'aiBuddy.experiment@1', source, prompt: 'loaded', count: 3,
      controls: {seed: null, temperature: 0, topP: null, topK: null, minP: null, repeatPenalty: null,
        maxTokens: null, timeoutSeconds: null}};
    const calls = [];
    let finish;
    const viewer = recordViewer({invoke: async (target, args) => {
      if (target === 'aiBuddy.read') return record;
      calls.push(structuredClone(args.payload));
      if (calls.length === 5) throw Error('unavailable');
      if (calls.length > 5) await new Promise(resolve => { finish = resolve; });
      return {output: 'run ' + calls.length, options: {}, optionsSource: 'recorded'};
    }});
    await viewer.open(source.id);
    const find = tag => viewer.element.all(e => e.tag === tag);
    const click = label => find('button').find(e => e.children.includes(label)).listeners.get('click')();
    await click('Edit experiment');
    const file = find('input').find(e => e.attributes.type === 'file');
    file.files = [{name: 'draft.json', text: async () => JSON.stringify(data)}];
    await file.listeners.get('change')();
    assert.equal(find('textarea')[0].value, 'loaded');
    assert.equal(calls.length, 0);
    await click('Run batch');
    assert.equal(calls.length, 3);
    for (const payload of calls) {
      assert.equal(payload.prompt, 'loaded');
      assert.deepEqual(payload.overrides, {seed: null, temperature: 0});
    }
    await click('Run batch');
    assert.equal(calls.length, 5);
    assert.equal(find('select')[1].value, '4');
    const stopped = click('Run batch');
    assert.equal(calls.length, 6);
    await click('Stop batch');
    finish();
    await stopped;
    assert.equal(calls.length, 6);
    assert.equal(find('select')[1].value, '5');
    const closed = click('Run batch');
    await click('Close');
    finish();
    await closed;
    assert.equal(calls.length, 7);
    assert.equal(find('select').length, 0);
  } finally { Object.assign(globalThis, saved); }
});

test('fresh Laboratory snapshots are inspected before running and compare only real generations', async () => {
  const saved = installPanelDom();
  try {
    const calls = [];
    const snapshot = {model: 'one', provider: 'llama', digest: 'a'.repeat(64), offered: ['say'],
      kind: 'process-user-input', recall: true, moves: false};
    const panel = laboratoryPanel({invoke: async (target, args) => {
      calls.push([target, structuredClone(args)]);
      if (target === 'aiBuddy.read') return {available: true, prompt: 'captured', snapshot, controls: {seed: 5}};
      return {output: 'trial', options: {}, optionsSource: 'current'};
    }});
    const find = tag => panel.all(e => e.tag === tag);
    const click = label => find('button').find(e => e.children.includes(label)).listeners.get('click')();
    find('textarea')[0].value = 'hypothetical';
    await click('Preview message');
    assert.deepEqual(calls, [['aiBuddy.read', {capability: 'aiBuddy.debug.laboratory.source@1',
      payload: {text: 'hypothetical'}}]]);
    assert.equal(find('textarea')[1].value, 'captured');
    find('textarea')[1].value = 'edited';
    await click('Run experiment');
    assert.equal(calls[1][1].capability, 'aiBuddy.debug.laboratory.runSnapshot@1');
    assert.equal(calls[1][1].payload.prompt, 'edited');
    assert.deepEqual(calls[1][1].payload.snapshot, snapshot);
    assert.equal(calls[1][1].payload.overrides.seed, 5);
    assert.equal(find('select').length, 2);
    await click('Run experiment');
    assert.equal(find('select').length, 3);
    await click('Close experiment');
    assert.equal(find('textarea').length, 1);
  } finally { Object.assign(globalThis, saved); }
});

test('Laboratory passes a Composer draft only to preview and a managed selector only to generation', async () => {
  const saved = installPanelDom();
  try {
    const calls = [];
    const composer = {expected: {revision: 1}, overrides: {parts: {introduction: 'temporary'}}};
    const panel = laboratoryPanel({invoke: async (target, args) => {
      calls.push([target, structuredClone(args)]);
      if (args.capability.endsWith('llm.describe@1')) return {models: [{name: 'trial'}]};
      if (target === 'aiBuddy.read') return {available: true, prompt: 'temporary', controls: {},
        snapshot: {provider: 'llama', model: 'buddy', digest: 'a'.repeat(64), composerDraft: true}};
      return {model: 'trial', output: 'raw', options: {}, optionsSource: 'current'};
    }}, () => composer);
    const find = tag => panel.all(e => e.tag === tag);
    const click = label => find('button').find(e => e.children.includes(label)).listeners.get('click')();
    find('input')[0].checked = true;
    await click('Preview work');
    assert.deepEqual(calls[0][1].payload, {workId: null, composer});
    await click('List models');
    find('select')[1].value = 'trial';
    await click('Run experiment');
    assert.equal(calls[2][1].payload.experimentalModel, 'trial');
    assert.equal(calls[2][1].payload.snapshot.model, 'buddy');
    assert.equal(calls[2][1].payload.composer, undefined);
    assert.deepEqual(calls.map(([target]) => target), ['aiBuddy.read', 'aiBuddy.read', 'aiBuddy.intervene']);
  } finally { Object.assign(globalThis, saved); }
});

test('decision trail requests a historical recall through read-only inspection', async () => {
  const saved = installPanelDom();
  try {
    const calls = [];
    const viewer = recordViewer({invoke: async (target, args) => {
      calls.push([target, structuredClone(args)]);
      if (args.capability.endsWith('record.describe@1')) return {id: 'e000002', inferenceId: 'i000001'};
      return {inferenceId: 'i000001', workId: 'w000001', lookup: {targetId: 'm000001', reason: 'earlier-shown'}};
    }});
    await viewer.open('e000002');
    const fields = viewer.element.all(e => e.tag === 'input');
    fields.find(e => e.attributes['aria-label'] === 'Memory or experience ID').value = 'm000001';
    fields.find(e => e.attributes['aria-label'] === 'Recall number').value = '2';
    await viewer.element.all(e => e.children.includes('Inspect decision'))[0].listeners.get('click')();
    assert.deepEqual(calls[1], ['aiBuddy.read', {capability: 'aiBuddy.debug.trail@1',
      payload: {id: 'e000002', targetId: 'm000001', recall: 2}}]);
    assert.ok(viewer.element.all(e => e.tag === 'button' && e.children.includes('i000001')).length);
  } finally { Object.assign(globalThis, saved); }
});


test('record links preserve minimum width and larger application IDs', () => {
  for (const prefix of 'emswiogr') {
    for (const number of ['999999', '1000000']) {
      const id = prefix + number;
      assert.deepEqual(splitRecordIds(id), [{id}]);
    }
  }
  assert.deepEqual(splitRecordIds('i0100000'), [{text: 'i0100000'}]);
});

test('retrieval comparison keeps previews read only and opens the requested capture', async () => {
  const saved = installPanelDom();
  try {
    const calls = [];
    const part = {rankedSelection: [], omittedForBudget: [], notRenderedByComposer: [],
      renderedMemories: [], revisionNotices: [], characters: 7};
    const capture = {snapshot: {provider: 'llama', digest: 'a'.repeat(64)}, controls: {}, prompt: 'current'};
    const panel = laboratoryPanel({invoke: async (method, args) => {
      calls.push([method, args.payload]);
      return {...capture, available: true, challenger: {...capture, prompt: 'alternative'},
        comparison: {baseline: part, challenger: part, expandedTerms: ['miso'], options: {},
          context: {candidates: [{id: 'm000001', recencyBoost: 0,
            paths: [{channel: 'association', edge: 'source', from: 'm000002'}]}]}}};
    }});
    const find = tag => panel.all(e => e.tag === tag);
    const click = label => find('button').find(e => e.children.includes(label)).listeners.get('click')();
    find('input')[0].checked = true;
    find('input')[0].listeners.get('change')();
    find('input').find(e => e.attributes['aria-label'] === 'Alias JSON').value = '{"vet":"miso"}';
    find('input').find(e => e.attributes['aria-label'] === 'Follow one association').checked = true;
    find('textarea')[0].value = 'vet';
    await click('Preview message');
    assert.deepEqual(calls, [['aiBuddy.read', {text: 'vet', comparison: {aliases: {vet: 'miso'}, cue: '', associations: true}}]]);
    assert.ok(find('td').some(cell => cell.children.includes('source from m000002')));
    await click('Open Challenger experiment');
    assert.equal(find('textarea')[1].value, 'alternative');
    await click('Close experiment');
    assert.equal(find('textarea').length, 1);
  } finally { Object.assign(globalThis, saved); }
});

test('only explicit packing submits the token budget as a Laboratory job', async () => {
  const saved = installPanelDom();
  try {
    const calls = [];
    const panel = laboratoryPanel({invoke: async (target, args) => {
      calls.push([target, structuredClone(args)]);
      return {available: false, reason: 'No work'};
    }});
    const find = tag => panel.all(e => e.tag === tag);
    const click = label => find('button').find(e => e.children.includes(label)).listeners.get('click')();
    find('input')[0].checked = true;
    find('input')[0].listeners.get('change')();
    find('input').find(e => e.attributes['aria-label'] === 'Context tokens').value = '8192';
    find('textarea')[0].value = 'hello';
    await click('Preview message');
    await click('Pack message');
    assert.equal(calls[0][0], 'aiBuddy.read');
    assert.equal(calls[0][1].payload.budget, undefined);
    assert.deepEqual(calls[1], ['aiBuddy.intervene', {capability: 'aiBuddy.debug.laboratory.pack@1',
      payload: {text: 'hello', comparison: {aliases: {}, cue: ''},
        budget: {contextTokens: 8192, outputTokens: 1536, marginTokens: 512}}}]);
  } finally { Object.assign(globalThis, saved); }
});

// file: first-party/applications/aiBuddy/pack/ui/model.mjs ; version: 10
/** Pure view-model functions from track values (DOM-free, Node-testable). */
export const TRACKS = {
  loop: 'aibuddy.loop', status: 'aibuddy.status', breakpoint: 'aibuddy.breakpoint', inference: 'aibuddy.inference',
  game: 'aibuddy.game', conversation: 'aibuddy.conversation', diagnostics: 'aibuddy.diagnostics', inferences: 'aibuddy.inferences',
};
export const READS = [
  ['aiBuddy.debug.status@1', 'Status', null],
  ['aiBuddy.debug.prompt.describe@1', 'Active prompt configuration', null],
  ['aiBuddy.debug.prompt.preview@1', 'Prompt preview (selected or workId)', {}],
  ['aiBuddy.debug.schedule@1', 'Schedule', null],
  ['aiBuddy.debug.record.describe@1', 'Record', {id: 'w000001'}],
  ['aiBuddy.debug.memory.search@1', 'Memory search', {query: ''}],
  ['aiBuddy.debug.memory.stance@1', 'Understanding and revision history', {id: 'm000001'}],
  ['aiBuddy.debug.memory.provenance@1', 'Memory provenance', {id: 'm000001'}],
  ['aiBuddy.debug.budget@1', 'Operating budget and saves', null],
  ['aiBuddy.debug.trail@1', 'Decision trail', {id: 'i000001', targetId: null, recall: 0}],
  ['aiBuddy.debug.passive.coverage@1', 'Passive coverage and gap preview', null],
  ['aiBuddy.debug.rule.list@1', 'Rules', {includeRetired: false}],
  ['aiBuddy.debug.personality.describe@1', 'Personality', null],
  ['aiBuddy.game.minesweeper.state@1', 'Game (developer view)', {showMines: true}],
  ['aiBuddy.debug.llm.describe@1', 'Models', null],
];
export const INTERVENTIONS = [
  ['aiBuddy.debug.work.add@1', 'Add task', {kind: 'task', purpose: '', important: false}],
  ['aiBuddy.debug.work.choose@1', 'Choice', {candidateIds: ['w000001', 'w000002']}],
  ['aiBuddy.debug.work.change@1', 'Change work', {workId: 'w000001', action: 'suspend'}],
  ['aiBuddy.debug.situation.change@1', 'Situation', {action: 'add', text: '', important: false}],
  ['aiBuddy.debug.game.start@1', 'Start Minesweeper', {width: 5, height: 5, mines: 3, important: false}],
  ['aiBuddy.debug.lifecycle.change@1', 'Lifecycle', {action: 'rest'}],
  ['aiBuddy.debug.rule.add@1', 'Add rule', {scope: 'general', text: '', editable: false}],
  ['aiBuddy.debug.rule.change@1', 'Change rule', {ruleId: 'r000001', action: 'retire'}],
  ['aiBuddy.debug.passive.start@1', 'Passive processing', {activity: 'memory-processing', backfill: false}],
  ['aiBuddy.debug.memory.revise@1', 'Revise understanding', {id: 'm000001', expectedRevision: 1,
    operation: 'correct', text: '', reason: '', sourceIds: []}],
  ['aiBuddy.debug.memory.inject@1', 'Inject memory', {text: ''}],
  ['aiBuddy.debug.llm.select@1', 'Select model', {model: ''}],
  ['aiBuddy.debug.prompt.reload@1', 'Reload prompt configuration', {}],
];
/** Model selector model: null when the server is external (nothing to choose). */
export function modelChoices(llm) {
  if (!llm || llm.mode !== 'managed' || !Array.isArray(llm.models) || !llm.models.length) return null;
  return {selected: llm.selected, options: llm.models.map(model => ({name: model.name,
    label: model.name + (model.contextWindowTokens ? ' (' + model.contextWindowTokens + ' tokens)' : '')}))};
}

/** Badges for the loop flags; [label, tone] pairs. */
export function loopBadges(flags) {
  if (!flags) return [['starting', 'muted']];
  const badges = [];
  if (flags.quiescent) badges.push(['quiescent', 'warn']);
  else if (flags.paused) badges.push(['paused', 'warn']);
  else if (flags.busy) badges.push(['working', 'live']);
  else badges.push(['idle', 'muted']);
  if (flags.breakpoints) badges.push(['breakpoints on', 'warn']);
  else if (flags.ruleBreakpoints) badges.push(['rule breakpoints on', 'muted']);
  return badges;
}
/** Connection state label for the header. */
export function connectionLabel(state) {
  return ({connected: 'connected', connecting: 'connecting...', disconnected: 'reconnecting...',
    busy: 'too many tabs; retrying', unauthorized: 'link expired - open the newest launch link',
    forbidden: 'refused', unavailable: 'host unavailable', closed: 'closed'})[state] ?? state;
}
export function lifecycleText(status) {
  const lifecycle = status?.buddy?.lifecycle;
  return lifecycle ? lifecycle.state + (lifecycle.reason ? ' (' + lifecycle.reason + ')' : '') : 'unknown';
}
export function openWork(status) { return Array.isArray(status?.buddy?.openWork) ? status.buddy.openWork : []; }
export function situation(status) { return Array.isArray(status?.buddy?.situation) ? status.buddy.situation : []; }
/** Breakpoint editor model: which action an edit maps to and what it is called. */
export function breakpointModel(pause) {
  if (!pause) return null;
  const output = pause.phase === 'output', followUp = pause.phase === 'follow-up';
  const turns = Array.isArray(pause.followUp) ? pause.followUp : [];
  const title = followUp ? 'Follow up - message to the model about its response'
    : pause.formatError ? 'Invalid response - no actions applied'
    : output ? 'Response received, not yet acted on' : 'About to run inference';
  return {pauseId: pause.pauseId, output, followUp, prompt: !output && !followUp,
    inferenceId: pause.inferenceId, workId: pause.workId, text: pause.text ?? '',
    ...(pause.formatError ? {formatError: pause.formatError} : {}),
    rule: pause.reason === 'rule',
    title: (pause.reason === 'rule' ? 'Rule work: ' : '') + title,
    // The side conversation: at a response, the follow-up turns; at a follow-up, everything sent so far.
    conversation: conversationText(followUp ? pause.conversation : turns, followUp),
    hasReply: turns.some(turn => turn.role === 'assistant'),
    canAccept: output && Boolean(pause.formatError)};
}
/** A follow-up conversation as readable text; the first message (the prompt) is shortened unless asked. */
export function conversationText(turns, includesPrompt = false) {
  if (!Array.isArray(turns) || !turns.length) return '';
  return turns.map((turn, index) => {
    const who = turn.role === 'user' ? (includesPrompt && index === 0 ? 'Prompt' : 'You') : 'Model';
    const text = includesPrompt && index === 0 ? `(${turn.content.length} characters, as sent)` : turn.content;
    return `--- ${who} ---\n${text}`;
  }).join('\n');
}
/** Recent Minesweeper moves as lines; rule-based moves name their rule and (developer evidence) whether its pattern was there. */
export function gameMoveLines(game) {
  const moves = Array.isArray(game?.moves) ? game.moves : [];
  return moves.map(move => {
    const rule = move.ruleName ? ` by rule '${move.ruleName}'` + (move.ruleMatched === true ? ' [pattern fits]' : move.ruleMatched === false ? ' [pattern does NOT fit]' : '') : '';
    return `${move.op} ${move.row},${move.column}${rule}: ${move.outcome}`;
  });
}
/** List/summary view of a finished inference (the bridge publishes summaries, not prompts). */
export function inferenceSummary(summary) {
  if (!summary) return null;
  const ns = summary.durationNs ?? summary.timing?.durationNs;
  const seconds = Number.isFinite(ns) && ns >= 0 ? (ns / 1e9).toFixed(2) + ' s' : null;
  const edits = [summary.promptEdited ? 'prompt edited' : null, summary.outputEdited ? 'response replaced' : null].filter(Boolean);
  return {id: summary.id, state: summary.state, seconds, workId: summary.workId ?? null, purpose: summary.purpose ?? null,
    edits, error: summary.error ?? null, at: summary.at ?? null};
}
/** Observed generation latency and provider throughput have independent boundaries. */
export function inferencePerformance(record) {
  const metrics = record?.metrics ?? {};
  const latency = metrics.firstGenerationNs;
  const speed = metrics.tokensPerSecond;
  const first = Number.isFinite(latency) && latency >= 0 ? (latency / 1e9).toFixed(2) + ' s' : '\u2014';
  const rate = Number.isFinite(speed) && speed >= 0 ? speed.toFixed(2) + ' tok/s' : '\u2014';
  return {first, rate, label: 'to generation: ' + first + ' | generation: ' + rate,
    title: 'Latency: LLM invocation to first observed content or reasoning; excludes model loading and queue time. '
      + 'Speed: provider-reported generation timing. ' + (metrics.throughputSource ?? 'Speed unavailable.')};
}
/** Record ids as written in diagnostics and records (e.g. i000012, w000003, m000001). */
export const RECORD_ID = /\b[a-z](?:\d{6}|[1-9]\d{6,})\b/g;
/** Splits text into plain parts and record-id parts, for clickable references. */
export function splitRecordIds(text) {
  const parts = []; let last = 0;
  for (const match of String(text).matchAll(RECORD_ID)) {
    if (match.index > last) parts.push({text: text.slice(last, match.index)});
    parts.push({id: match[0]}); last = match.index + match[0].length;
  }
  if (last < String(text).length) parts.push({text: String(text).slice(last)});
  return parts;
}
/** Detail view of a stored record: what an inference sent and received, with developer edits shown. */
export function recordView(record) {
  if (!record || typeof record !== 'object') return {kind: 'missing', sections: [], meta: []};
  if (typeof record.id !== 'string' || record.id[0] !== 'i') return {kind: 'record', sections: [], meta: [], json: record};
  const sent = record.submittedPrompt ?? record.prompt ?? null;
  const sections = [];
  if (sent !== null) sections.push({title: record.submittedPrompt ? (record.generatedOutput == null ? 'Recorded submission (receipt unknown)' : 'Sent to the model') : 'Prompt (not sent yet)', text: sent});
  if (record.builtPrompt && sent !== null && record.builtPrompt !== sent) sections.push({title: 'Built prompt (before developer edit)', text: record.builtPrompt});
  if (record.generatedOutput !== undefined) sections.push({title: 'Received from the model', text: record.generatedOutput});
  if (record.rawOutput !== undefined && record.rawOutput !== record.generatedOutput) sections.push({title: 'Final recorded response (check committed effects)', text: record.rawOutput});
  if (record.error) sections.push({title: 'Error', text: String(record.error)});
  if (record.formatError) sections.push({title: 'Response format error (no actions applied)', text: record.formatError});
  if (record.interpretation?.contract === 'aibuddy.result.tags@7') {
    sections.push({title: 'Explicit thinking', text: record.interpretation.thinking ?? ''});
    sections.push({title: 'Action suffix', text: record.interpretation.actionText ?? ''});
  }
  const ns = record.timing?.durationNs;
  const performance = inferencePerformance(record);
  const meta = [
    ['state', record.state], ['undertaking', record.workId], ['purpose', record.purpose],
    ['model', [record.provider, record.model].filter(Boolean).join(' / ') || null],
    ['duration', Number.isFinite(ns) && ns >= 0 ? (ns / 1e9).toFixed(2) + ' s' : null],
    ['time to generation (observed)', performance.first], ['generation speed', performance.rate],
    ['first generation', record.metrics?.firstGenerationKind], ['speed source', record.metrics?.throughputSource],
    ['composition', record.rendering?.root], ['configuration SHA-256', record.rendering?.configurationSha256],
    ['expected response contract', record.resultContract],
    ['rejected attempts', record.rejectedAttempts?.length ? String(record.rejectedAttempts.length) : null],
    ['native reasoning policy', record.nativeReasoning?.policy],
    ['native reasoning observed', record.nativeReasoning?.observed ? 'yes' : null],
    ['rendered sections', record.rendering?.sections?.join(', ')], ['generated', record.generatedAt],
    ['interventions', Array.isArray(record.interventions) && record.interventions.length ? String(record.interventions.length) : null],
  ].filter(([, value]) => value !== null && value !== undefined && value !== '');
  return {kind: 'inference', sections, meta, json: record};
}
/** Parses the developer payload box; empty means no payload. Throws SyntaxError with a readable message. */
export function parsePayload(text) {
  const trimmed = text.trim();
  if (!trimmed) return null;
  const value = JSON.parse(trimmed);
  if (value === null || typeof value !== 'object' || Array.isArray(value)) throw new SyntaxError('The payload must be a JSON object.');
  return value;
}
export function pretty(value) { return JSON.stringify(value, null, 2); }

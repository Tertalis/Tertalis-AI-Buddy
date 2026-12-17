// file: first-party/applications/aiBuddy/pack/ui/panels/tools.mjs ; version: 3
import {h} from '../dom.mjs';
import {INTERVENTIONS, READS, parsePayload, pretty} from '../model.mjs';
import {act} from './common.mjs';

/** Developer reads and interventions, limited to the bridge's allow-lists. */
export function tools(session) {
  const option = ([capability, label], kind) => h('option', {value: kind + ' ' + capability}, label);
  const select = h('select', {id: 'tool-select'},
    h('optgroup', {label: 'Inspect'}, ...READS.map(item => option(item, 'read'))),
    h('optgroup', {label: 'Intervene'}, ...INTERVENTIONS.map(item => option(item, 'intervene'))));
  const payload = h('textarea', {class: 'code', id: 'tool-payload', rows: 4, spellcheck: false});
  const result = h('pre', {id: 'tool-result'});
  const note = h('span', {class: 'note'});
  const defaults = new Map([...READS.map(item => ['read ' + item[0], item[2]]), ...INTERVENTIONS.map(item => ['intervene ' + item[0], item[2]])]);
  const fill = () => { const value = defaults.get(select.value); payload.value = value ? pretty(value) : ''; };
  select.addEventListener('change', fill);
  fill();
  const run = h('button', {id: 'tool-run', class: 'primary', onclick: async () => {
    const [kind, capability] = select.value.split(' ');
    let parsed;
    try { parsed = parsePayload(payload.value); } catch (error) { note.className = 'error'; note.textContent = error.message; return; }
    try {
      const value = await act(session, note, kind === 'read' ? 'aiBuddy.read' : 'aiBuddy.intervene', {capability, payload: parsed});
      result.textContent = pretty(value);
    } catch { result.textContent = ''; }
  }}, 'Run');
  const promptNote = h('span', {class: 'note', id: 'prompt-config-note'});
  const promptResult = h('pre', {id: 'prompt-config-result'});
  let promptBusy = false;
  const promptAction = async (reload, editorEnabled) => {
    if (promptBusy) return;
    promptBusy = true;
    try {
      const value = await act(session, promptNote, reload ? 'aiBuddy.intervene' : 'aiBuddy.read', {
        capability: reload ? 'aiBuddy.debug.prompt.reload@1' : 'aiBuddy.debug.prompt.describe@1',
        payload: editorEnabled === undefined ? {} : {editorEnabled},
      });
      promptResult.textContent = pretty(value);
      promptNote.textContent = reload ? 'Reload accepted. New preparations use revision ' + value.revision
        : 'Active prompt revision ' + value.revision;
    } catch { /* Keep the last confirmed snapshot visible with the error. */ }
    finally { promptBusy = false; }
  };
  const previewNote = h('span', {class: 'note', id: 'prompt-preview-note'});
  const previewPrompt = h('pre', {id: 'prompt-preview-text'});
  const previewEvidence = h('pre', {id: 'prompt-preview-evidence'});
  const previewWork = h('select', {id: 'prompt-preview-work', 'aria-label': 'Work to preview'},
    h('option', {value: ''}, 'Selected / frozen if present'));
  let previewBusy = false;
  const preview = async () => {
    if (previewBusy) return;
    previewBusy = true;
    const selection = previewWork.value;
    previewWork.disabled = previewButton.disabled = true;
    try {
      const value = await act(session, previewNote, 'aiBuddy.read', {
        capability: 'aiBuddy.debug.prompt.preview@1',
        payload: selection ? {workId: selection} : {},
      });
      const {prompt, openWork, ...evidence} = value;
      previewWork.replaceChildren(h('option', {value: ''}, 'Selected / frozen if present'),
        ...openWork.map(work => h('option', {value: work.id},
          work.id + ' - ' + work.kind + (work.purpose ? ': ' + work.purpose.slice(0, 100) : ''))));
      previewWork.value = openWork.some(work => work.id === selection) ? selection : '';
      previewPrompt.textContent = prompt ?? '';
      previewEvidence.textContent = pretty(evidence);
      const revision = value.rendering?.configurationRevision ?? 'unknown';
      const digest = value.rendering?.configurationSha256;
      const config = 'revision ' + revision + (digest ? ' (' + digest.slice(0, 12) + ')' : '');
      previewNote.textContent = value.available
        ? (value.mode === 'frozen' ? 'Frozen ' + value.inferenceId + ' (original permissions; active revision '
            + value.activeConfiguration.revision + ')' : 'Fresh current-state render of ' + value.workId)
          + ' | ' + config + ' | ' + value.characters + ' characters; tokens unavailable'
        : value.reason;
    } catch (error) {
      previewPrompt.textContent = ''; previewEvidence.textContent = '';
      if (error.code === 'invalid-result') {
        previewNote.textContent = 'Preview could not fit the browser response. Use /prompt-preview'
          + (selection ? ' ' + selection : '') + ' in the terminal for the full result.';
      }
    }
    finally { previewBusy = false; previewWork.disabled = previewButton.disabled = false; }
  };
  const watchNote = h('span', {class: 'note', id: 'prompt-watch-status'}, 'Watch is off by default; check status.');
  let watchBusy = false;
  const watchAction = async enabled => {
    if (watchBusy) return;
    watchBusy = true;
    try {
      const status = await act(session, watchNote, 'aiBuddy.promptWatch', enabled === undefined ? {} : {enabled});
      watchNote.textContent = (status.enabled ? 'On' : 'Off') + ' | ' + status.status
        + (status.pending ? ' | Job pending' : '') + (status.saveBlocked ? ' | Saved-file reconciliation pending' : '')
        + (status.error ? ' | ' + status.error : '');
      watchNote.className = status.error ? 'error' : 'note';
    } catch { /* act already reports error */ }
    finally { watchBusy = false; }
  };
  const previewButton = h('button', {id: 'prompt-preview-run', onclick: preview}, 'Preview');
  return h('section', {}, h('h2', {}, 'Developer tools'),
    h('h3', {}, 'Prompt configuration'),
    h('div', {class: 'row'},
      h('button', {id: 'prompt-config-read', onclick: () => promptAction(false)}, 'Inspect active'),
      h('button', {id: 'prompt-config-reload', onclick: () => promptAction(true)}, 'Reload from disk'),
      h('button', {id: 'prompt-config-editor-on', onclick: () => promptAction(true, true)}, 'Reload with editor overlay'),
      h('button', {id: 'prompt-config-editor-off', onclick: () => promptAction(true, false)}, 'Reload without editor overlay'),
      promptNote),
    promptResult,
    h('div', {class: 'row'},
      h('button', {id: 'prompt-watch-on', onclick: () => watchAction(true)}, 'Enable hot reload'),
      h('button', {id: 'prompt-watch-off', onclick: () => watchAction(false)}, 'Disable hot reload'),
      h('button', {id: 'prompt-watch-refresh', onclick: () => watchAction()}, 'Watch status'),
      watchNote),
    h('h3', {}, 'Prompt preview (read only)'),
    h('p', {class: 'note'}, 'Selected shows the frozen record or eligible existing work. Choose a work item after the first preview to render it afresh using the active configuration.'),
    h('div', {class: 'row'}, previewWork, previewButton, previewNote),
    previewPrompt,
    h('details', {}, h('summary', {}, 'Rendering evidence and configuration'), previewEvidence),
    select, payload, h('div', {class: 'row'}, run, note), result);
}

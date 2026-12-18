// file: first-party/applications/aiBuddy/pack/ui/panels/records.mjs ; version: 2
import {h, replace} from '../dom.mjs';
import {pretty, recordView} from '../model.mjs';
import {act} from './common.mjs';

function laboratory(session, record) {
  if (record.id?.[0] !== 'i' || typeof record.generatedOutput !== 'string'
      || typeof record.submittedPrompt !== 'string' || !record.submittedPromptSha256) return null;
  const run = h('button', {}, 'Replay submitted prompt');
  const status = h('span', {class: 'note'});
  const result = h('div', {});
  run.addEventListener('click', async () => {
    run.disabled = true;
    replace(result);
    try {
      const replay = await act(session, status, 'aiBuddy.intervene', {
        capability: 'aiBuddy.debug.laboratory.replay@1',
        payload: {id: record.id, submittedPromptSha256: record.submittedPromptSha256},
      });
      replace(result, h('h3', {}, 'Replay output'), h('pre', {}, replay.output),
        h('details', {}, h('summary', {}, 'Request options (' + replay.optionsSource + ')'),
          h('pre', {}, replay.options == null ? 'Custom options unavailable' : pretty(replay.options))));
    } catch { /* act displays the error in this record's status. */ }
    finally { run.disabled = false; }
  });
  return h('div', {}, h('h3', {}, 'Inference Laboratory'),
    h('div', {}, record.provider + ' / ' + (record.model ?? 'external server default')),
    h('div', {class: 'note'}, record.replayOptions == null
      ? 'Request options unavailable. Replay uses current options.'
      : 'Replay uses recorded request options.'),
    h('div', {class: 'note'}, 'Runs once. Actions are ignored. Closing this record discards the result.'),
    h('div', {class: 'row'}, run, status), result);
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
      laboratory(session, record),
      h('details', {}, h('summary', {}, 'Full record (JSON)'), h('pre', {}, pretty(view.json))));
  }
  return {element, open};
}

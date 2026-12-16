// file: first-party/applications/aiBuddy/pack/ui/panels/breakpoint.mjs ; version: 2
import {h} from '../dom.mjs';
import {TRACKS, breakpointModel} from '../model.mjs';
import {act} from './common.mjs';

export function breakpoint(session) {
  const title = h('h2', {}, 'Breakpoint');
  const detail = h('div', {class: 'note'});
  const conversation = h('pre', {class: 'code hidden', id: 'breakpoint-conversation'});
  const label = h('div', {class: 'note', id: 'breakpoint-label'});
  const text = h('textarea', {class: 'code', id: 'breakpoint-text', spellcheck: false});
  const note = h('span', {class: 'note'});
  const continueButton = h('button', {class: 'primary', id: 'breakpoint-continue'}, 'Continue');
  const followUpButton = h('button', {id: 'breakpoint-follow-up', class: 'hidden', title: 'Ask the model about this response; nothing it replies is acted on unless you use it'}, 'Follow up');
  const useReplyButton = h('button', {id: 'breakpoint-use-reply', class: 'hidden', title: 'Make the latest follow-up reply the response to act on'}, 'Use this reply');
  const acceptButton = h('button', {id: 'breakpoint-accept', class: 'hidden', title: 'Act on the response without the format check'}, 'Accept anyway');
  const retryButton = h('button', {id: 'breakpoint-retry', class: 'hidden'}, 'Retry generation');
  const section = h('section', {class: 'breakpoint hidden', id: 'breakpoint'}, title, detail, conversation, label, text,
    h('div', {class: 'row'}, continueButton, followUpButton, useReplyButton, acceptButton, retryButton, note));
  let model = null, shownPause = null, shownText = null;
  const expect = () => ({expect: {pause: model.pauseId}});
  continueButton.addEventListener('click', () => {
    if (!model) return;
    let args = {};
    if (model.followUp) args = {followUp: text.value};
    else if (model.output && text.value !== model.text) args = {editedOutput: text.value};
    else if (model.prompt && text.value !== model.text) args = {editedPrompt: text.value};
    act(session, note, 'aiBuddy.continue', args, expect()).catch(() => {});
  });
  followUpButton.addEventListener('click', () => {
    if (!model?.output) return;
    // Keep an edited response: it is the one to act on after the follow-up.
    const kept = text.value !== model.text
      ? act(session, note, 'aiBuddy.replaceOutput', {text: text.value}, expect()) : Promise.resolve();
    kept.then(() => act(session, note, 'aiBuddy.followUp', {})).catch(() => {});
  });
  useReplyButton.addEventListener('click', () => {
    if (model?.output) act(session, note, 'aiBuddy.useReply', {}, expect()).catch(() => {});
  });
  acceptButton.addEventListener('click', () => {
    if (!model?.canAccept) return;
    const args = text.value !== model.text ? {editedOutput: text.value} : {};
    act(session, note, 'aiBuddy.accept', args, expect()).catch(() => {});
  });
  retryButton.addEventListener('click', () => {
    if (model?.output) act(session, note, 'aiBuddy.retry', {}, expect()).catch(() => {});
  });
  session.tracks.watch(TRACKS.breakpoint, track => {
    model = breakpointModel(track?.value ?? null);
    section.classList.toggle('hidden', !model);
    if (!model) { shownPause = null; return; }
    title.textContent = 'Breakpoint - ' + model.title;
    detail.textContent = `${model.inferenceId}${model.workId ? ' for ' + model.workId : ''} (pause ${model.pauseId})`;
    conversation.textContent = model.conversation;
    conversation.classList.toggle('hidden', !model.conversation);
    label.textContent = model.followUp ? 'Your message (empty: back to the response):'
      : model.output ? 'Response to act on (editable):' : 'Prompt (edits are sent with Continue):';
    continueButton.textContent = model.followUp ? 'Send' : 'Continue';
    followUpButton.classList.toggle('hidden', !model.output);
    useReplyButton.classList.toggle('hidden', !(model.output && model.hasReply));
    acceptButton.classList.toggle('hidden', !model.canAccept);
    retryButton.classList.toggle('hidden', !model.output);
    note.textContent = model.formatError ?? '';
    // Refill only for a new pause or changed content, so typing survives refreshes.
    if (shownPause !== model.pauseId || shownText !== model.text) text.value = model.text;
    shownPause = model.pauseId; shownText = model.text;
  });
  return section;
}

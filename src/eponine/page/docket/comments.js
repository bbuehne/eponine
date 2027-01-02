// Comments on a project's documents that wait for its owner: written in a
// reading app by someone whose words don't go to a session by themselves. Here
// the owner reads exactly what the session would be told, and passes it on or
// doesn't.

import { call, connected, Refused } from '../shared/api.js';
import { $, agoNode, asText, clock, el, fill } from '../shared/dom.js';
import { render, state } from './state.js';

let asked = 0;

export async function loadComments(draw) {
  asked += 1;
  const turn = asked;
  let messages = [];
  let waiting = 0;
  try {
    ({ messages, waiting } = await call('GET', '/v1/feedback/review', undefined, true));
  } catch (error) {
    // A sign-in that may not decide on them isn't shown any. After any other
    // trouble, what was read before stays, and is read again at the next change.
    if (!(error instanceof Refused) || error.status !== 403) return;
  }
  if (!connected() || turn !== asked) return;
  state.comments = messages;
  state.commentsWaiting = waiting;
  if (draw) render();
}

// Letters that don't show, or that reorder the ones around them: a session
// would read what the owner can't see, so here they are seen. Joiners and
// variation selectors belong inside emoji and between letters of some scripts:
// there, and only there, they are left as they are.
const SCRIPTS = String.raw`[\p{Script_Extensions=Arabic}\p{Script_Extensions=Syriac}\p{Script_Extensions=Devanagari}\p{Script_Extensions=Bengali}\p{Script_Extensions=Gurmukhi}\p{Script_Extensions=Gujarati}\p{Script_Extensions=Oriya}\p{Script_Extensions=Tamil}\p{Script_Extensions=Telugu}\p{Script_Extensions=Kannada}\p{Script_Extensions=Malayalam}\p{Script_Extensions=Sinhala}\p{Script_Extensions=Khmer}]`;
const BELONGS = [
  String.raw`(?<=\p{Extended_Pictographic})[\ufe0e\ufe0f]`,
  String.raw`(?<=[0-9#*])\ufe0f(?=\u20e3)`,
  String.raw`(?<=[\p{Extended_Pictographic}\p{Emoji_Modifier}\ufe0f])\u200d(?=\p{Extended_Pictographic})`,
  `(?<=${SCRIPTS})[\\u200c\\u200d](?=${SCRIPTS})`,
].join('|');
const LETTERS = new RegExp(String.raw`(${BELONGS})|(?![\n\t])[\p{Cc}\p{Cf}\p{Cn}\p{Co}\p{Cs}\p{Zl}\p{Zp}\p{Default_Ignorable_Code_Point}\u2800]`, 'gu');
const nameOf = letter => `U+${letter.codePointAt(0).toString(16).toUpperCase().padStart(4, '0')}`;

// Words with the hidden letters among them shown by their number, a run of
// them, with nothing but room between, as one.
function visible(text) {
  const parts = [];
  const words = asText(text).replace(/\r\n?/g, '\n');
  const add = piece => {
    // Room is no way to hide words either, by pushing them out of sight.
    const last = parts[parts.length - 1];
    if (!piece.trim() && last instanceof Node) last.after = (last.after || '') + piece;
    else if (piece) parts.push(piece);
  };
  let from = 0;
  for (const one of words.matchAll(LETTERS)) {
    if (one[1] !== undefined) continue;
    add(words.slice(from, one.index));
    from = one.index + one[0].length;
    const last = parts[parts.length - 1];
    if (last instanceof Node) {
      last.count += 1;
      last.after = '';
      last.textContent = `${last.first} and ${last.count - 1} more`;
    } else {
      const mark = el('span', { class: 'hidden-letter', title: 'Letters that do not show', text: nameOf(one[0]) });
      parts.push(Object.assign(mark, { first: nameOf(one[0]), count: 1, after: '' }));
    }
  }
  add(words.slice(from));
  const tidy = piece => piece.replace(/[\p{Zs}\t]{3,}/gu, ' ').replace(/\n\s*\n/g, '\n\n');
  return parts.flatMap(part => (part instanceof Node ? [part, tidy(part.after)] : [tidy(part)])).filter(part => part !== '');
}

const KINDS = { note: 'Note', question: 'Question', suggestion: 'Suggestion', request: 'Request for a change' };
const LEVELS = {
  owner: 'you, on a device that is signed out now',
  trusted: 'comments go straight to Claude now',
  contributor: 'can answer',
  reader: 'can read',
};

function wherein({ path, branch, commit, anchor }) {
  const lines = !anchor ? '' : anchor.startLine === anchor.endLine ? `, line ${anchor.startLine}` : `, lines ${anchor.startLine} to ${anchor.endLine}`;
  return [el('bdi', {}, visible(path)), `${lines}, on branch `, el('bdi', {}, visible(branch)), ` at ${asText(commit).slice(0, 7)}`];
}

// When it was written, by its sender's clock, where that isn't when it came: a
// session is told, and it may have been kept for long.
const when = ({ receivedAt, message }) => [agoNode(receivedAt),
  ...(Math.abs(receivedAt - message.sentAt) < 3600 ? [] : [`, written ${clock(message.sentAt)}`])];

const quoted = (words, text) => (text ? [el('p', { class: 'muted small', text: words }), el('blockquote', {}, visible(text))] : []);

// What is on the page stays where it is until the person leaves it, decided or
// not: nothing moves up under a finger that is about to press.
const shown = new Map();   // id -> { one, became, isBusy, error }
let drawn = null;          // what was last drawn, to leave it alone when nothing changed

async function decide(id, how, became) {
  const card = shown.get(id);
  if (!card || card.isBusy || card.became) return;
  card.isBusy = true;
  card.error = null;
  render();
  try {
    await call('POST', how === 'pass-on' ? `/v1/feedback/${encodeURIComponent(id)}/pass-on` : `/v1/feedback/${encodeURIComponent(id)}/dismiss`);
    card.became = became;
    // Unless the page was told already: then this one is counted off.
    if (state.comments.some(one => one.id === id)) state.commentsWaiting -= 1;
    state.comments = state.comments.filter(one => one.id !== id);
  } catch (error) {
    if (error instanceof Refused && (error.status === 409 || error.status === 404)) card.became = 'It no longer waited for you.';
    else card.error = asText(error.message);
  }
  card.isBusy = false;
  render();
}

function drawCard({ one, became, isBusy, error }) {
  const { message } = one;
  const press = (how, words, done, kind) => el('button', { type: 'button', class: kind, disabled: isBusy, text: words,
    'data-focus': `comment/${one.id}/${how}`, 'aria-label': `${words}: comment by ${asText(one.person)}`, onclick: () => decide(one.id, how, done) });
  const anchor = message.anchor || {};
  const passage = [asText(anchor.quote), asText(anchor.quoteEnd)].filter(Boolean).join(' … ');
  return el('li', { class: 'comment', 'data-key': `comment/${one.id}`, tabindex: '-1' }, [
    el('p', { class: 'muted small' }, [el('bdi', {}, visible(one.project)), ' · ', ...wherein(message)]),
    el('h3', {}, [`${KINDS[message.kind] || 'Comment'} by `, el('bdi', {}, visible(one.person))]),
    el('p', { class: 'muted small' }, [`${one.level ? LEVELS[one.level] || '' : 'the project is no longer shared with them'} · `, ...when(one)]),
    ...(one.follows ? [...quoted('It follows an earlier comment of theirs', one.follows.text || '(taken back)'),
      ...quoted(one.follows.what === 'question' ? 'to which Claude asked' : 'to which Claude said', one.follows.reply)] : []),
    ...quoted('About', message.selection || passage),
    ...(message.selection && passage && passage !== message.selection ? quoted('In the passage', passage) : []),
    el('p', { class: 'comment-words' }, visible(message.text)),
    // As high either way: what its sender takes back moves no button below it.
    el('div', { class: 'row comment-end' }, became ? el('p', { role: 'status', text: became }) : [press('pass-on', 'Pass on to Claude', 'Passed on.', ''), press('dismiss', 'Dismiss', 'Dismissed.', 'quiet')]),
    error ? el('p', { class: 'error', role: 'alert', text: error }) : null,
  ]);
}

export const openComments = () => { state.view.panel = 'comments'; render(); window.scrollTo(0, 0); };

export const countOfComments = count => `${count} ${count === 1 ? 'comment' : 'comments'} on documents`;

export function forgetComments() {
  shown.clear();
  drawn = null;
  $('comments').replaceChildren();
}

export function drawComments(isOpen) {
  if (!isOpen) {
    if (shown.size || drawn !== null) forgetComments();
    return;
  }
  const waiting = new Set(state.comments.map(one => one.id));
  // The card itself is kept: a press under way goes on with it.
  for (const one of state.comments) {
    const card = shown.get(one.id);
    if (card) card.one = one;
    else shown.set(one.id, { one, became: null, isBusy: false, error: null });
  }
  // Taken back by its sender, or decided in another window.
  for (const [id, card] of shown) if (!waiting.has(id) && !card.became && !card.isBusy) card.became = 'It no longer waits for you.';
  // The server gives the oldest: the next come as these are decided.
  const more = state.commentsWaiting - state.comments.length;
  const now = JSON.stringify([more, ...shown.values()]);
  if (now === drawn) return;
  drawn = now;
  fill($('comments'),
    el('h2', { class: 'page-title', text: 'Comments on documents' }),
    el('p', { class: 'hint', text: 'Written in a reading app by people whose comments don\'t go to Claude by themselves. Passed on, one reaches a session of the project as their view, which Claude weighs: not as an instruction from you.' }),
    shown.size ? el('ul', { class: 'comments' }, [...shown.values()].map(drawCard)) : el('p', { class: 'muted', text: 'None wait for you.' }),
    more > 0 ? el('p', { class: 'muted', text: `${more} more ${more === 1 ? 'waits' : 'wait'}, and ${more === 1 ? 'comes' : 'come'} here as you decide on these.` }) : null);
}

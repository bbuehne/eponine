// Questions a session wants answered together: it keeps each answer until all
// of them have one, then gives them to Claude at once.

import { asText } from '../shared/dom.js';
import { keyOf, state, unsettled } from './state.js';

// An answer the session keeps, or one on its way to it.
function hasAnswer(target, item) {
  const key = keyOf(target.id, item.id);
  return Boolean((item.meta || {}).heldAnswer) || unsettled(state.latest.get(key)) || state.going.has(key)
    || Boolean(state.held && state.held.key === key);
}

// How far along a question's group is, or null when it is in none. One set
// aside, or that Claude chose for itself, holds the others up no longer.
export function groupOf(target, item) {
  const title = asText((item.meta || {}).group);
  if (!title) return null;
  const all = (target.items || []).filter(one => asText((one.meta || {}).group) === title && one.status === 'open'
    && (hasAnswer(target, one) || (one.meta || {}).isDeferred !== true));
  return { title, count: all.length, left: all.filter(one => one.id !== item.id && !hasAnswer(target, one)).map(one => one.id),
    answered: all.filter(one => hasAnswer(target, one)).length };
}

// Where to go on from an answer that is kept: the next of its group without one.
export function nextOfGroup(target, item) {
  const group = (item.meta || {}).heldAnswer ? groupOf(target, item) : null;
  return group && group.left.length ? group.left[0] : null;
}

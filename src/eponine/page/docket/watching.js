// One session of yours that may look at other projects' dockets, such as one
// that coordinates the rest: which one, and at which projects. It can only look.

import { call } from '../shared/api.js';
import { $, ago, asText, el, fill } from '../shared/dom.js';
import { groupByProject } from './projects.js';
import { state } from './state.js';

const sameProject = (one, other) => one.machine === other.machine && asText(one.root).toLowerCase() === asText(other.root).toLowerCase();
const plain = ({ machine, root }) => ({ machine, root });
const choose = (session, projects) => call('PUT', '/v1/watcher', { session, projects: projects.map(plain) });

let isOpen = false;

// Read when the settings open, and left alone while they are: a choice may be
// half made.
export function showWatching(nowOpen) {
  if (nowOpen && !isOpen) load();
  isOpen = nowOpen;
}

async function load() {
  try {
    draw(await call('GET', '/v1/watcher', undefined, true));
  } catch {
    $('watching').hidden = true;  // This sign-in can't choose one: nothing to show.
  }
}

function draw(chosen, words = '') {
  const mine = [...state.targets.values()].filter(one => !one.owner);
  const running = mine.filter(one => !one.endedAt).sort((a, b) => (b.lastSeen ?? 0) - (a.lastSeen ?? 0));
  const now = chosen.session;
  const sessions = now && !running.some(one => one.id === now.id) ? [now, ...running] : running;
  // A session takes the name of whatever it works in: the folder it was
  // opened in tells it apart.
  const nameOf = one => [asText(one.name), `opened in ${asText(one.root)}`, asText(one.machine),
    one.isKnown === false ? 'not running for some time' : one.endedAt ? 'ended' : one.lastSeen ? ago(one.lastSeen) : null].filter(Boolean).join(' · ');
  const known = groupByProject(mine).map(({ label, machine, root }) => ({ label, machine, root }));
  const projects = [...known, ...chosen.projects.filter(one => !known.some(other => sameProject(one, other)))
    .map(one => ({ ...one, label: `${asText(one.name)} (${asText(one.machine)})` }))];

  const who = el('select', { 'aria-label': 'Session that may look' }, [
    el('option', { value: '', text: 'Choose a session' }), ...sessions.map(one => el('option', { value: one.id, text: nameOf(one) }))]);
  who.value = now ? now.id : '';
  const boxes = projects.map(one => el('input', { type: 'checkbox', checked: chosen.projects.some(other => sameProject(one, other)) }));
  const said = el('p', { class: 'hint', role: 'status', text: words || (now
    ? `${asText(now.name)} may look at ${chosen.projects.length} ${chosen.projects.length === 1 ? 'project' : 'projects'}.` : 'No session may look.') });
  const act = async (doing, done) => {
    try {
      draw(await doing(), done);
    } catch (error) {
      said.textContent = `Not saved: ${asText(error.message)}`;
    }
  };
  fill($('watching-form'),
    el('div', { class: 'row' }, who),
    el('fieldset', { class: 'watched' }, [el('legend', { text: 'Projects it may look at' }),
      ...projects.map((one, at) => el('label', { class: 'check', title: one.root }, [boxes[at], ` ${one.label}`]))]),
    el('div', { class: 'row' }, [
      el('button', { type: 'button', text: 'Save', onclick: () => {
        if (!who.value) { said.textContent = 'Choose the session first.'; return; }
        act(() => choose(who.value, projects.filter((_, at) => boxes[at].checked)), 'Saved.');
      } }),
      now ? el('button', { type: 'button', class: 'quiet', text: 'Stop it looking',
        onclick: () => act(() => call('DELETE', '/v1/watcher'), 'No session may look now. The projects stay ticked for the next one.') }) : null,
    ]), said);
  $('watching').hidden = false;
}

// On a project's own page: who may look at it, if anyone, and how to end that.
export async function watchedLine(project) {
  const line = el('div', { class: 'row' });
  let chosen;
  try {
    chosen = await call('GET', '/v1/watcher', undefined, true);
  } catch {
    return null;
  }
  if (!chosen.session || !chosen.projects.some(one => sameProject(one, project))) return null;
  const words = el('span', { text: `Your session ${asText(chosen.session.name)} may look at this project's docket.` });
  fill(line, words, el('button', { type: 'button', class: 'quiet', text: 'Stop it looking here', onclick: async () => {
    try {
      // As it is by now: it may have been changed elsewhere since.
      const now = await call('GET', '/v1/watcher');
      if (now.session) await choose(now.session.id, now.projects.filter(one => !sameProject(one, project)));
      line.remove();
    } catch (error) {
      words.textContent = `Could not change it: ${asText(error.message)}`;
    }
  } }));
  return line;
}

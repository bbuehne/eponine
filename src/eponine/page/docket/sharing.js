import { call } from '../shared/api.js';
import { asText, el, fill } from '../shared/dom.js';
import { loadAll } from './live.js';
import { showProject } from './projects.js';
import { drawDiscord, loadStakeholder } from './stakeholders.js';
import { render, state } from './state.js';
import { watchedLine } from './watching.js';
import { loadWhom } from './whom.js';

// Mutes a project shared with you: its items still show here, but notify none
// of your devices. The server applies it to every session of the project.
export async function toggleMute(project) {
  const session = project.sessions && project.sessions[0];
  if (!session) return;
  try {
    const { muted } = await call('PUT', `/v1/targets/${encodeURIComponent(session.id)}/mute`, { muted: !project.muted });
    for (const target of project.sessions) {
      const known = state.targets.get(target.id);
      if (known) state.targets.set(target.id, { ...known, muted });
    }
  } catch (error) {
    window.alert(`Could not change the notifications: ${asText(error.message)}`);
  }
  render();
}

const sameRoot = (one, other) => asText(one).toLowerCase() === asText(other).toLowerCase();

export function drawSharing(project) {
  const box = el('div', { class: 'sharing' });
  fillSharing(box, project);
  return box;
}

async function fillSharing(box, project) {
  let shares;
  let teams;
  try {
    [shares, teams] = await Promise.all([call('GET', '/v1/shares', undefined, true), call('GET', '/v1/teams', undefined, true)]);
  } catch {
    box.replaceChildren();  // This sign-in can't manage shares: nothing to show.
    return;
  }
  if (project.owner) {
    const mine = shares.received.filter(one => one.owner === project.owner && one.person && (one.everything || one.project === project.name));
    box.replaceChildren(...mine.map(one => el('button', {
      type: 'button', class: 'quiet', text: one.everything ? `Leave everything ${project.owner} shares with me` : 'Leave this shared project',
      onclick: async () => {
        if (!window.confirm(one.everything ? `Stop seeing all of ${project.owner}'s projects?` : `Stop seeing ${project.label}?`)) return;
        await call('POST', `/v1/shares/${encodeURIComponent(one.id)}/remove`).catch(() => undefined);
        await loadAll();
        showProject(null);
      },
    })));
    return;
  }
  const error = el('p', { class: 'error', role: 'alert' });
  // Whether someone may send comments; and, where their answers go straight to
  // Claude, whether those do. The second goes with the first.
  const commentSwitches = one => {
    const may = el('input', { type: 'checkbox', checked: one.canComment, 'aria-label': `${one.person} may send comments on documents` });
    const through = el('input', { type: 'checkbox', checked: one.commentsThrough, 'aria-label': `Comments from ${one.person} go straight to Claude` });
    const further = el('label', { class: 'check', hidden: !one.canComment || !one.straightThrough }, [through, ' And they go straight to Claude, and its replies straight back: they can start it on a turn']);
    const change = async () => {
      const was = { may: one.canComment, through: one.commentsThrough };
      may.disabled = through.disabled = true;
      try {
        const now = await call('POST', `/v1/shares/${encodeURIComponent(one.id)}/comments`, { allowed: may.checked, through: may.checked && through.checked });
        Object.assign(one, { canComment: now.canComment, commentsThrough: now.commentsThrough });
        error.textContent = '';
      } catch (failure) {
        error.textContent = asText(failure.message);
        Object.assign(one, { canComment: was.may, commentsThrough: was.through });
      }
      may.checked = one.canComment;
      through.checked = one.commentsThrough;
      further.hidden = !one.canComment || !one.straightThrough;
      may.disabled = through.disabled = false;
    };
    may.addEventListener('change', change);
    through.addEventListener('change', change);
    return [el('label', { class: 'check' }, [may, ' May send comments on documents']), further];
  };
  const given = shares.given.filter(one => one.everything || (one.machine === project.machine && sameRoot(one.root, project.root)));
  const list = given.length
    ? el('ul', { class: 'share-list' }, given.map(one => el('li', {}, [
      el('span', { text: one.person ? one.person : `team ${asText(one.team)}` }),
      el('span', { class: 'muted', text: one.stakeholder ? 'stakeholder: its stakeholder questions only'
        : (one.everything ? 'all your projects: ' : '') + (!one.canAnswer ? 'sees' : one.straightThrough ? 'answers, straight through' : 'answers, with your OK') }),
      ...(one.person ? commentSwitches(one) : []),
      one.stakeholder && one.person ? el('label', { class: 'check' }, [el('input', { type: 'checkbox', checked: one.canUpload,
        'aria-label': `${one.person} may send files`, onchange: event => letSend(one, event.target) }), ' May send files, when a question asks for some']) : null,
      el('button', {
        type: 'button', class: 'quiet', text: 'Remove',
        onclick: async () => {
          if (!window.confirm(`Stop sharing ${one.everything ? 'all your projects' : project.name} with ${one.person || `team ${one.team}`}?`)) return;
          await call('POST', `/v1/shares/${encodeURIComponent(one.id)}/remove`).catch(() => undefined);
          fillSharing(box, project);
          loadWhom();
        },
      }),
    ])))
    : el('p', { class: 'muted', text: 'Not shared with anyone.' });
  const letSend = (one, box) => call('POST', '/v1/shares', { machine: one.machine, root: one.root, person: one.person, stakeholder: true, canUpload: box.checked })
    .then(() => loadStakeholder(true))
    .catch(failure => { error.textContent = asText(failure.message); box.checked = !box.checked; });
  const form = el('form', {
    class: 'share-form',
    onsubmit: async event => {
      event.preventDefault();
      const fields = event.target.elements;
      const who = fields.who.value;
      const stakeholder = fields.stakeholder.checked;
      const body = { ...(fields.everything.checked ? { everything: true } : { machine: project.machine, root: project.root }), canAnswer: !stakeholder && fields.answer.checked,
        straightThrough: !stakeholder && fields.answer.checked && fields.through.checked,
        canComment: fields.comment.checked,
        commentsThrough: !stakeholder && fields.answer.checked && fields.through.checked && fields.comment.checked && fields.comments.checked, stakeholder };
      if (who.startsWith('team:')) body.team = Number(who.slice(5));
      else body.person = fields.person.value.trim();
      if (!body.team && !body.person) return;
      try {
        await call('POST', '/v1/shares', body);
        fillSharing(box, project);
        loadWhom();
      } catch (failure) {
        error.textContent = asText(failure.message);
      }
    },
  }, [
    el('select', { name: 'who', 'aria-label': 'Share with' }, [
      el('option', { value: 'person', text: 'A person, by name' }),
      ...teams.teams.map(team => el('option', { value: `team:${team.id}`, text: `Team: ${team.name}` })),
    ]),
    el('input', { name: 'person', type: 'text', placeholder: 'Their name on this server', 'aria-label': 'Person', autocomplete: 'off' }),
    el('label', { class: 'check' }, [el('input', { name: 'answer', type: 'checkbox' }), ' Can answer']),
    el('label', { class: 'check' }, [el('input', { name: 'through', type: 'checkbox' }), ' Answers go straight to Claude (no OK from you)']),
    el('label', { class: 'check' }, [el('input', { name: 'comment', type: 'checkbox' }), ' Can send comments on documents (not for a team)']),
    el('label', { class: 'check' }, [el('input', { name: 'comments', type: 'checkbox' }), ' Comments go straight to Claude too, where answers do, and its replies straight back: they can start it on a turn']),
    el('label', { class: 'check' }, [el('input', { name: 'everything', type: 'checkbox' }), ' All my projects, and any I start later']),
    el('label', { class: 'check' }, [el('input', { name: 'stakeholder', type: 'checkbox' }),
      ' As a stakeholder instead: they see and answer this project\'s stakeholder questions only']),
    el('button', { type: 'submit', text: 'Share' }),
  ]);
  const approval = el('label', { class: 'check' }, [el('input', { type: 'checkbox', 'aria-label': 'Standing approval' }),
    ' Send this project\'s stakeholder questions without asking me first']);
  const looking = el('label', { class: 'check' }, [el('input', { type: 'checkbox', 'aria-label': 'Show me new custom pages first' }),
    ' But show me each new custom page first (a page Claude made itself)']);
  const session = project.sessions && project.sessions[0];
  const discord = el('div', { class: 'discord' });
  if (session) {
    const path = `/v1/targets/${encodeURIComponent(session.id)}/stakeholder-settings`;
    const box2 = approval.querySelector('input');
    const box3 = looking.querySelector('input');
    // Without standing approval everything waits, so there is nothing to except.
    const fit = () => { looking.hidden = !box2.checked; };
    call('GET', path, undefined, true).then(settings => {
      box2.checked = !settings.approveEach;
      box3.checked = settings.showNewPages;
      fit();
      drawDiscord(discord, path, settings, error);
    }).catch(() => { approval.hidden = true; looking.hidden = true; });
    const keeps = (box, body) => box.addEventListener('change', () => { fit(); call('PUT', path, body()).catch(failure => {
      error.textContent = asText(failure.message);
      box.checked = !box.checked;
      fit();
    }); });
    fit();
    keeps(box2, () => ({ approveEach: !box2.checked }));
    keeps(box3, () => ({ showNewPages: box3.checked }));
  }
  const watched = await watchedLine(project);
  fill(box,
    el('h3', { text: 'Shared with' }), list, form, error, watched, session ? approval : null, session ? looking : null, session ? discord : null,
    el('p', { class: 'hint', text: 'They see this project\'s questions and tasks, not your machine or folders. An answer from them is a prompt to your Claude: it waits for your OK unless you let it straight through. Comments on documents reach you only from people you let send them, and wait for your OK too, unless you let those straight through.' }),
  );
}

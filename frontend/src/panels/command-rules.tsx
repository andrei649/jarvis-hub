/* COMMAND RULES — terminal commands that run without asking (H482;
   GET/POST /api/permissions/command-rules, POST /api/permissions/{id}/revoke).

   Three lists, and the difference between them is the whole point:
   · in force    the owner approved the card; the command runs. Revoke ends it at once.
   · waiting     a card was filed; the command still asks. It is answered in the decision
                 inbox, where the request is shown whole. This panel cannot answer it.
   · suggested   read from the owner's own approvals in the signed audit log when this panel is
                 opened. "Ask for this rule" files the card and nothing else.
   A hub whose audit log does not verify suggests nothing, and the panel says so. */
import React, { useState } from 'react';
import { useApi, arr, mono, note as noteS, act, actA, Row, State, Tag } from '../panel-kit';

const RULES_PATH = '/api/permissions/command-rules';

const quiet = { ...noteS, fontSize: 'var(--n-fs-meta)', color: 'var(--ink-2)' };

const said = (err) => (err && err.body && (err.body.message || err.body.reason || err.body.detail)) || `error ${(err && err.status) || ''}`.trim();

function Place({ rule }) {
  return (
    <span style={{ flex: 1, minWidth: 0, overflowWrap: 'anywhere' }}>
      <code style={{ ...mono, color: 'var(--accent-light)' }}>{rule.pattern}</code>
      <span style={quiet}> · {rule.agent} on {rule.target} · {rule.folder || 'its default folder'}</span>
    </span>
  );
}

export function CommandRules({ onChange }: { onChange?: () => void }) {
  const { d, e, loading, reload } = useApi(RULES_PATH, true, true);
  const [note, setNote] = useState(null);
  const rules = arr(d, 'rules');
  const waiting = arr(d, 'waiting');
  const suggestions = d && d.suggestions;
  const items = arr(suggestions, 'items');
  const settled = (text) => { setNote({ text }); reload(); if (onChange) onChange(); };

  const revoke = (rule) => act(`/api/permissions/${encodeURIComponent(rule.id)}/revoke`, {},
    () => settled(`Ended. ${rule.pattern} asks again.`),
    (err) => setNote({ bad: true, text: `Not ended: ${said(err)}` }));
  const ask = (item) => actA(RULES_PATH,
    { pattern: item.pattern, target: item.target, agent: item.agent, folder: item.folder },
    (reply) => settled(`Card #${reply.task_id} waits in the decision inbox. ${item.pattern} asks until you approve it.`),
    (err) => setNote({ bad: true, text: `No card was filed: ${said(err)}` }));

  return (
    <section aria-label="Terminal commands without asking" style={{ marginTop: 12 }}>
      <div style={{ fontWeight: 600 }}>Terminal commands without asking</div>
      <State e={e} loading={loading} n={d ? 1 : 0} />
      {d && rules.length === 0 && <div style={quiet}>None. Every terminal command asks.</div>}
      {rules.map((rule) => (
        <Row key={rule.id}>
          <Tag c={rule.paused ? 'var(--amber)' : 'var(--green)'}>{rule.paused ? 'paused' : 'in force'}</Tag>
          <Place rule={rule} />
          {rule.paused && <span style={quiet}>asks, because {rule.paused}</span>}
          <button className="tool-btn" aria-label={`End the rule ${rule.pattern}`} onClick={() => revoke(rule)}>revoke</button>
        </Row>
      ))}
      {waiting.map((card) => (
        <Row key={card.task_id}>
          <Tag c="var(--amber)">not in force</Tag>
          <Place rule={card} />
          <span style={quiet}>card #{card.task_id} waits in the decision inbox</span>
        </Row>
      ))}
      {suggestions && suggestions.audited !== true && (
        <div role="status" style={{ ...quiet, color: 'var(--amber)' }}>
          Nothing is suggested: the audit log is missing or does not verify.
        </div>
      )}
      {items.length > 0 && <div style={{ ...quiet, marginTop: 6 }}>Suggested by your own approvals. Nothing changes until you approve a card.</div>}
      {items.map((item) => (
        <Row key={item.key}>
          <Tag>{item.times}× approved</Tag>
          <Place rule={item} />
          <span style={quiet} title={arr(item, 'examples').join('\n')}>e.g. {arr(item, 'examples')[0]}</span>
          <button className="tool-btn" aria-label={`Ask for the rule ${item.pattern}`} onClick={() => ask(item)}>ask for this rule</button>
        </Row>
      ))}
      {note && (
        <div role="alert" style={{ ...quiet, color: note.bad ? 'var(--amber)' : 'var(--ink-2)', marginTop: 6 }}>{note.text}</div>
      )}
    </section>
  );
}

/* H394: why a turn gave no whole answer, under the reply it belongs to.

   The hub names the failure once (agents/core/failure_surface.py) and sends the record in the
   turn's outcome. English shows the hub's own title and action, so a code this build does not
   know still reads right; Romanian has its words here, per code. */
import React from 'react';
import { defineStrings, fmt, pick } from './frame/strings';

export type TurnFailure = {
  code: string;
  source: 'provider' | 'local' | 'gateway';
  title: string;
  action: string;
  provider: string | null;
  model: string | null;
  status: number | null;
  retryable: boolean;
  retry_after: number | null;
  billing_url: string | null;
};

const object = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value);
const words = (value: unknown): value is string => typeof value === 'string' && !!value.trim() && value.length <= 600;
const name = (value: unknown): string | null => typeof value === 'string' && value.length <= 200 ? value : null;
const whole = (value: unknown): number | null => typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null;

/** The record, or nothing: a malformed one is never shown in part. */
export function turnFailure(value: unknown): TurnFailure | null {
  if (!object(value) || typeof value.code !== 'string' || !/^[a-z_]{1,40}$/.test(value.code)
    || !words(value.title) || !words(value.action)
    || (value.source !== 'provider' && value.source !== 'local' && value.source !== 'gateway')) return null;
  return {
    code: value.code, source: value.source, title: value.title, action: value.action,
    provider: name(value.provider), model: name(value.model), status: whole(value.status),
    retryable: value.retryable === true, retry_after: whole(value.retry_after),
    billing_url: typeof value.billing_url === 'string' && /^https:\/\/[a-z0-9.-]+(?:\/[\w./-]*)?$/.test(value.billing_url)
      ? value.billing_url : null,
  };
}

export const TURN_FAILURE_STRINGS = defineStrings({
  en: { label: 'Why there is no answer', provider: 'Provider error', local: 'Local model error', gateway: 'Nerva error', billing: 'Open the billing page' },
  ro: { label: 'De ce nu există un răspuns', provider: 'Eroare la furnizor', local: 'Eroare la modelul local', gateway: 'Eroare Nerva', billing: 'Deschide pagina de facturare' },
});

/** Title and action per code; {who} is the provider, {wait} the seconds it asked for. */
export const FAILURE_RO: Record<string, readonly [string, string]> = {
  model_not_found: ['Modelul cerut nu există la {who}.', 'Alege alt model.'],
  not_found: ['{who} nu are ce i s-a cerut.', 'Verifică modelul și adresa în Setări.'],
  auth: ['{who} a refuzat cheia sau contul.', 'Înlocuiește cheia în Setări, apoi întreabă din nou.'],
  billing: ['Contul de la {who} nu mai are credit.', 'Adaugă credit acolo sau alege alt model.'],
  rate_limited: ['{who} limitează cererile.', 'Întreabă din nou peste un minut sau alege alt model.'],
  overloaded: ['{who} este supraîncărcat.', 'Întreabă din nou peste un minut sau alege alt model.'],
  unreachable: ['{who} nu a putut fi contactat.', 'Verifică dacă rulează și dacă există rețea, apoi întreabă din nou.'],
  idle_timeout: ['{who} s-a oprit din răspuns înainte să termine.', '1. Cere mai puțină gândire (/reasoning low). 2. Dă-i mai mult timp: mărește agents.agent_timeout_seconds, sau agents.reasoning_timeout_seconds pentru un model care gândește. 3. Dacă în fața modelului este un proxy, mărește timpul cât așteaptă fără date.'],
  server_error: ['{who} a avut o eroare la el.', 'Întreabă din nou mai târziu sau alege alt model.'],
  context_overflow: ['Conversația este mai lungă decât poate citi modelul.', '1. Scurtează conversația cu /compress. 2. Începe una nouă cu /new. 3. Folosește un model, sau un context încărcat, cu o fereastră mai mare.'],
  content_policy: ['{who} a refuzat mesajul din cauza regulilor lui de conținut.', 'Spune-l altfel sau întreabă un model cu alte reguli.'],
  rejected: ['{who} nu a acceptat cererea.', 'Alege alt model sau începe o conversație nouă cu /new.'],
  not_sent: ['Nerva nu a trimis cererea.', 'Una dintre regulile sale a oprit-o. Jurnalul hubului spune care.'],
  internal: ['Nerva a eșuat când pregătea sau citea răspunsul.', 'Jurnalul hubului spune ce s-a întâmplat.'],
  error: ['Apelul către {who} a eșuat.', 'Întreabă din nou. Jurnalul hubului are felul erorii.'],
  deadline: ['Timpul pentru un răspuns s-a terminat.', 'Cere mai puțin sau mărește agents.agent_timeout_seconds (agents.reasoning_timeout_seconds pentru un model care gândește) în Setări.'],
  no_model: ['Niciun model nu a putut prelua mesajul.', 'Pornește LM Studio sau Ollama, ori alege un model din cloud în Setări.'],
};

/** The ChatGPT plan is signed in to and has no key: its own words for the two codes that name one. */
const SIGN_IN_RO: Record<string, readonly [string, string]> = {
  auth: ['Conectarea ta la ChatGPT s-a încheiat.', 'Conectează-te din nou din Consolă > Start > Integrări > Plan ChatGPT, apoi alege din nou modelul.'],
  refused: ['Planul ChatGPT nu a acceptat conectarea ta.', 'Întreabă din nou: Nerva reînnoiește întâi conectarea. Dacă refuzul rămâne, conectează-te din nou din Consolă > Start > Integrări > Plan ChatGPT; poate că planul sau spațiul de lucru nu permite folosirea în alte aplicații.'],
  rate_limited: ['Limita planului tău ChatGPT este atinsă deocamdată.', 'ChatGPT arată cât s-a folosit la Setări > Utilizare (chatgpt.com/settings/usage). Întreabă din nou mai târziu sau alege alt model.'],
};

/** Likewise for the Nous Portal account. */
const PORTAL_RO: Record<string, readonly [string, string]> = {
  auth: ['Nous Portal nu a acceptat conectarea ta.', 'Întreabă din nou: Nerva reînnoiește întâi conectarea. Dacă refuzul rămâne, conectează-te din nou din Consolă > Start > Integrări > Nous Portal.'],
};

function shown(failure: TurnFailure, lang?: string): readonly [string, string] {
  const signIn = lang === 'ro' && failure.provider === 'chatgpt-plan'
    ? SIGN_IN_RO[failure.code === 'auth' && failure.status ? 'refused' : failure.code] : undefined;
  if (signIn) return signIn;
  const ro = lang === 'ro' ? (failure.provider === 'nous-portal' && PORTAL_RO[failure.code]) || FAILURE_RO[failure.code] : undefined;
  if (!ro) return [`${failure.title}.`, failure.action];
  const who = failure.provider ?? (failure.source === 'local' ? 'Modelul local' : 'Furnizorul modelului');
  const action = failure.code === 'rate_limited' && failure.retry_after
    ? `Întreabă din nou peste ${failure.retry_after} s sau alege alt model.` : ro[1];
  return [fmt(ro[0], { who }), action];
}

export function TurnFailureNote({ failure, lang }: { failure?: TurnFailure | null; lang?: string }) {
  if (!failure) return null;
  const s = pick(TURN_FAILURE_STRINGS, lang);
  const [title, action] = shown(failure, lang);
  return (
    <aside className="n-turn__failure" data-failure={failure.code} data-source={failure.source} aria-label={s.label}>
      <p><strong>{s[failure.source]}{failure.status ? ` (HTTP ${failure.status})` : ''}:</strong> {title} {action}</p>
      {failure.billing_url && <a className="n-link" href={failure.billing_url} target="_blank" rel="noopener noreferrer">{s.billing}</a>}
    </aside>
  );
}

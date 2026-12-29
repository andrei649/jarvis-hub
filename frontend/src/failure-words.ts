/* H210 — a failed action in words a person can act on. The API client records the raw failure
   (api/client.ts); the notices and the Console's banner both read these words. */
import type { ActionFailure } from './api/client';
import { defineStrings, pick } from './frame/strings';

export const FAILURE_STRINGS = defineStrings({
  en: {
    storage_full: 'The hub ran out of storage space. Free some space on the machine that runs it, then check the change and try again.',
    unreachable: 'The hub did not answer. Check that it is running, then check the change before you try again.',
    timeout: 'The hub took too long to answer. It may still finish: check the change before you try again.',
    s401: 'not authorised', s403: 'refused (kernel denial or missing admin token)',
    s404: 'The hub does not have this item or this action any more. Reload the list.',
    s409: 'It changed somewhere else in the meantime, or the hub is busy with it. Reload it, then try again.',
    s413: 'It is too large for the hub to accept.',
    s422: 'The hub did not accept what was entered. Check the fields and try again.',
    s429: 'Too many requests in a short time. Wait a minute, then try again.',
    s502: 'Something the hub depends on did not answer. Check the change before you try again.',
    s500: 'The hub ran into an error. Check the change before you try again; its log says what happened.',
    other: 'The hub refused it.',
  },
  ro: {
    storage_full: 'Hubul nu mai are spațiu de stocare. Eliberează spațiu pe calculatorul lui, apoi verifică modificarea și încearcă din nou.',
    unreachable: 'Hubul nu a răspuns. Verifică dacă rulează, apoi verifică modificarea înainte să încerci din nou.',
    timeout: 'Hubul a răspuns prea greu. Poate termina totuși: verifică modificarea înainte să încerci din nou.',
    s401: 'neautorizat', s403: 'refuzat (refuz al kernelului sau lipsește tokenul de admin)',
    s404: 'Hubul nu mai are acest element sau această acțiune. Reîncarcă lista.',
    s409: 'S-a schimbat între timp în altă parte sau hubul lucrează la el. Reîncarcă, apoi încearcă din nou.',
    s413: 'Este prea mare ca să fie acceptat de hub.',
    s422: 'Hubul nu a acceptat ce s-a introdus. Verifică câmpurile și încearcă din nou.',
    s429: 'Prea multe cereri într-un timp scurt. Așteaptă un minut, apoi încearcă din nou.',
    s502: 'Ceva de care depinde hubul nu a răspuns. Verifică modificarea înainte să încerci din nou.',
    s500: 'Hubul a întâmpinat o eroare. Verifică modificarea înainte să încerci din nou; jurnalul lui spune ce s-a întâmplat.',
    other: 'Hubul a refuzat.',
  },
});

export function failureWords(failure: Pick<ActionFailure, 'status' | 'reason'>, lang: unknown): string {
  const s = pick(FAILURE_STRINGS, lang);
  if (failure.reason) return s[failure.reason];
  switch (failure.status) {
    case 401: return s.s401;
    case 403: return s.s403;
    case 404: case 410: return s.s404;
    case 409: return s.s409;
    case 413: return s.s413;
    case 400: case 422: return s.s422;
    case 429: return s.s429;
    case 502: case 503: case 504: return s.s502;
    default: return failure.status >= 500 ? s.s500 : s.other;
  }
}

/** A refusal (4xx) changed nothing. After a 5xx or no answer nobody can promise that. */
export const surelyRefused = (failure: Pick<ActionFailure, 'status'>): boolean => failure.status >= 400 && failure.status < 500;

/** What a person can paste when asking for help: no request body, only the hub's own words. */
export function failureDetail(failure: ActionFailure): string {
  return [new Date(failure.at).toISOString(), `${failure.method} ${failure.path}`, failure.status ? `HTTP ${failure.status}` : 'no answer',
    failure.reason, failure.said].filter(Boolean).join(' | ');
}

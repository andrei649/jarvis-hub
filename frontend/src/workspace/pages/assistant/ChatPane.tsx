/* The chat pane: the open conversation, the answer streaming in, and the composer.

   Streaming (spec §8): the question and an empty answer appear at once; `start` swaps in the
   stored rows, `sources` attaches the numbered citations, `token` appends text, `done`
   replaces the answer with the stored message (citations filtered to the ones used), and
   `error` turns it into an explained failure with no partial text. Stop aborts the request —
   the server records that answer as cancelled — and so does leaving the conversation. A
   refusal before the first event (busy conversation, rate limit) puts the question back in
   the composer, since nothing was stored; a rotated CSRF token is refreshed and the question
   re-sent once, as the JSON client does for its own requests.

   A new conversation is created on the first question, so opening the Assistant never leaves
   an empty conversation behind; the page then gives it its URL without moving focus.

   Focus: when the control the person used goes away — Send turning into Stop and back into a
   disabled Send, the Retry button of a failed answer, a suggested question of the empty state —
   focus moves to the question box instead of falling to <body> (WCAG 2.4.3). One status region
   announces "writing…", then "the answer is ready" (or why it failed).

   A failed answer re-reads the model posture at once (the server has just marked a dead model
   server down), so the chip and the notice above the composer agree with the failure; an answer
   that arrives while they still say the model is out re-reads it too (the server has just marked
   it up again), so they recover with the answer instead of at the next 30 s poll. What is
   typed in the composer is mirrored into the tab's draft store per conversation, so a session
   that ends under the person does not lose a long question. */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { createConversation, getConversation, sendFeedback, streamAnswer } from '../../api/chat';
import { getRun } from '../../api/reports';
import { isAbort } from '../../api/client';
import { eventJson } from '../../api/sse';
import type { ChatMessage, ChatStreamEvents, Citation, Conversation, Department, ModelPosture } from '../../api/types';
import { clearDraft, readDraft, writeDraft } from '../../app/drafts';
import { describeCode, describeError, errorCode, useErrorText } from '../../app/errors';
import { copyText } from '../../app/hooks';
import { readPref, writePref } from '../../app/storage';
import { useSession, useUser } from '../../app/session';
import { useWorkspace } from '../../app/workspace';
import { useI18n, type I18n } from '../../i18n';
import { navigate, useLocation } from '../../router';
import { modelState, useModelReason } from '../../shell/ModelChip';
import { Button, Dialog, EmptyState, LoadingBlock, Notice, TextArea, useToast } from '../../ui';
import { EmailRequestDialog } from '../shared/ApprovalDialogs';
import { ButtonLink } from '../shared/ButtonLink';
import { SourceDrawer } from '../shared/SourceDrawer';
import { scanLines, sourceLine } from '../shared/sourceLine';
import { useApprovalReadiness } from '../shared/useApprovalReadiness';
import { ReportForm } from '../reports/ReportForm';
import { Composer, MAX_QUESTION } from './Composer';
import { AssistantMessage, UserMessage, type LocalMessage } from './MessageItem';
import { suggestedPrompts } from './prompts';

const GUARDED_MODES = new Set(['redact', 'block']);
const NOTE_MAX = 1000;
const STICK_DISTANCE = 120;

type Phase = 'idle' | 'creating' | 'streaming';
type LoadState = 'idle' | 'loading' | 'ready' | 'error';

function draft(key: string, role: ChatMessage['role'], content: string, id: number): LocalMessage {
  return {
    key, id, role, content, citations: [], status: 'complete', error_code: null, error_reason: null, model: null, locality: null,
    latency_ms: null, feedback: null, created_at: Date.now() / 1000,
  };
}

/** The answer as plain Markdown for an email, with its sources listed (the chips do not travel). */
function emailBody(message: LocalMessage, i18n: Pick<I18n, 't'>): string {
  if (message.citations.length === 0) return message.content;
  const lines = message.citations.map((c) => `${c.n}. ${sourceLine(i18n, c)}`);
  return `${message.content}\n\n**${i18n.t('chat.sources')}**\n\n${lines.join('\n')}`;
}

function FeedbackNoteDialog({ message, onClose, onSaved }: { message: LocalMessage; onClose: () => void; onSaved: (saved: ChatMessage) => void }) {
  const i18n = useI18n();
  const { t } = i18n;
  const toast = useToast();
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (note.length > NOTE_MAX) { setError(t('common.tooLong', { max: NOTE_MAX })); return; }
    setBusy(true);
    setError(null);
    try {
      onSaved(await sendFeedback(message.id, { value: message.feedback === -1 ? -1 : 1, note: note.trim() }));
      toast.success(t('chat.feedback.saved'));
      onClose();
    } catch (err) {
      setError(describeError(i18n, err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog
      open onClose={onClose} title={t('chat.feedback.noteTitle')} description={t('chat.feedback.noteDesc')} busy={busy}
      footer={(
        <>
          <Button onClick={onClose} disabled={busy}>{t('common.cancel')}</Button>
          <Button variant="primary" type="submit" form="ws-feedback-note" busy={busy} disabled={!note.trim()}>{t('common.save')}</Button>
        </>
      )}
    >
      <form id="ws-feedback-note" className="ws-form" onSubmit={save} noValidate>
        <TextArea
          label={t('chat.feedback.note')} value={note} rows={4} error={error} onChange={(e) => setNote(e.target.value)}
          aside={t('common.charCount', { count: note.length, max: NOTE_MAX })} data-autofocus="true"
        />
      </form>
    </Dialog>
  );
}

export interface ChatPaneProps {
  conversationId: number | null;
  /** The department a new conversation is created in (the sidebar's current one). */
  department: Department;
  posture: ModelPosture | null;
  /** The pane's header row (title and conversation actions, owned by the page). */
  header: React.ReactNode;
  onCreated: (conversation: Conversation) => void;
  onLoaded: (conversation: Conversation) => void;
  /** Something changed server-side (new message, new title): the page refreshes its list. */
  onActivity: () => void;
  /** The person has no conversation yet (in this department): the empty chat welcomes them. */
  firstVisit?: boolean;
}

export function ChatPane({ conversationId, department, posture, header, onCreated, onLoaded, onActivity, firstVisit = false }: ChatPaneProps) {
  const i18n = useI18n();
  const { t } = i18n;
  const toast = useToast();
  const errorText = useErrorText();
  const reasonText = useModelReason();
  const user = useUser();
  const location = useLocation();
  const isAdmin = user.role === 'admin';
  const { refresh: refreshSession } = useSession();
  const { refreshPosture } = useWorkspace();
  const [messages, setMessages] = useState<LocalMessage[]>([]);
  const [conversation, setConversation] = useState<Conversation | null>(null);
  const [loadState, setLoadState] = useState<LoadState>('idle');
  const [loadError, setLoadError] = useState<unknown>(null);
  const [sourceUnavailable, setSourceUnavailable] = useState(false);
  const [reportOpenFor, setReportOpenFor] = useState<number | null>(null);
  const [selectedRun, setSelectedRun] = useState<{ key: string; id: number; name: string } | null>(null);
  const [selectionError, setSelectionError] = useState(false);
  const [selectionUnread, setSelectionUnread] = useState<unknown>(null);   // no answer about it: ask again
  const [selectionTick, setSelectionTick] = useState(0);
  const [reloadTick, setReloadTick] = useState(0);
  const [question, setQuestion] = useState('');
  const [composerError, setComposerError] = useState<string | null>(null);
  const [phase, setPhase] = useState<Phase>('idle');
  const [announcement, setAnnouncement] = useState('');
  const [citation, setCitation] = useState<Citation | null>(null);
  const [emailFor, setEmailFor] = useState<LocalMessage | null>(null);
  const [noteFor, setNoteFor] = useState<LocalMessage | null>(null);
  // First visit (no conversation yet, and not greeted in this browser): the empty chat greets the
  // person by name until they ask their first question.
  const welcomeKey = `welcomed.${user.id}`;
  const [greeted, setWelcomed] = useState(() => readPref(welcomeKey) === '1');
  const welcomed = greeted || !firstVisit;
  const abortRef = useRef<AbortController | null>(null);
  const stoppedRef = useRef(false);
  const composerRef = useRef<HTMLTextAreaElement>(null);
  const createdIdRef = useRef<number | null>(null);
  const keySeq = useRef(0);
  const scroller = useRef<HTMLDivElement>(null);
  const stickToBottom = useRef(true);
  const onLoadedRef = useRef(onLoaded);
  onLoadedRef.current = onLoaded;

  const nextKey = () => { keySeq.current += 1; return `m${keySeq.current}`; };
  const draftKey = `composer.${conversationId ?? `new.${department.id}`}`;
  const sourceParam = new URLSearchParams(location.search).get('reportRun');
  const sourceKey = `${conversationId}:${sourceParam}`;
  const sourceRequested = sourceParam !== null && !conversation?.report_linked;
  const selectedSource = selectedRun?.key === sourceKey ? selectedRun : null;
  const sourceBlocked = sourceRequested && !selectedSource;
  const focusComposer = () => composerRef.current?.focus();
  /** After an answer settles: back to the question box when focus sat in the composer (its button
      changed under it) or was lost; a person reading a citation elsewhere keeps their place. */
  const restoreFocus = () => {
    const active = document.activeElement;
    const box = composerRef.current;
    if (!box) return;
    if (!active || active === document.body || (box.form && box.form.contains(active))) box.focus();
  };
  const withKeys = (list: ChatMessage[]): LocalMessage[] => list.map((m) => ({ ...m, key: `s${m.id}` }));

  useEffect(() => () => abortRef.current?.abort(), []);
  useEffect(() => setReportOpenFor(null), [conversationId]);

  useEffect(() => {
    setSelectedRun(null);
    setSelectionError(false);
    setSelectionUnread(null);
    if (!sourceRequested || !conversationId || loadState !== 'ready' || conversation?.id !== conversationId || conversation.report_linked) return;
    if (!sourceParam || !/^[1-9]\d*$/.test(sourceParam) || !Number.isSafeInteger(Number(sourceParam))) {
      setSelectionError(true);
      return;
    }
    let alive = true;
    getRun(Number(sourceParam)).then((run) => {
      if (!alive) return;
      if (run.id !== Number(sourceParam) || run.origin_conversation_id !== conversationId
        || (run.report?.department_id ?? run.department_id) !== conversation.department_id
        || run.status !== 'succeeded' || !run.content_md?.trim()) {
        setSelectionError(true);
        return;
      }
      setSelectedRun({ key: sourceKey, id: run.id, name: run.report?.name ?? run.report_name ?? t('chat.connectedReportFallback') });
    }).catch((err) => {
      if (!alive) return;
      if (errorCode(err) === 'timeout' || errorCode(err) === 'network_error') setSelectionUnread(err);
      else setSelectionError(true);
    });
    return () => { alive = false; };
  }, [sourceKey, loadState, conversation, conversationId, selectionTick]);

  // Each conversation (and each department's new chat) has its own unsent draft.
  useEffect(() => {
    if (conversationId !== null && conversationId === createdIdRef.current) return;
    setQuestion(readDraft<string>(user.id, draftKey) ?? '');
  }, [draftKey]);

  useEffect(() => {
    if (conversationId !== null && conversationId === createdIdRef.current) return undefined;
    abortRef.current?.abort();
    createdIdRef.current = null;
    setComposerError(null);
    setSourceUnavailable(false);
    if (conversationId === null) {
      setMessages([]);
      setConversation(null);
      setLoadState('idle');
      return undefined;
    }
    let alive = true;
    setLoadState('loading');
    getConversation(conversationId).then((detail) => {
      if (!alive) return;
      setConversation(detail.conversation);
      setSourceUnavailable(Boolean(detail.conversation.report_linked && !detail.conversation.report_run_id));
      setMessages(withKeys(detail.messages ?? []));
      setLoadState('ready');
      stickToBottom.current = true;
      onLoadedRef.current(detail.conversation);
    }).catch((err) => {
      if (!alive) return;
      setLoadError(err);
      setLoadState('error');
    });
    return () => { alive = false; };
  }, [conversationId, reloadTick]);

  // Follow the conversation downwards; an empty chat reads from its top (greeting first).
  useEffect(() => {
    const node = scroller.current;
    if (!node) return;
    if (messages.length === 0) node.scrollTop = 0;
    else if (stickToBottom.current) node.scrollTop = node.scrollHeight;
  }, [messages]);

  const departmentId = conversation?.department_id ?? department.id;
  const hasAnswers = messages.some((m) => m.role === 'assistant' && m.status === 'complete' && m.id > 0);
  const email = useApprovalReadiness('email.send', departmentId, hasAnswers);

  const patch = (key: string, change: Partial<LocalMessage> | ((m: LocalMessage) => Partial<LocalMessage>)) => {
    setMessages((list) => list.map((m) => (m.key === key ? { ...m, ...(typeof change === 'function' ? change(m) : change) } : m)));
  };

  const stream = async (id: number, text: string, retried = false): Promise<void> => {
    const userKey = nextKey();
    const replyKey = nextKey();
    stickToBottom.current = true;
    setMessages((list) => [...list, draft(userKey, 'user', text, -1), { ...draft(replyKey, 'assistant', '', -2), status: 'pending', streaming: true }]);
    const controller = new AbortController();
    abortRef.current = controller;
    stoppedRef.current = false;
    setPhase('streaming');
    setAnnouncement(t('chat.streaming'));
    let started = false;
    let settled = false;
    const fail = (code: string, reason?: string) => {
      if (code === 'source_unavailable') {
        if (selectedSource) { setSelectedRun(null); setSelectionError(true); }
        else setSourceUnavailable(true);
      }
      settled = true;
      const byUser = code === 'cancelled' && stoppedRef.current;
      patch(replyKey, { status: 'error', error_code: code, error_reason: reason, stopped_by_user: byUser, content: '', citations: [], streaming: false });
      setAnnouncement(code === 'cancelled' ? t(byUser ? 'chat.stopped' : 'chat.interrupted') : `${t('chat.error.title')}: ${describeCode(i18n, code, reason)}`);
      // The server marks a model server that failed us down at once: show it everywhere now.
      if (code !== 'cancelled') void refreshPosture();
    };
    try {
      for await (const event of streamAnswer(id, text, controller.signal, selectedSource?.id)) {
        started = true;
        if (event.event === 'start') {
          const data = eventJson<ChatStreamEvents['start']>(event);
          setMessages((list) => list.map((m) => {
            if (m.key === userKey && data.user_message) return { ...data.user_message, key: userKey };
            if (m.key === replyKey) return { ...m, id: data.assistant_message_id };
            return m;
          }));
        } else if (event.event === 'sources') {
          patch(replyKey, { citations: eventJson<ChatStreamEvents['sources']>(event).citations ?? [] });
        } else if (event.event === 'token') {
          const piece = eventJson<ChatStreamEvents['token']>(event).t ?? '';
          patch(replyKey, (m) => ({ content: m.content + piece }));
        } else if (event.event === 'done') {
          const final = eventJson<ChatStreamEvents['done']>(event).assistant_message;
          settled = true;
          patch(replyKey, { ...final, citations: final.citations ?? [], streaming: false });
          setAnnouncement(t('chat.answerReady'));
          // The answer can finish before the first availability read returns.
          void refreshPosture();
        } else if (event.event === 'error') {
          const failure = eventJson<ChatStreamEvents['error']>(event);
          fail(failure.error, failure.reason ?? failure.assistant_message?.error_reason ?? undefined);
        }
      }
      if (!settled) fail(controller.signal.aborted ? 'cancelled' : 'network_error');
    } catch (err) {
      if (isAbort(err)) {
        fail('cancelled');
      } else if (!started) {
        // Refused before anything was stored: re-send once on a rotated token, else the
        // question goes back to the composer.
        setMessages((list) => list.filter((m) => m.key !== userKey && m.key !== replyKey));
        if (!retried && errorCode(err) === 'csrf_failed' && await refreshSession()) {
          if (abortRef.current === controller) abortRef.current = null;
          await stream(id, text, true);
          return;
        }
        setQuestion(text);
        if (errorCode(err) === 'source_unavailable') {
          if (selectedSource) { setSelectedRun(null); setSelectionError(true); }
          else setSourceUnavailable(true);
        }
        writeDraft(user.id, `composer.${id}`, text);
        setComposerError(errorCode(err) === 'source_unavailable' ? null : errorText(err));
        setAnnouncement('');
      } else {
        fail(errorCode(err) ?? 'network_error');
      }
    } finally {
      if (abortRef.current === controller) abortRef.current = null;
      setPhase('idle');
      restoreFocus();
      onActivity();
    }
  };

  const ask = async (content: string) => {
    const text = content.trim();
    if (!text || phase !== 'idle' || sourceUnavailable || sourceBlocked || loadState === 'loading' || loadState === 'error' || (conversation?.report_linked && !conversation.report_run_id)) return;
    if (text.length > MAX_QUESTION) { setComposerError(t('common.tooLong', { max: MAX_QUESTION })); return; }
    setComposerError(null);
    setQuestion('');
    clearDraft(user.id, draftKey);
    if (!greeted) { writePref(welcomeKey, '1'); setWelcomed(true); }
    let id = conversationId;
    if (id === null) {
      setPhase('creating');
      try {
        const created = await createConversation(department.id);
        id = created.id;
        createdIdRef.current = created.id;
        setConversation(created);
        setLoadState('ready');
        onCreated(created);
      } catch (err) {
        setPhase('idle');
        setQuestion(text);
        writeDraft(user.id, draftKey, text);
        setComposerError(errorText(err));
        return;
      }
    }
    await stream(id, text);
  };

  const retry = (index: number) => {
    const asked = [...messages.slice(0, index)].reverse().find((m) => m.role === 'user');
    // The Retry button disappears with the failed answer: keep focus in the composer.
    focusComposer();
    if (asked) void ask(asked.content);
  };

  const replace = (saved: ChatMessage) => {
    setMessages((list) => list.map((m) => (m.id === saved.id ? { ...m, ...saved, key: m.key } : m)));
  };

  const rate = async (message: LocalMessage, value: 1 | -1) => {
    const next = message.feedback === value ? 0 : value;
    patch(message.key, { feedback: next });
    try {
      replace(await sendFeedback(message.id, { value: next }));
      if (next !== 0) toast.success(t('chat.feedback.thanks'));
    } catch (err) {
      patch(message.key, { feedback: message.feedback });
      toast.error(errorText(err));
    }
  };

  const copy = async (message: LocalMessage) => {
    if (await copyText([message.content, ...scanLines({ t }, message.citations)].join('\n\n'))) toast.success(t('chat.copied'));
    else toast.info(t('chat.copyFailed'));
  };

  const questionBefore = (message: LocalMessage): string => {
    const index = messages.findIndex((m) => m.key === message.key);
    return [...messages.slice(0, index)].reverse().find((m) => m.role === 'user')?.content ?? '';
  };

  const stop = useCallback(() => { stoppedRef.current = true; abortRef.current?.abort(); }, []);
  /** Re-reads the conversation from the server, including one this pane created. */
  const reload = () => { createdIdRef.current = null; setReloadTick((n) => n + 1); };

  const guarded = Boolean(posture?.guardrails_mode && GUARDED_MODES.has(posture.guardrails_mode.toLowerCase()));
  const unavailable = posture !== null && modelState(posture) === 'unavailable';
  const showEmpty = loadState !== 'loading' && loadState !== 'error' && messages.length === 0 && !conversation?.report_linked;
  const reportUnavailable = sourceUnavailable || (conversation?.report_linked === true && !conversation.report_run_id);
  const clearSource = () => {
    setSourceUnavailable(false);
    navigate(`/assistant/${conversationId}`, { replace: true, quiet: true });
  };
  const lastIndex = messages.length - 1;

  return (
    <section className="ws-chat" aria-labelledby="ws-chat-title">
      <header className="ws-chat__head">{header}</header>
      <div
        ref={scroller} className="ws-chat__scroll"
        onScroll={(event) => {
          const node = event.currentTarget;
          stickToBottom.current = node.scrollHeight - node.scrollTop - node.clientHeight < STICK_DISTANCE;
        }}
      >
        {loadState === 'ready' && reportUnavailable && <Notice tone="warning">{t('chat.reportUnavailable')}</Notice>}
        {loadState === 'ready' && !reportUnavailable && conversation?.report_run_id && (
          <div className="ws-chat__note">
            {t('chat.connectedReport')}{' '}
            <ButtonLink to={`/report-runs/${conversation.report_run_id}`} size="sm" icon="file">
              {conversation.report_run_title || t('chat.connectedReportFallback')}
            </ButtonLink>
          </div>
        )}
        {loadState === 'loading' && <LoadingBlock label={t('common.loading')} lines={4} />}
        {loadState === 'error' && (errorCode(loadError) === 'not_found'
          ? <EmptyState icon="chat" title={t('chat.notFound.title')} body={t('chat.notFound.body')} action={<ButtonLink to="/assistant" variant="primary" icon="plus">{t('assistant.list.new')}</ButtonLink>} />
          : <Notice tone="danger" live="assertive" action={<Button size="sm" icon="refresh" onClick={reload}>{t('common.retry')}</Button>}>{describeError(i18n, loadError)}</Notice>)}
        {showEmpty && (
          <div className="ws-chat-empty">
            <p className="ws-chat-empty__title">{welcomed ? t('chat.empty.title') : t('chat.empty.welcome', { name: user.name.split(/\s+/)[0] || user.name })}</p>
            <p className="ws-chat-empty__body">{t(welcomed ? 'chat.empty.body' : 'chat.empty.welcomeBody', { department: department.name })}</p>
            {(department.ready_document_count ?? department.document_count) === 0 && (
              <Notice tone="warning" action={<ButtonLink to="/documents" size="sm">{t('chat.empty.uploadLink')}</ButtonLink>}>
                {(department.document_count ?? 0) > 0
                  ? t('chat.empty.noReadyDocuments', { department: department.name })
                  : t('chat.empty.noDocuments', { department: department.name })}
              </Notice>
            )}
            <p className="ws-chat-empty__label" id="ws-prompts-label">{t('chat.empty.prompts')}</p>
            <ul className="ws-prompts" aria-labelledby="ws-prompts-label">
              {suggestedPrompts(department).map((key) => (
                <li key={key}>
                  <button type="button" className="ws-prompt" disabled={phase !== 'idle' || reportUnavailable} onClick={() => { focusComposer(); void ask(t(key)); }}>
                    <span>{t(key)}</span>
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}
        {messages.length > 0 && (
          <ol className="ws-chat__list" aria-label={t('chat.label')}>
            {messages.map((message, index) => (message.role === 'user'
              ? <UserMessage key={message.key} message={message} />
              : (
                <AssistantMessage
                  key={message.key} message={message} isLast={index === lastIndex}
                  onCite={setCitation} onRetry={() => retry(index)} onReload={reload}
                  onCopy={() => void copy(message)} onRate={(value) => void rate(message, value)} onNote={() => setNoteFor(message)}
                  onEmail={email.smtpReady === false ? undefined : () => setEmailFor(message)}
                />
              )))}
          </ol>
        )}
      </div>
      <div className="ws-chat__foot">
        {loadState === 'ready' && sourceRequested && !conversation?.report_linked && (selectedSource ? (
          <div className="ws-chat__note">
            {t('chat.selectedReport')}{' '}
            <ButtonLink to={`/report-runs/${selectedSource.id}`} size="sm" icon="file" className="ws-chat__edition">
              <span className="ws-truncate" title={selectedSource.name}>{selectedSource.name}</span> · #{selectedSource.id}
            </ButtonLink>{' '}
            <Button size="sm" variant="ghost" onClick={clearSource}>{t('chat.clearReport')}</Button>
          </div>
        ) : selectionUnread ? (
          <Notice tone="warning" action={<>
            <Button size="sm" icon="refresh" onClick={() => setSelectionTick((n) => n + 1)}>{t('common.retry')}</Button>{' '}
            <Button size="sm" variant="ghost" onClick={clearSource}>{t('chat.clearReport')}</Button>
          </>}>{describeError(i18n, selectionUnread)}</Notice>
        ) : selectionError ? (
          <Notice tone="warning" action={<Button size="sm" onClick={clearSource}>{t('chat.clearReport')}</Button>}>{t('chat.reportSelectionUnavailable')}</Notice>
        ) : <LoadingBlock label={t('common.loading')} lines={1} />)}
        {loadState === 'ready' && conversation && !conversation.report_linked && !sourceRequested && !sourceUnavailable && (
          <Button size="sm" variant="ghost" icon="chart" onClick={() => setReportOpenFor(conversation.id)}>{t('chat.scheduleReport')}</Button>
        )}
        {unavailable && posture && (
          <Notice
            tone="warning"
            action={isAdmin ? <ButtonLink to="/admin/organisation" size="sm">{t('chat.adminLink')}</ButtonLink> : undefined}
          >
            {t('chat.modelUnavailable', { reason: reasonText(posture.reason) })}
          </Notice>
        )}
        {guarded && !unavailable && <p className="ws-chat__note"><span aria-hidden="true">ⓘ</span> {t('chat.guardrails')}</p>}
        <Composer
          value={question}
          disabled={reportUnavailable || sourceBlocked || (conversationId !== null && loadState !== 'ready')}
          onChange={(value) => { setQuestion(value); writeDraft(user.id, draftKey, value); if (composerError) setComposerError(null); }}
          onSubmit={() => void ask(question)} onStop={stop} phase={phase} error={composerError}
          placeholder={t('chat.composer.placeholder')} shortPlaceholder={t('chat.composer.placeholderShort')}
          inputRef={composerRef}
        />
      </div>
      <p className="ws-sr-only" role="status" aria-live="polite">{announcement}</p>
      <SourceDrawer citation={citation} context="answer" onClose={() => setCitation(null)} />
      {reportOpenFor !== null && reportOpenFor === conversationId && conversation && !conversation.report_linked && (
        <ReportForm report={null} defaultDepartmentId={conversation.department_id} originConversationId={conversation.id}
          onClose={() => setReportOpenFor(null)} onSaved={(saved) => navigate(`/reports/${saved.id}`)} />
      )}
      {emailFor && (
        <EmailRequestDialog
          onClose={() => setEmailFor(null)} departmentId={departmentId} departmentName={department.name}
          source={{ type: 'message', id: emailFor.id }}
          defaultSubject={t('chat.email.subject', { title: questionBefore(emailFor).replace(/\s+/g, ' ').slice(0, 120) })}
          defaultBody={emailBody(emailFor, { t })}
        />
      )}
      {noteFor && <FeedbackNoteDialog message={noteFor} onClose={() => setNoteFor(null)} onSaved={replace} />}
    </section>
  );
}

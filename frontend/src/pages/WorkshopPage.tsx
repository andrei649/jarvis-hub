import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Markdown } from '../markdown';
import { clearWorkshopImport, editWorkshopImport, readWorkshopImport } from '../workshop-import';
import { onOwnerSession } from '../api/owner-session';
import { dropNamedOnPage, namedOnPage, useNamedOnPage } from '../hud-routing';
import type { WorkshopCardRef, WorkshopNodeCitation } from '../workshop-card-ref';
import { fmt, pick, type Lang } from '../frame/strings';
import {
  createWorkshopBoard,
  createWorkshopCard,
  deleteWorkshopBoard,
  deleteWorkshopCard,
  getWorkshopBoard,
  listWorkshopBoards,
  mutateWorkshopComment,
  proposeWorkshopCard,
  applyWorkshopProposal,
  refineWorkshopBoard,
  updateWorkshopBoard,
  updateWorkshopCard,
} from '../workshop-studio/api';
import { DataChartLens, parseDataset } from '../workshop-studio/DataChartLens';
import { MissionCheckpointStrip } from '../workshop-studio/MissionCheckpointStrip';
import { RevisionSources, WorkshopSources, sourceLines, type GalaxyRefreshRequest } from '../workshop-studio/WorkshopSources';
import { SaveCardToVault } from '../workshop-studio/SaveCardToVault';
import { GalaxySource } from '../workshop-studio/GalaxySource';
import { MeetingReview } from '../workshop-studio/MeetingReview';
import { WorkshopHandoff } from '../workshop-studio/WorkshopHandoff';
import { useChatReturn, type ReturnChat } from '../workshop-studio/chat-return';
import { WorkshopBoardTasks } from '../workshop-studio/WorkshopBoardTasks';
import { WorkshopDeepResearch } from '../workshop-studio/WorkshopDeepResearch';
import { WorkshopSearch } from '../workshop-studio/WorkshopSearch';
import { CardConversation } from '../workshop-studio/CardConversation';
import { InteractivePreview, parseInteractivePreview } from '../workshop-studio/InteractivePreview';
import { OfficeFileEditor, removeBoardOfficeFile } from '../workshop-studio/OfficeFileEditor';
import { WORKSHOP_STRINGS } from '../workshop-studio/strings';
import { detectDiagramKind, parseFlowchart, SvgDiagramRenderer } from '../workshop-studio/SvgDiagramRenderer';
import type {
  CardKind,
  ContextRefKind,
  SourceRange,
  StylePresetId,
  WorkshopBoard,
  WorkshopBoardSummary,
  WorkshopContextRef,
  WorkshopCard,
  WorkshopProposal,
  WorkshopSelection,
} from '../workshop-studio/types';
import { VersionDiffView } from '../workshop-studio/VersionDiffView';
import './pages.css';
import './WorkshopPage.css';

export interface WorkshopPageProps {
  lang: Lang | string;
  demo?: boolean;
  returnChat?: ReturnChat;
  onDiscussCard?: (ref: WorkshopCardRef) => void;
}

function workshopError(err: any): string {
  const reason = err?.body?.error || err?.body?.reason || err?.body?.detail;
  return reason ? `${String(reason).replace(/_/g, ' ')} (${err.status || 'error'})`
    : String(err?.message || 'Request failed');
}

/** The address of one board: /v2/workshop#workshop-board=<id> (the Ctrl K search, H189). */
const BOARD = 'workshop-board';

const pendingStorageKey = 'nerva.workshop.pending-proposals';
type PendingId = { cardId: string; proposalId: string };
const opaqueId = (value: unknown): value is string => typeof value === 'string'
  && /^[A-Za-z0-9_-]{1,256}$/.test(value);

type CardReturn = WorkshopCardRef | 'invalid' | null;
function cardReturnFromHash(hash: string): CardReturn {
  if (!hash.startsWith('#workshop-card=')) return null;
  const match = /^#workshop-card=([A-Za-z0-9_-]{1,256})\/([A-Za-z0-9_-]{1,256})\/([1-9][0-9]*)$/.exec(hash);
  if (!match) return 'invalid';
  const version = Number(match[3]);
  return Number.isSafeInteger(version) ? { boardId: match[1], cardId: match[2], version } : 'invalid';
}

function readPendingIds(): Record<string, PendingId> {
  try {
    const raw = sessionStorage.getItem(pendingStorageKey);
    if (!raw || raw.length > 8192) return {};
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {};
    return Object.fromEntries(Object.entries(parsed).filter(([boardId, entry]) =>
      opaqueId(boardId) && entry && typeof entry === 'object' && !Array.isArray(entry)
      && Object.keys(entry).length === 2 && opaqueId((entry as PendingId).cardId)
      && opaqueId((entry as PendingId).proposalId))) as Record<string, PendingId>;
  } catch { return {}; }
}

function writePendingIds(entries: Record<string, PendingId>) {
  try {
    if (Object.keys(entries).length) sessionStorage.setItem(pendingStorageKey, JSON.stringify(entries));
    else sessionStorage.removeItem(pendingStorageKey);
  } catch { /* Session storage may be blocked; in-memory review still works. */ }
}

export function WorkshopPage({ lang, demo = false, onDiscussCard, returnChat }: WorkshopPageProps) {
  const chatReturn = useChatReturn(demo ? undefined : returnChat);
  const s = pick(WORKSHOP_STRINGS, lang);
  const isRo = lang === 'ro';

  const [boards, setBoards] = useState<WorkshopBoardSummary[]>([]);
  const [presets, setPresets] = useState<import('../workshop-studio/types').StylePreset[]>([]);
  const [board, setBoard] = useState<WorkshopBoard | null>(null);
  const boardRef = useRef<WorkshopBoard | null>(null);
  boardRef.current = board;
  const [loading, setLoading] = useState<boolean>(true);
  const [loadErr, setLoadErr] = useState<string | { ro: string; en: string } | null>(null);
  const [actionErr, setActionErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const activeBoardId = useRef<string | null>(null);
  const [initialCardReturn] = useState(() => window.location.hash
    ? cardReturnFromHash(window.location.hash) : readWorkshopImport()?.source ?? null);
  const [cardReturnNotice, setCardReturnNotice] = useState<{ ro: string; en: string } | null>(null);
  const [focusCardId, setFocusCardId] = useState<string | null>(null);
  const pendingIds = useRef<Record<string, PendingId> | null>(null);
  pendingIds.current ??= readPendingIds();
  const rememberPending = (boardId: string, entry: PendingId) => {
    const next = { ...pendingIds.current };
    delete next[boardId];
    next[boardId] = entry;
    pendingIds.current = next;
    writePendingIds(next);
  };
  const forgetPending = (boardId: string) => {
    if (!pendingIds.current?.[boardId]) return;
    const next = { ...pendingIds.current };
    delete next[boardId];
    pendingIds.current = next;
    writePendingIds(next);
  };
  const requestId = useRef(0);
  const [pendingImport, setPendingImport] = useState(() => readWorkshopImport());
  const [linkReply, setLinkReply] = useState(false);
  useEffect(() => onOwnerSession(() => setPendingImport(readWorkshopImport())), []);
  useEffect(() => setLinkReply(false), [board?.id, pendingImport?.id]);

  const [selectedCardId, setSelectedCardId] = useState<string | null>(null);
  const [createdCardId, setCreatedCardId] = useState<string | null>(null);
  const [reviewCardId, setReviewCardId] = useState<string | null>(null);
  const [editingCardId, setEditingCardId] = useState<string | null>(null);
  const [editDraft, setEditDraft] = useState<string>('');
  const [selectedNodeAnchor, setSelectedNodeAnchor] = useState<{ cardId: string; nodeId: string; label?: string } | null>(null);
  const [selectionMode, setSelectionMode] = useState<'whole' | 'lines' | 'data_row' | 'diagram_node'>('lines');
  const [selectionStart, setSelectionStart] = useState(1);
  const [selectionEnd, setSelectionEnd] = useState(1);
  const [selectionRow, setSelectionRow] = useState(0);
  const [pendingProposal, setPendingProposal] = useState<{ boardId: string; cardId: string; value: WorkshopProposal } | null>(null);
  const [recoveryNotice, setRecoveryNotice] = useState<'recovered' | 'expired' | null>(null);
  const [acceptedHunkIds, setAcceptedHunkIds] = useState<string[]>([]);
  const [lastAccepted, setLastAccepted] = useState<{ boardId: string; cardId: string; baseVersion: number; appliedVersion: number } | null>(null);

  const boardSelectRef = useRef<HTMLSelectElement>(null);
  const newBoardButton = useRef<HTMLButtonElement>(null);
  const addCardButton = useRef<HTMLButtonElement>(null);
  const [creatingBoard, setCreatingBoard] = useState<boolean>(false);
  const [newBoardTitle, setNewBoardTitle] = useState<string>('');
  const [newBoardGoal, setNewBoardGoal] = useState<string>('');

  const [creatingCard, setCreatingCard] = useState<boolean>(false);
  const [newCardTitle, setNewCardTitle] = useState<string>('');
  const [newCardKind, setNewCardKind] = useState<CardKind>('markdown');
  const [newCardContent, setNewCardContent] = useState<string>('');

  const [addingContext, setAddingContext] = useState<boolean>(false);
  const [ctxKind, setCtxKind] = useState<ContextRefKind>('vault');
  const [ctxRef, setCtxRef] = useState<string>('');
  const [sourceFile, setSourceFile] = useState<File | null>(null);

  const [sourceRange, setSourceRange] = useState<SourceRange>();
  const [instruction, setInstruction] = useState<string>('');
  const [targetKind, setTargetKind] = useState<CardKind | 'interactive'>('diagram');
  const [refining, setRefining] = useState<boolean>(false);
  const [copiedToast, setCopiedToast] = useState<boolean>(false);
  const busyRef = useRef(false);

  const runOnBoard = async (id: string, operation: () => Promise<unknown>): Promise<boolean> => {
    if (busyRef.current || activeBoardId.current !== id) return false;
    const seq = ++requestId.current;
    busyRef.current = true;
    setBusy(true);
    setActionErr(null);
    try {
      await operation();
      try {
        const current = await getWorkshopBoard(id);
        if (activeBoardId.current === id && requestId.current === seq) setBoard(current.board);
      } catch (err: any) {
        if (activeBoardId.current === id) setActionErr(`Saved, but board reload failed: ${workshopError(err)}`);
      }
      return true;
    } catch (err: any) {
      if (activeBoardId.current === id) setActionErr(workshopError(err));
      return false;
    } finally { busyRef.current = false; setBusy(false); }
  };

  const loadBoardById = useCallback(async (id: string, returned?: WorkshopCardRef) => {
    const seq = ++requestId.current;
    activeBoardId.current = id;
    if (namedOnPage(BOARD) !== id) dropNamedOnPage(BOARD);   // another board now
    setLoadErr(null);
    setBoard(null);
    setCreatedCardId(null);
    setSelectedCardId(null);
    setCardReturnNotice(null);
    setFocusCardId(null);
    setReviewCardId(null);
    setEditingCardId(null);
    setSelectedNodeAnchor(null);
    setPendingProposal(null);
    setAcceptedHunkIds([]);
    setRecoveryNotice(null);
    setLastAccepted(null);
    setCreatingBoard(false);
    setCreatingCard(false);
    setNewCardTitle('');
    setNewCardContent('');
    setAddingContext(false);
    setCtxRef('');
    setSourceRange(undefined);
    setSourceFile(null);
    setInstruction('');
    try {
      const stored = pendingIds.current?.[id];
      const res = await getWorkshopBoard(id, stored?.proposalId);
      if (seq === requestId.current && activeBoardId.current === id) {
        setBoard(res.board);
        if (returned) {
          const card = res.board.cards.find((item) => item.id === returned.cardId);
          if (!card) {
            setCardReturnNotice({ ro: 'Cardul cerut nu mai există pe această planșă.', en: 'The requested card is missing from this board.' });
          } else {
            const latest = card.versions[card.versions.length - 1];
            setSelectedCardId(card.id);
            setFocusCardId(card.id);
            if (latest?.version !== returned.version) setCardReturnNotice({
              ro: `Cardul s-a schimbat. Ai cerut v${returned.version}, iar versiunea curentă este v${latest?.version ?? '—'}.`,
              en: `Card changed: requested v${returned.version}, current version is v${latest?.version ?? '—'}.`,
            });
          }
        }
        if (stored) {
          const pending = res.pending;
          if (pending?.card_id === stored.cardId && pending.proposal?.id === stored.proposalId
            && res.board.cards.some((card) => card.id === stored.cardId)) {
            setPendingProposal({ boardId: id, cardId: stored.cardId, value: pending.proposal });
            setReviewCardId(stored.cardId);
            setRecoveryNotice('recovered');
          } else {
            forgetPending(id);
            setRecoveryNotice('expired');
          }
        }
      }
    } catch (err: any) {
      if (seq === requestId.current) setLoadErr(returned
        ? { ro: 'Planșa cerută nu este disponibilă.', en: 'The requested board is unavailable.' }
        : err?.status === 404 ? { ro: 'Planșa cerută nu mai există.', en: 'The requested board no longer exists.' }
        : String(err?.message || 'Unavailable'));
    }
  }, []);

  const refreshAll = useCallback(async (preferredBoardId?: string, returning: CardReturn = null) => {
    setLoading(true);
    setLoadErr(null);
    try {
      const listRes = await listWorkshopBoards();
      const summaries = listRes.boards || [];
      setBoards(summaries);
      if (listRes.style_presets?.length) setPresets(listRes.style_presets);
      for (const id of Object.keys(pendingIds.current || {})) {
        if (!summaries.some((item) => item.id === id)) forgetPending(id);
      }
      if (returning === 'invalid') {
        setBoard(null);
        setLoadErr({ ro: 'Legătura către card este invalidă.', en: 'The Workshop card link is invalid.' });
        return;
      }
      const pendingBoardId = Object.keys(pendingIds.current || {}).reverse()
        .find((id) => summaries.some((item) => item.id === id));
      const targetId = preferredBoardId || returning?.boardId || (summaries.some((item) => item.id === activeBoardId.current)
        ? activeBoardId.current : pendingBoardId || summaries[0]?.id);
      if (targetId) {
        await loadBoardById(targetId, returning || undefined);
      } else {
        setBoard(null);
      }
    } catch (err: any) {
      setLoadErr(String(err?.message || 'unavailable'));
    } finally {
      setLoading(false);
    }
  }, [loadBoardById]);

  useEffect(() => {
    refreshAll(namedOnPage(BOARD) ?? undefined, initialCardReturn);
  }, [refreshAll, initialCardReturn]);

  // Opened from the search while this page shows a board: the words typed here have no other copy.
  const edited = board?.cards.find((c) => c.id === editingCardId)?.versions;
  const unsaved = !!edited && editDraft !== edited[edited.length - 1]?.content
    || !!sourceFile || [newBoardTitle, newBoardGoal, newCardTitle, newCardContent, ctxRef, instruction].some((words) => words.trim());
  useNamedOnPage(BOARD, (id) => {
    if (id === activeBoardId.current && board) return;
    if (!unsaved && !busyRef.current) { void refreshAll(id); return; }
    dropNamedOnPage(BOARD);
    setCardReturnNotice({
      ro: 'Cealaltă planșă nu a fost deschisă, fiindcă aici ai text nesalvat. Salvează-l sau șterge-l, apoi deschide planșa din nou.',
      en: 'The other board was not opened, because you have unsaved text here. Save or clear it, then open the board again.',
    });
  });

  useEffect(() => {
    if (!focusCardId || !board) return;
    const node = Array.from(document.querySelectorAll<HTMLElement>('[data-page="workshop"] [data-card-id]'))
      .find((item) => item.dataset.cardId === focusCardId);
    const title = node?.querySelector<HTMLButtonElement>('.n-ws-card__titlebtn');
    title?.focus();
    node?.scrollIntoView?.({ block: 'center' });
    setFocusCardId(null);
  }, [board, focusCardId]);

  useEffect(() => {
    const timer = window.setInterval(async () => {
      const id = activeBoardId.current;
      if (!id || busyRef.current || editingCardId || creatingCard || creatingBoard) return;
      const seq = requestId.current;
      try {
        const res = await getWorkshopBoard(id);
        if (activeBoardId.current === id && requestId.current === seq && !busyRef.current && !editingCardId) setBoard(res.board);
      } catch { /* Explicit actions surface errors. */ }
    }, 15000);
    return () => window.clearInterval(timer);
  }, [editingCardId, creatingCard, creatingBoard]);

  const sortedCards = useMemo(() => {
    const list = board?.cards || [];
    return [...list].sort((a, b) => Number(b.pinned) - Number(a.pinned));
  }, [board?.cards]);

  const selectedCard = useMemo(
    () => sortedCards.find((c) => c.id === selectedCardId) || null,
    [sortedCards, selectedCardId],
  );
  const activeNodeAnchor = selectedCard?.kind === 'diagram' && selectedNodeAnchor?.cardId === selectedCard.id
    && parseFlowchart(selectedCard.versions[selectedCard.versions.length - 1]?.content || '')
      .nodes.some((node) => node.id === selectedNodeAnchor.nodeId)
    ? selectedNodeAnchor.nodeId : '';
  const selectedData = useMemo(() => selectedCard?.kind === 'data'
    ? parseDataset(selectedCard.versions[selectedCard.versions.length - 1]?.content || '') : null, [selectedCard]);
  const selectedLineCount = selectedCard?.versions[selectedCard.versions.length - 1]?.content.split(/\r?\n/).length || 0;

  const kindLabel = (kind: CardKind): string => {
    switch (kind) {
      case 'diagram': return s.kindDiagram;
      case 'data': return s.kindData;
      case 'markdown': return s.kindMarkdown;
      case 'code': return s.kindCode;
      case 'checklist': return s.kindChecklist;
      default: return s.kindNote;
    }
  };

  const handleStyleChange = async (presetId: StylePresetId) => {
    if (!board) return;
    await runOnBoard(board.id, () => updateWorkshopBoard(board.id, {
      style_preset: presetId, expected_board_updated_at: board.updated_at,
    }));
  };

  const handleCreateBoard = async () => {
    if (!newBoardTitle.trim()) return;
    if (busyRef.current) return;
    busyRef.current = true; setBusy(true); setActionErr(null);
    try {
      const res = await createWorkshopBoard({ title: newBoardTitle.trim(), goal: newBoardGoal.trim() });
      setNewBoardTitle(''); setNewBoardGoal(''); setCreatingBoard(false);
      await refreshAll(res.board.id);
    } catch (err: any) { setActionErr(workshopError(err)); }
    finally { busyRef.current = false; setBusy(false); }
  };

  const handleDeleteBoard = async () => {
    if (!board || busyRef.current || activeBoardId.current !== board.id || !window.confirm(isRo
      ? `Ștergi planșa „${board.title}”, toate fișele și versiunile ei și copia Office locală?`
      : `Delete “${board.title}”, all its cards and versions, and its local Office copy?`)) return;
    const id = board.id;
    busyRef.current = true; setBusy(true); setActionErr(null);
    try {
      await deleteWorkshopBoard(id);
      forgetPending(id);
      void removeBoardOfficeFile(id).catch(() => setActionErr(isRo ? 'Fișierul Office local nu a putut fi șters.' : 'The local Office copy could not be removed.'));
      if (activeBoardId.current === id) { activeBoardId.current = null; await refreshAll(); }
    } catch (err: any) { if (activeBoardId.current === id) setActionErr(workshopError(err)); }
    finally { busyRef.current = false; setBusy(false); }
  };

  const handleAttachContext = async () => {
    if (!board || !ctxRef.trim() || ctxKind === 'file') return;
    const nextRefs = [
      ...(board.context_refs || []),
      { kind: ctxKind, ref: ctxRef.trim(), label: ctxRef.trim() },
    ];
    const id = board.id;
    if (await runOnBoard(id, () => updateWorkshopBoard(id, {
      context_refs: nextRefs, expected_board_updated_at: board.updated_at,
    })) && activeBoardId.current === id) {
      setCtxRef(''); setAddingContext(false);
    }
  };

  const handleAttachFile = async (file: File, replaceId?: string) => {
    if (!board) return;
    const id = board.id;
    try {
      if (!/\.(txt|csv|md)$/i.test(file.name)) throw new Error('Choose a .txt, .csv, or .md file.');
      if (file.size > 32000) throw new Error('Choose a text file under 32 KB.');
      const content = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer());
      if (content.includes('\0')) throw new Error('Choose a UTF-8 text file.');
      const refs = board.context_refs || [];
      if (content.length > 8000 || refs.reduce((n, ref) => n + (replaceId && ref.source_id === replaceId ? 0 : ref.excerpt?.length || 0), 0) + content.length > 24000)
        throw new Error('Source limit: 8,000 characters per file and 24,000 per board.');
      const entry = { kind: 'file' as const, ref: file.name, label: file.name, excerpt: content };
      const next = replaceId ? refs.map(ref => ref.source_id === replaceId ? { ...entry, source_id: replaceId } : ref) : [...refs, entry];
      if (await runOnBoard(id, () => updateWorkshopBoard(id, { context_refs: next, expected_board_updated_at: board.updated_at })) && activeBoardId.current === id) { setSourceFile(null); setAddingContext(false); }
    } catch (err: any) { setActionErr(workshopError(err)); }
  };

  const attachGalaxySource = async (entry: WorkshopContextRef) => {
    if (!board) return false;
    return runOnBoard(board.id, async () => {
      const result = await updateWorkshopBoard(board.id, {
        context_refs: [...board.context_refs, entry], expected_board_updated_at: board.updated_at,
      });
      if (activeBoardId.current !== board.id) return;
      setBoard(result.board);
      const refs = result.board.context_refs;
      const added = refs[refs.length - 1];
      if (added?.source_id && added.sha256 && added.excerpt) {
        setSourceRange({ source_id: added.source_id, sha256: added.sha256,
          start_line: 1, end_line: sourceLines(added.excerpt).length });
      }
    });
  };

  const refreshGalaxySource = async (request: GalaxyRefreshRequest): Promise<boolean> => {
    const current = boardRef.current;
    if (!current || activeBoardId.current !== request.boardId || current.id !== request.boardId
      || current.updated_at !== request.expectedBoardUpdatedAt) return false;
    const source = current.context_refs.find(ref => ref.source_id === request.sourceId);
    if (!source || source.kind !== 'vault' || source.galaxy_id !== request.galaxyId
      || source.ref !== request.refPath || source.sha256 !== request.sourceSha256
      || source.excerpt !== request.previousExcerpt) return false;
    const nextRefs = current.context_refs.map(ref => ref.source_id === request.sourceId
      ? {...ref, excerpt: request.newExcerpt} : ref);
    const saved = await runOnBoard(request.boardId, () => updateWorkshopBoard(request.boardId, {
      context_refs: nextRefs, expected_board_updated_at: request.expectedBoardUpdatedAt,
    }));
    if (saved && activeBoardId.current === request.boardId) setSourceRange(undefined);
    return saved;
  };

  const handleRemoveContext = async (idx: number) => {
    if (!board) return;
    const nextRefs = (board.context_refs || []).filter((_, i) => i !== idx);
    await runOnBoard(board.id, () => updateWorkshopBoard(board.id, {
      context_refs: nextRefs, expected_board_updated_at: board.updated_at,
    }));
  };

  const saveMeeting = async (title: string, content: string, expectedUpdatedAt: number) => {
    if (!board || boardRef.current?.updated_at !== expectedUpdatedAt) return false;
    const id = board.id;
    let created = '';
    const saved = await runOnBoard(id, async () => {
      const result = await createWorkshopCard(id, {
        title, content, kind: 'markdown', expected_board_updated_at: expectedUpdatedAt,
      });
      created = result.card.id;
    });
    if (saved && activeBoardId.current === id) {
      setSelectedCardId(created);
      setFocusCardId(created);
    }
    return saved;
  };

  const handleCreateCard = async () => {
    if (!board || !newCardTitle.trim()) return;
    const id = board.id;
    if (await runOnBoard(id, () => createWorkshopCard(id, {
      title: newCardTitle.trim(),
      kind: newCardKind,
      content: newCardContent,
      link_from_card_id: selectedCardId,
    })) && activeBoardId.current === id) { setNewCardTitle(''); setNewCardContent(''); setCreatingCard(false); }
  };

  const origin = pendingImport?.source;
  const originCard = origin && board?.id === origin.boardId ? board.cards.find(item => item.id === origin.cardId) : undefined;
  const canLinkReply = !!originCard && originCard.versions[originCard.versions.length - 1]?.version === origin?.version;
  const invalidImport = !!pendingImport && (!pendingImport.title.trim() || Array.from(pendingImport.title).length > 140 ||
    !pendingImport.content.trim() || Array.from(pendingImport.content).length > 64000);

  const handleImport = async () => {
    if (!board || !pendingImport || invalidImport || readWorkshopImport()?.id !== pendingImport.id) return;
    const id = board.id;
    const item = pendingImport;
    const kind: CardKind = item.kind === 'data' ? 'data' : item.kind === 'code' ? 'code'
      : item.kind === 'note' ? 'note' : 'markdown';
    let created: string | undefined;
    if (await runOnBoard(id, async () => {
      const result = await createWorkshopCard(id, { title: item.title.trim(), kind, content: item.content,
        ...(origin && canLinkReply && linkReply ? { link_from_card_id: origin.cardId, link_label: `Chat · v${origin.version}`, expected_board_updated_at: board.updated_at } : {}),
      });
      created = result.card.id;
    })) {
      clearWorkshopImport(item.id); setPendingImport(null);
      if (created && activeBoardId.current === id) { setSelectedCardId(created); setFocusCardId(created); }
    }
  };

  const handlePatchCard = async (card: WorkshopCard, patch: Parameters<typeof updateWorkshopCard>[2]) => {
    if (!board) return false;
    const id = board.id;
    return runOnBoard(id, () => updateWorkshopCard(id, card.id, {
      ...patch, expected_version: card.versions[card.versions.length - 1]?.version,
    }));
  };

  const handleDeleteCard = async (cardId: string) => {
    if (!board || busyRef.current || !window.confirm(isRo
      ? 'Ștergi această fișă și toate versiunile sale?'
      : 'Delete this card and all its versions?')) return;
    const id = board.id;
    if (await runOnBoard(id, () => deleteWorkshopCard(id, cardId)) && activeBoardId.current === id) {
      if (selectedCardId === cardId) setSelectedCardId(null);
      if (reviewCardId === cardId) setReviewCardId(null);
      if (pendingIds.current?.[id]?.cardId === cardId) forgetPending(id);
      if (pendingProposal?.cardId === cardId) setPendingProposal(null);
    }
  };

  const handleLinkFromSelected = async (toCardId: string) => {
    if (!board || !selectedCardId || selectedCardId === toCardId) return;
    const exists = (board.links || []).some(
      (l) => l.from_card_id === selectedCardId && l.to_card_id === toCardId,
    );
    if (exists) return;
    const nextLinks = [
      ...(board.links || []),
      { id: `lnk-${Date.now()}`, from_card_id: selectedCardId, to_card_id: toCardId, label: 'feeds' },
    ];
    await runOnBoard(board.id, () => updateWorkshopBoard(board.id, {
      links: nextLinks, expected_board_updated_at: board.updated_at,
    }));
  };

  const handleRefine = async (overrideInstruction?: string, targetCard?: WorkshopCard, priorVersions?: number[]) => {
    if (!board || pendingProposal || busyRef.current) return;
    const promptText = (overrideInstruction ?? instruction).trim();
    if (!promptText) return;
    const card = targetCard ?? (overrideInstruction ? null : selectedCard);
    if (!overrideInstruction && card?.kind === 'diagram' && selectionMode === 'diagram_node' && !activeNodeAnchor) return;
    setRefining(true);
    const id = board.id;
    let created: string | null = null;
    let preview: WorkshopProposal | null = null;
    const ok = await runOnBoard(id, async () => {
      if (card) {
        const selection: WorkshopSelection | undefined = overrideInstruction || selectionMode === 'whole' ? undefined
          : selectionMode === 'lines' ? { kind: 'lines', start_line: selectionStart, end_line: selectionEnd }
          : selectionMode === 'data_row' && card.kind === 'data' ? { kind: 'data_row', index: selectionRow }
          : selectionMode === 'diagram_node' && card.kind === 'diagram' && activeNodeAnchor
            ? { kind: 'diagram_node', node_id: activeNodeAnchor } : undefined;
        const res = await proposeWorkshopCard(id, card.id, { instruction: promptText, selection,
          ...(priorVersions?.length && { prior_versions: priorVersions }), ...(sourceRange && { source_range: sourceRange }) });
        preview = res.proposal;
        return;
      }
      const res = await refineWorkshopBoard(id, {
        instruction: promptText,
        card_id: null,
        ...(sourceRange && { source_range: sourceRange }),
        target_kind: targetKind === 'interactive' ? 'code' : targetKind,
        ...(targetKind === 'interactive' && { interactive: true }),
        link_from_card_id: null,
        resolve_comments: false,
      });
      if (!res?.card || !res?.board) throw new Error('No new version was returned.');
      created = res.card.id;
    });
    if (ok && created && activeBoardId.current === id) setCreatedCardId(created);
    if (ok && preview && card && activeBoardId.current === id) {
      rememberPending(id, { cardId: card.id, proposalId: preview.id });
      setPendingProposal({ boardId: id, cardId: card.id, value: preview });
      setAcceptedHunkIds(preview.hunks.map((h) => h.id));
      setReviewCardId(card.id);
      setRecoveryNotice(null);
    }
    if (ok && !overrideInstruction && activeBoardId.current === id) setInstruction('');
    setRefining(false);
  };

  useEffect(() => {
    if (createdCardId) Array.from(document.querySelectorAll<HTMLElement>('[data-card-id]'))
      .find(node => node.dataset.cardId === createdCardId)?.scrollIntoView?.({ block: 'start' });
  }, [createdCardId]);

  const showProposal = () => document.querySelector('.n-ws-proposal')?.scrollIntoView?.({ block: 'start' });
  useEffect(() => {
    if (pendingProposal) showProposal();
  }, [pendingProposal]);

  const errorRef = useRef<HTMLParagraphElement>(null);
  useEffect(() => { if (actionErr) errorRef.current?.focus(); }, [actionErr]);

  const handleApplyProposal = async (card: WorkshopCard) => {
    const pending = pendingProposal;
    if (!board || !pending || pending.boardId !== board.id || pending.cardId !== card.id || !acceptedHunkIds.length) return;
    let appliedVersion: number | null = null;
    let invalid = false;
    const ok = await runOnBoard(board.id, async () => {
      try {
        const result = await applyWorkshopProposal(board.id, card.id, {
          proposal_id: pending.value.id, accepted_hunk_ids: acceptedHunkIds,
        });
        appliedVersion = result.card.versions[result.card.versions.length - 1]?.version ?? null;
      } catch (err: any) {
        invalid = err?.status === 404 || err?.status === 409;
        throw err;
      }
    });
    if (invalid) {
      forgetPending(pending.boardId);
      if (activeBoardId.current === pending.boardId) {
        setActionErr(null);
        setPendingProposal(null);
        setAcceptedHunkIds([]);
        setRecoveryNotice('expired');
      }
    }
    if (ok) forgetPending(pending.boardId);
    if (ok && activeBoardId.current === pending.boardId) {
      setPendingProposal(null);
      setRecoveryNotice(null);
      if (appliedVersion !== null) setLastAccepted({ boardId: pending.boardId, cardId: card.id,
        baseVersion: pending.value.base_version, appliedVersion });
    }
  };

  const handleCopyMarkdown = async () => {
    if (!board?.markdown_export) return;
    try {
      await navigator.clipboard.writeText(board.markdown_export);
      setCopiedToast(true);
      setTimeout(() => setCopiedToast(false), 2000);
    } catch (err: any) {
      setActionErr(workshopError(err));
    }
  };

  return (
    <div className="n-ws" data-page="workshop">
      {board && boards.length > 0 && (
        <a
          className="n-ws__skip"
          href="#n-ws-board-select"
          onClick={(event) => {
            event.preventDefault();
            boardSelectRef.current?.focus();
          }}
        >
          {s.skipToBoardSelect}
        </a>
      )}
      <div className="n-ws-tools">
        <details><summary>{isRo ? 'Găsește lucrări' : 'Find saved work'}</summary>
          <WorkshopSearch lang={lang} onOpenBoard={(id) => void loadBoardById(id)} /></details>
        {board && <details><summary>{isRo ? 'Fișiere Office' : 'Office files'}</summary>
          <OfficeFileEditor key={board.id} boardId={board.id} lang={lang} /></details>}
        {board && <details><summary>{isRo ? 'Sarcini pe planșă' : 'Board tasks'}</summary>
          <WorkshopBoardTasks {...chatReturn} key={board.id} boardId={board.id} cards={board.cards} lang={lang}
            onApplied={() => void loadBoardById(board.id)} /></details>}
        <details><summary>{s.deepResearchSummary}</summary>
          <WorkshopDeepResearch board={board} lang={lang}
            onImported={(id) => void loadBoardById(id)} /></details>
        <details><summary>{isRo ? 'Importă sau exportă o planșă' : 'Import or export a board'}</summary>
          <WorkshopHandoff boardId={board?.id} lang={lang} onImported={(id) => void refreshAll(id)} /></details>
      </div>

      {(loading || (!board && boards.length > 0 && !loadErr)) && <p className="n-pgnote">{s.loading}</p>}
      {loadErr && <p role="alert" className="n-pgnote n-pgnote--alert">{fmt(s.errorLoad, { reason: typeof loadErr === 'string' ? loadErr : loadErr[isRo ? 'ro' : 'en'] })}</p>}
      {loadErr && !board && boards.length > 0 && <select className="n-field n-ws-select" aria-label={s.boardLabel}
        value="" onChange={event => void loadBoardById(event.target.value)}>
        <option value="" disabled>{isRo ? 'Alege o planșă' : 'Choose a board'}</option>
        {boards.map(item => <option key={item.id} value={item.id}>{item.title}</option>)}
      </select>}
       {cardReturnNotice && <p role="alert" className="n-pgnote n-pgnote--alert">{cardReturnNotice[isRo ? 'ro' : 'en']}</p>}
      {actionErr && <p ref={errorRef} tabIndex={-1} role="alert" className="n-pgnote n-pgnote--alert">{actionErr}</p>}
      {recoveryNotice && <p role={recoveryNotice === 'expired' ? 'alert' : 'status'} className="n-pgnote">
        {recoveryNotice === 'recovered' ? s.recoveredProposal : s.expiredProposal}
      </p>}
      {!loading && !board && boards.length === 0 && !loadErr && <p className="n-pgnote">{isRo ? 'Nu există încă planșe. Creează prima planșă.' : 'No boards yet. Create your first board.'}</p>}

      {((!board && boards.length === 0 && !loadErr) || creatingBoard) && !loading && (
        <div className="n-ws__composer">
          <div className="n-ws__composerrow">
            <input autoFocus={creatingBoard} className="n-field n-ws__composerinput" aria-label={s.newBoardPlaceholder}
              placeholder={s.newBoardPlaceholder} value={newBoardTitle} onChange={(e) => setNewBoardTitle(e.target.value)} />
            <input className="n-field n-ws__composerinput" aria-label={s.goalPlaceholder}
              placeholder={s.goalPlaceholder} value={newBoardGoal} onChange={(e) => setNewBoardGoal(e.target.value)} />
            <button type="button" className="n-btn n-btn--primary" disabled={busy || !newBoardTitle.trim()} onClick={handleCreateBoard}>{s.createBoardBtn}</button>
            {board && <button type="button" className="n-btn" onClick={() => { setCreatingBoard(false); newBoardButton.current?.focus(); }}>{s.cancelBtn}</button>}
          </div>
        </div>
      )}

      <GalaxySource board={board} busy={busy} ro={isRo} attach={attachGalaxySource} />
      {board && <MeetingReview key={board.id} board={board} busy={busy} ro={isRo} save={saveMeeting} />}

      {pendingImport && <div className="n-ws__composer" role="group" aria-label={s.pendingImportLabel}>
        <strong>{isRo ? 'De adăugat pe planșă' : 'Ready to add to board'}: {pendingImport.title}</strong>
        {pendingImport.fromChat ? <>
          <label>{isRo ? 'Titlul cardului nou' : 'New card title'}
            <input className="n-field" disabled={busy} value={pendingImport.title}
              onChange={e => setPendingImport(editWorkshopImport(pendingImport.id, { title: e.target.value }))}/>
          </label>
          <label>{isRo ? 'Răspuns de adăugat' : 'Reply to add'}
            <textarea className="n-ws-textarea" disabled={busy} value={pendingImport.content}
              onChange={e => setPendingImport(editWorkshopImport(pendingImport.id, { content: e.target.value }))}/>
          </label>
          {origin && originCard && canLinkReply && <label>
            <input type="checkbox" checked={linkReply} disabled={busy} onChange={e => setLinkReply(e.target.checked)}/>
            {isRo ? 'Leagă de ' : 'Link to '}{originCard.title} · v{origin.version}
          </label>}
        </> : <>
          <small>{s.importPreview}</small>
          <pre className="n-ws-pre">{pendingImport.content.slice(0, 1000)}</pre>
        </>}
        {invalidImport && <p role="alert">{isRo ? 'Completează titlul (maximum 140 de caractere) și conținutul (maximum 64.000).' :
          'Provide a title (up to 140 characters) and content (up to 64,000).'}</p>}
        <div className="n-ws__composerrow">
          <button type="button" className="n-btn n-btn--primary" disabled={!board || busy || invalidImport} onClick={handleImport}>
            {board ? fmt(s.importAddBtn, { title: board.title }) : s.importNeedBoard}
          </button>
          <button type="button" className="n-btn" disabled={busy} onClick={() => { clearWorkshopImport(pendingImport.id); setPendingImport(null); }}>{s.cancelBtn}</button>
        </div>
      </div>}

      {board && (
        <>
          <div className="n-ws__toolbar">
            <div className="n-ws__group">
              <span>{s.boardLabel}</span>
              {boards.length > 0 ? (
                <select
                  ref={boardSelectRef}
                  id="n-ws-board-select"
                  className="n-field n-ws-select"
                  aria-label={s.boardLabel}
                  value={board.id}
                  disabled={busy}
                  onChange={(e) => {
                    loadBoardById(e.target.value);
                  }}
                >
                  {boards.map((b) => (
                    <option key={b.id} value={b.id}>{b.title}</option>
                  ))}
                </select>
              ) : (
                <strong>{board.title}</strong>
              )}
              <button type="button" ref={newBoardButton} className="n-btn" aria-expanded={creatingBoard} disabled={busy} onClick={() => setCreatingBoard(!creatingBoard)}>
                {s.newBoard}
              </button>
              <button type="button" className="n-btn" disabled={busy} onClick={handleDeleteBoard}>
                {s.deleteBoard}
              </button>
            </div>

            <div className="n-ws__group">
              <span>{s.styleLabel}</span>
              <select
                className="n-field n-ws-select"
                aria-label={s.styleLabel}
                value={board.style_preset}
                onChange={(e) => handleStyleChange(e.target.value as StylePresetId)}
              >
                {presets.map((p) => (
                  <option key={p.id} value={p.id}>{isRo ? p.label_ro : p.label_en}</option>
                ))}
              </select>
            </div>

            <div className="n-ws__spacer" />

            <button type="button" ref={addCardButton} className="n-btn" aria-expanded={creatingCard} disabled={busy} onClick={() => setCreatingCard(!creatingCard)}>
              + {s.newCard}
            </button>
            <button type="button" className="n-btn" disabled={!board.markdown_export} onClick={handleCopyMarkdown}>
              {copiedToast ? s.exportedToast : s.exportMarkdown}
            </button>
          </div>

          <div className="n-ws__goalbar">
            <p className="n-ws__goaltext">{board.goal || board.title}</p>
            <div className="n-ws__lens">
              <span className="n-ws__lenslabel">{s.contextLens}:</span>
              {(board.context_refs || []).map((ref, idx) => (
                <span key={`${ref.kind}-${ref.ref}-${idx}`} className="n-ws__chip">
                  <b>{ref.kind}</b> {ref.label}{ref.excerpt != null && <span>· {s.sourceAttached}</span>}
                  <button
                    type="button"
                    className="n-ws__chipdel"
                    title={s.removeContextTitle}
                    onClick={() => handleRemoveContext(idx)}
                  >
                    ×
                  </button>
                </span>
              ))}
              {addingContext ? (
                <>
                  <select
                    className="n-field n-ws-select"
                    aria-label={s.contextLens}
                    value={ctxKind}
                    onChange={(e) => setCtxKind(e.target.value as ContextRefKind)}
                  >
                    <option value="vault">vault</option>
                    <option value="file">file</option>
                    <option value="skill">skill</option>
                    <option value="session">session</option>
                  </select>
                  {ctxKind === 'file' ? <>
                    <input type="file" className="n-field" aria-label={isRo ? 'Fișier sursă UTF-8' : 'UTF-8 source file'}
                      accept=".txt,.csv,.md,text/plain,text/csv,text/markdown" onChange={(e) => setSourceFile(e.target.files?.[0] || null)} />
                    <button type="button" className="n-btn" disabled={!sourceFile || busy} onClick={() => sourceFile && void handleAttachFile(sourceFile)}>+</button>
                  </> : <><input
                    className="n-field"
                    aria-label={s.contextRefPlaceholder}
                    placeholder={s.contextRefPlaceholder}
                    value={ctxRef}
                    onChange={(e) => setCtxRef(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter') handleAttachContext(); }}
                  />
                  <button type="button" className="n-btn" disabled={busy || !ctxRef.trim()} onClick={handleAttachContext}>+</button></>}
                </>
              ) : (
                <button type="button" className="n-btn" onClick={() => setAddingContext(true)}>
                  + {s.addContextBtn}
                </button>
              )}
            </div>
            <small className="n-ws__lenslabel">{s.contextNote}</small>
          </div>

          <WorkshopSources refs={board.context_refs} range={sourceRange} onChange={setSourceRange}
            onReplace={handleAttachFile} onRefresh={refreshGalaxySource} boardId={board.id}
            boardUpdatedAt={board.updated_at} busy={busy} ro={isRo} />


          {/* Visual AI Co-Creator Bar */}
          <div className="n-ws__composer" data-workshop-composer="">
            <div className="n-ws__composerhead">
              <strong>{s.composerTitle}</strong>
              <span>
                {selectedCard
                  ? fmt(s.composerTargetCard, { title: selectedCard.title })
                  : s.composerTargetBoard}
              </span>
              {selectedCard && (
                <button type="button" className="n-btn" onClick={() => setSelectedCardId(null)}>
                  {s.clearSelection}
                </button>
              )}
            </div>
            {selectedCard && (
              <div className="n-ws-proposal-scope">
                <label>{s.selectionScope}{' '}
                  <select className="n-field n-ws-select" aria-label={s.selectionScope}
                    value={selectionMode} onChange={(e) => setSelectionMode(e.target.value as typeof selectionMode)}>
                    <option value="whole">{s.wholeCard}</option>
                    <option value="lines">{s.selectedLines}</option>
                    {selectedCard.kind === 'data' && <option value="data_row">{s.selectedDataRow}</option>}
                    {selectedCard.kind === 'diagram' && <option value="diagram_node">{s.selectedDiagramNode}</option>}
                  </select>
                </label>
                {selectionMode === 'lines' && <>
                  <label>{s.fromLine}{' '}<input className="n-field n-ws-proposal-scope__number" type="number" min="1"
                    max={selectedLineCount} value={selectionStart}
                    onChange={(e) => setSelectionStart(Number(e.target.value))} /></label>
                  <label>{s.toLine}{' '}<input className="n-field n-ws-proposal-scope__number" type="number" min={selectionStart} max={selectedLineCount}
                    value={selectionEnd} onChange={(e) => setSelectionEnd(Number(e.target.value))} /></label>
                </>}
                {selectionMode === 'data_row' && <label>{s.selectedDataRow}{' '}
                  <select className="n-field n-ws-select" aria-label={s.selectedDataRow} value={selectionRow}
                    onChange={(e) => setSelectionRow(Number(e.target.value))}>
                    {(selectedData?.rows || []).map((row, index) => <option key={index} value={index}>
                      {index + 1}: {String(row[selectedData?.labelColumn || ''] ?? '')}
                    </option>)}
                  </select>
                </label>}
                {selectionMode === 'diagram_node' && <span>{activeNodeAnchor || s.chooseDiagramNode}</span>}
              </div>
            )}
            {!selectedCard && targetKind === 'interactive' && <p>{isRo
              ? 'Descrie câmpurile, ce vrei să calculezi și ce să arate graficul. Poți cere și contoare sau butoane care afișează detalii.'
              : 'Describe the inputs, what to calculate and what to chart. You can also request counters or buttons that show details.'}</p>}
            <div className="n-ws__composerrow">
              {!selectedCard && (
                <select
                  className="n-field n-ws-select"
                  aria-label={s.targetCardKindLabel}
                  value={targetKind}
                  onChange={(e) => setTargetKind(e.target.value as CardKind | 'interactive')}
                >
                  <option value="interactive">{isRo ? 'Previzualizare interactivă' : 'Interactive preview'}</option>
                  <option value="diagram">{s.kindDiagram}</option>
                  <option value="data">{s.kindData}</option>
                  <option value="markdown">{s.kindMarkdown}</option>
                  <option value="checklist">{s.kindChecklist}</option>
                  <option value="code">{s.kindCode}</option>
                </select>
              )}
              <textarea rows={3} maxLength={2000} disabled={refining}
                className="n-field n-ws__composerinput"
                aria-describedby="workshop-send-help"
                placeholder={!selectedCard && targetKind === 'interactive'
                  ? (isRo ? 'Construiește un calculator de buget cu venit, cheltuieli, sold și grafic.' : 'Build a budget calculator with income, expenses, balance and a chart.')
                  : s.composerPlaceholder}
                aria-label={s.composerTitle}
                value={instruction}
                onChange={(e) => setInstruction(e.target.value)}
                onKeyDown={e => {
                  if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                    e.preventDefault();
                    if (!busy && !refining) void handleRefine();
                  }
                }}
              />
              <button
                type="button"
                className="n-btn n-btn--primary"
                disabled={busy || refining || !!pendingProposal || !instruction.trim() || Boolean(selectedCard && (
                  selectionMode === 'diagram_node' && !activeNodeAnchor
                  || selectionMode === 'data_row' && !selectedData?.rows.length
                  || selectionMode === 'lines' && (selectionStart < 1 || selectionEnd < selectionStart || selectionEnd > selectedLineCount)
                ))}
                onClick={() => handleRefine()}
              >
                {refining ? s.runningRefine : s.runRefine}
              </button>
            </div>
            <small id="workshop-send-help">{isRo ? 'Enter trimite. Shift + Enter adaugă un rând.' : 'Enter sends. Shift + Enter adds a line.'}</small>
            {pendingProposal && <button type="button" className="n-btn" onClick={() => {
              setReviewCardId(pendingProposal.cardId);
              requestAnimationFrame(showProposal);
            }}>{isRo ? 'Vezi propunerea în așteptare' : 'Review pending proposal'}</button>}
          </div>

          {creatingCard && (
            <div className="n-ws__composer">
              <div className="n-ws__composerrow">
                <input
                  className="n-field n-ws__composerinput"
                  autoFocus
                  aria-label={s.cardTitlePlaceholder}
                  placeholder={s.cardTitlePlaceholder}
                  value={newCardTitle}
                  onChange={(e) => setNewCardTitle(e.target.value)}
                />
                <select
                  className="n-field n-ws-select"
                  aria-label={s.cardKindLabel}
                  value={newCardKind}
                  onChange={(e) => setNewCardKind(e.target.value as CardKind)}
                >
                  <option value="diagram">{s.kindDiagram}</option>
                  <option value="data">{s.kindData}</option>
                  <option value="markdown">{s.kindMarkdown}</option>
                  <option value="checklist">{s.kindChecklist}</option>
                  <option value="code">{s.kindCode}</option>
                  <option value="note">{s.kindNote}</option>
                </select>
              </div>
              <textarea
                className="n-ws-textarea"
                aria-label={s.editSource}
                value={newCardContent}
                onChange={(e) => setNewCardContent(e.target.value)}
              />
              <div className="n-ws__composerrow">
                <button type="button" className="n-btn n-btn--primary" disabled={busy || !newCardTitle.trim()} onClick={handleCreateCard}>
                  {s.createCardBtn}
                </button>
                <button type="button" className="n-btn" onClick={() => { setCreatingCard(false); addCardButton.current?.focus(); }}>
                  {s.cancelBtn}
                </button>
              </div>
            </div>
          )}

          {/* Spatial Dependency Ribbon (Pure SVG) */}
          {(board.links || []).length > 0 && (
            <div className="n-ws__linksribbon" role="region" aria-label={s.spatialCardTopologyLabel}>
              <ul data-visually-hidden="">{board.links.map(link => <li key={link.id}>
                {sortedCards.find(card => card.id === link.from_card_id)?.title} → {sortedCards.find(card => card.id === link.to_card_id)?.title} {link.label}
              </li>)}</ul>
              <svg aria-hidden="true" className="n-ws__linkssvg" viewBox={`0 0 ${Math.max(480, sortedCards.length * 180)} 64`}>
                {sortedCards.map((c, idx) => {
                  const x = 24 + idx * 170;
                  const active = c.id === selectedCardId;
                  return (
                    <g key={c.id}>
                      <rect
                        x={x}
                        y="18"
                        width="136"
                        height="28"
                        rx="14"
                        fill={active ? 'var(--n-emph-wash)' : 'var(--n-sheet)'}
                        stroke={active ? 'var(--n-accent)' : 'var(--n-rule-field)'}
                      />
                      <text x={x + 68} y="36" textAnchor="middle" fill="var(--n-text)" fontSize="12" fontFamily="var(--n-font-ui)">
                        {c.title.slice(0, 16)}
                      </text>
                    </g>
                  );
                })}
                {(board.links || []).map((lnk) => {
                  const iFrom = sortedCards.findIndex((c) => c.id === lnk.from_card_id);
                  const iTo = sortedCards.findIndex((c) => c.id === lnk.to_card_id);
                  if (iFrom < 0 || iTo < 0) return null;
                  const x1 = 24 + iFrom * 170 + 68;
                  const x2 = 24 + iTo * 170 + 68;
                  const mx = (x1 + x2) / 2;
                  return (
                    <path
                      key={lnk.id}
                      d={`M ${x1} 18 Q ${mx} 2 ${x2} 18`}
                      fill="none"
                      stroke="var(--n-accent)"
                      strokeWidth="1.5"
                    />
                  );
                })}
              </svg>
            </div>
          )}

          {/* Multi-Card Spatial Pinboard */}
          {sortedCards.length === 0 && <p className="n-ws-empty">{s.noCards}</p>}
          <div className="n-ws__grid">
            {sortedCards.map((card) => {
              const latest = card.versions[card.versions.length - 1] || { version: 1, content: '', author: 'owner' };
              const isSelected = selectedCardId === card.id;
              const isReviewOpen = reviewCardId === card.id;
              const isEditing = editingCardId === card.id;
              const interactive = card.kind === 'code' && latest.content.includes('"nerva_preview"');
              const parsed = interactive ? parseInteractivePreview(latest.content) : null;
              const runnable = parsed?.ok;
              const calculator = Boolean(parsed?.ok && parsed.spec.calculator);
              const openComments = (card.comments || []).filter((c) => !c.resolved);
              const commentedAnchors = new Set(openComments.map((c) => c.anchor));

              return (
                <article
                  key={card.id}
                  className={`n-ws-card${card.col_span === 2 ? ' n-ws-card--wide' : ''}${isSelected ? ' n-ws-card--selected' : ''}`}
                  data-card-id={card.id}
                  data-card-kind={card.kind}
                >
                  <header className="n-ws-card__head">
                    <div className="n-ws-card__titlewrap">
                      <span className="n-tag">{runnable ? (isRo ? 'Aplicație interactivă' : 'Interactive app') : kindLabel(card.kind)}</span>
                      <h3 className="n-ws-card__title"><button type="button" className="n-ws-card__titlebtn"
                        onClick={() => {
                          setSelectedCardId(isSelected ? null : card.id);
                          setSelectionMode(runnable ? 'whole' : card.kind === 'data' ? 'data_row' : card.kind === 'diagram' ? 'diagram_node' : 'lines');
                          setSelectionStart(1); setSelectionEnd(1); setSelectionRow(0); setSelectedNodeAnchor(null);
                        }}>{card.title}</button></h3>
                      <span className="n-ws-card__meta">v{latest.version} · {latest.author}</span>
                      {openComments.length > 0 && (
                        <span className="n-tag">💬 {openComments.length}</span>
                      )}
                    </div>

                    <div className="n-ws-card__actions">
                      <SaveCardToVault key={`${board.id}:${card.id}`} card={card} boardId={board.id} ro={isRo} disabled={busy} />
                      {onDiscussCard && latest.content.trim() && <button type="button" className="n-btn"
                        disabled={busy || demo || isEditing} onClick={() => {
                          if (!busy && !demo && !isEditing) onDiscussCard({ boardId: board.id, cardId: card.id, version: latest.version });
                        }}>{isRo ? 'Discută în chat' : 'Discuss in Chat'}</button>}
                      <button
                        type="button"
                        className="n-btn"
                        onClick={() => handlePatchCard(card, { pinned: !card.pinned })}
                      >
                        {card.pinned ? s.unpinCard : s.pinCard}
                      </button>
                      <button
                        type="button"
                        className="n-btn"
                        onClick={() => handlePatchCard(card, { col_span: card.col_span === 2 ? 1 : 2 })}
                      >
                        {card.col_span === 2 ? s.singleCard : s.wideCard}
                      </button>
                      {selectedCardId && selectedCardId !== card.id && (
                        <button
                          type="button"
                          className="n-btn"
                          onClick={() => handleLinkFromSelected(card.id)}
                        >
                          {s.linkFrom}
                        </button>
                      )}
                      <button
                        type="button"
                        className="n-btn"
                        onClick={() => {
                          if (isEditing) {
                            setEditingCardId(null);
                          } else {
                            setEditingCardId(card.id);
                            setEditDraft(latest.content);
                          }
                        }}
                      >
                        {s.editSource}
                      </button>
                      <button
                        type="button"
                        className="n-btn"
                        onClick={() => setReviewCardId(isReviewOpen ? null : card.id)}
                      >
                        {s.inspectDiff} ({card.versions.length})
                      </button>
                      <button
                        type="button"
                        className="n-btn"
                        onClick={() => handleDeleteCard(card.id)}
                      >
                        {s.deleteCard}
                      </button>
                    </div>
                  </header>

                  <div className="n-ws-card__body">
                    {isEditing ? (
                      <div className="n-ws-editor">
                        <textarea
                          className="n-ws-textarea"
                          aria-label={`${s.editSource}: ${card.title}`}
                          value={editDraft}
                          onChange={(e) => setEditDraft(e.target.value)}
                        />
                        <div>
                          <button
                            type="button"
                            className="n-btn n-btn--primary"
                            disabled={busy || editDraft === latest.content}
                            onClick={async () => {
                              if (await handlePatchCard(card, { content: editDraft, summary: 'Manual edit' })
                                && activeBoardId.current === board.id) setEditingCardId(null);
                            }}
                          >
                            {s.saveVersion}
                          </button>
                          <button type="button" className="n-btn" onClick={() => setEditingCardId(null)}>{s.cancelBtn}</button>
                        </div>
                      </div>
                    ) : card.kind === 'diagram' ? (
                      <>
                        <SvgDiagramRenderer
                          source={latest.content}
                          lang={lang}
                          selectedNodeId={isSelected ? activeNodeAnchor : undefined}
                          commentedAnchors={commentedAnchors}
                          onSelectNode={(nodeId, nodeLabel) => {
                            setSelectedNodeAnchor({ cardId: card.id, nodeId, label: nodeLabel });
                            setSelectedCardId(card.id);
                            setSelectionMode('diagram_node');
                            setReviewCardId(card.id);
                          }}
                        />
                        {isSelected && activeNodeAnchor && (() => {
                          const nodeLabel = selectedNodeAnchor?.cardId === card.id && selectedNodeAnchor.label
                            ? selectedNodeAnchor.label
                            : parseFlowchart(latest.content).nodes.find((n) => n.id === activeNodeAnchor)?.label || activeNodeAnchor;
                          const needles = [nodeLabel, activeNodeAnchor]
                            .map((x) => x.trim().toLowerCase())
                            .filter((x) => x.length >= 2);
                          const seenRanges = new Set<string>();
                          const matchedCitations: WorkshopNodeCitation[] = [];

                          const receiptSources = 'source_receipt' in latest ? latest.source_receipt?.sources : undefined;
                          for (const src of receiptSources || []) {
                            if (!src.source_id || !src.sha256) continue;
                            const hay = `${src.label || ''} ${src.quote || ''}`.toLowerCase();
                            if (needles.length === 0 || needles.some((needle) => hay.includes(needle))) {
                              const key = `${src.source_id}:${src.start_line}:${src.end_line}`;
                              if (!seenRanges.has(key)) {
                                seenRanges.add(key);
                                matchedCitations.push({
                                  source_id: src.source_id,
                                  sha256: src.sha256,
                                  label: src.label || src.ref || src.source_id,
                                  start_line: src.start_line,
                                  end_line: src.end_line,
                                  quote: src.quote,
                                });
                              }
                            }
                          }

                          for (const ref of board.context_refs || []) {
                            if (!ref.excerpt || !ref.source_id || !ref.sha256) continue;
                            const lines = sourceLines(ref.excerpt);
                            if (!lines.length) continue;
                            const hitIdx = lines.findIndex((line) =>
                              needles.some((needle) => line.toLowerCase().includes(needle)),
                            );
                            if (hitIdx >= 0) {
                              const start = Math.max(1, hitIdx);
                              const end = Math.min(lines.length, hitIdx + 2);
                              const key = `${ref.source_id}:${start}:${end}`;
                              if (!seenRanges.has(key)) {
                                seenRanges.add(key);
                                matchedCitations.push({
                                  source_id: ref.source_id,
                                  sha256: ref.sha256,
                                  label: ref.label || ref.ref,
                                  start_line: start,
                                  end_line: end,
                                  quote: lines.slice(start - 1, end).join(''),
                                });
                              }
                            } else if (matchedCitations.length === 0) {
                              const end = Math.min(lines.length, 6);
                              const key = `${ref.source_id}:1:${end}`;
                              if (!seenRanges.has(key)) {
                                seenRanges.add(key);
                                matchedCitations.push({
                                  source_id: ref.source_id,
                                  sha256: ref.sha256,
                                  label: ref.label || ref.ref,
                                  start_line: 1,
                                  end_line: end,
                                  quote: lines.slice(0, end).join(''),
                                });
                              }
                            }
                          }

                          return (
                            <div
                              className="n-ws-node-bar"
                              role="region"
                              aria-label={`${s.nodeInspectorRegion}: ${nodeLabel}`}
                            >
                              <div className="n-ws-node-bar__head">
                                <span>
                                  <strong>{nodeLabel}</strong> ({activeNodeAnchor})
                                </span>
                                <button
                                  type="button"
                                  className="n-btn n-btn--primary"
                                  disabled={busy || demo}
                                  onClick={() => {
                                    const firstCite = matchedCitations[0];
                                    if (firstCite) {
                                      setSourceRange({
                                        source_id: firstCite.source_id,
                                        sha256: firstCite.sha256,
                                        start_line: firstCite.start_line,
                                        end_line: firstCite.end_line,
                                      });
                                    }
                                    if (onDiscussCard) {
                                      onDiscussCard({
                                        boardId: board.id,
                                        cardId: card.id,
                                        version: latest.version,
                                        focusNode: {
                                          nodeId: activeNodeAnchor,
                                          label: nodeLabel,
                                          diagramKind: detectDiagramKind(latest.content),
                                        },
                                        citations: matchedCitations,
                                      });
                                    } else {
                                      setInstruction(
                                        isRo
                                          ? `Explică și dezvoltă nodul „${nodeLabel}” (${activeNodeAnchor}) pe baza surselor atașate.`
                                          : `Explain and expand node "${nodeLabel}" (${activeNodeAnchor}) using the attached sources.`,
                                      );
                                    }
                                  }}
                                >
                                  {s.nodeAskInChatBtn}
                                </button>
                              </div>
                              {matchedCitations.length > 0 ? (
                                <ul className="n-ws-node-bar__cites">
                                  {matchedCitations.map((cite) => (
                                    <li key={`${cite.source_id}-${cite.start_line}-${cite.end_line}`} className="n-ws-node-bar__cite">
                                      <span>
                                        {cite.label} · L{cite.start_line}–L{cite.end_line}: {cite.quote.trim().slice(0, 120)}
                                      </span>
                                      <button
                                        type="button"
                                        className="n-btn"
                                        aria-label={`${s.nodeUseSourceBtn} ${cite.label}`}
                                        onClick={() =>
                                          setSourceRange({
                                            source_id: cite.source_id,
                                            sha256: cite.sha256,
                                            start_line: cite.start_line,
                                            end_line: cite.end_line,
                                          })
                                        }
                                      >
                                        {s.nodeUseSourceBtn}
                                      </button>
                                    </li>
                                  ))}
                                </ul>
                              ) : (
                                <small>{s.nodeNoMatchedSources}</small>
                              )}
                            </div>
                          );
                        })()}
                      </>
                    ) : card.kind === 'data' ? (
                      <DataChartLens source={latest.content} lang={lang} />
                    ) : card.kind === 'checklist' ? (
                      <ul className="n-ws-checklist">
                        {latest.content.split(/(\r\n|\n|\r)/).flatMap((line, partIdx) => {
                          if (partIdx % 2 || !line.trim()) return [];
                          const marker = /^(\s*-\s*\[)([ xX])\]/.exec(line);
                          const checked = marker?.[2].toLowerCase() === 'x';
                          const label = line.replace(/^\s*-\s*\[[ xX]\]\s*/, '').replace(/^\s*-\s*/, '');
                          return [(
                            <li key={partIdx} className={`n-ws-checklist__item${checked ? ' is-done' : ''}`}>
                              <label>
                                <input
                                  type="checkbox"
                                  checked={checked}
                                  onChange={() => {
                                    const parts = latest.content.split(/(\r\n|\n|\r)/);
                                    parts[partIdx] = marker
                                      ? line.slice(0, marker[1].length) + (checked ? ' ' : 'x') + line.slice(marker[1].length + 1)
                                      : `- [x] ${label}`;
                                    handlePatchCard(card, { content: parts.join(''), summary: 'Checklist toggle' });
                                  }}
                                />
                                <span>{label.trim() ? label : isRo ? 'Element fără text' : 'Untitled item'}</span>
                              </label>
                            </li>
                          )];
                        })}
                      </ul>
                    ) : card.kind === 'code' ? (
                      runnable ? <details className="n-ws-source"><summary>{isRo ? 'Vezi definiția' : 'View definition'}</summary>
                        <pre className="n-ws-pre">{latest.content}</pre>
                      </details> : <pre className="n-ws-pre">{latest.content}</pre>
                    ) : card.kind === 'markdown' ? (
                      <Markdown text={latest.content} className="md n-ws-prose" />
                    ) : (
                      <div className="n-ws-prose">{latest.content}</div>
                    )}
                  </div>

                  {!isEditing && interactive &&
                    <InteractivePreview key={card.id + '-' + latest.version} source={latest.content} lang={lang} busy={busy}
                      initiallyOpen={calculator || card.id === createdCardId || card.id === lastAccepted?.cardId}
                      onSave={(content) => handlePatchCard(card, { content, summary: calculator
                        ? (isRo ? 'Valori salvate în calculator' : 'Saved calculator inputs')
                        : (isRo ? 'Etichetă de buton modificată' : 'Renamed preview button') })} />}
                  {!isEditing && <CardConversation card={card} ro={isRo} busy={busy} startOpen={card.id === createdCardId}
                    pending={Boolean(pendingProposal)}
                    onAsk={(text, versions) => void handleRefine(text, card, versions)} />}
                  <RevisionSources versions={card.versions} refs={board.context_refs} ro={isRo} />
                  {isReviewOpen && (
                    <VersionDiffView
                      boardId={board.id}
                      card={card}
                      lang={lang}
                      initialAnchor={isSelected ? activeNodeAnchor : ''}
                      onRollback={(ver) => handlePatchCard(card, { rollback_to_version: ver })}
                      onAddComment={async (anchor, text) => {
                        return runOnBoard(board.id, () => mutateWorkshopComment(board.id, card.id, { anchor, text }));
                      }}
                      onToggleResolveComment={async (commentId, resolved) => {
                        await runOnBoard(board.id, () => mutateWorkshopComment(board.id, card.id, {
                          resolve_comment_id: commentId,
                          resolved,
                        }));
                      }}
                      onRefineWithComments={() => {
                        void handleRefine('Address all open inline margin review comments on this card.', card);
                      }}
                      proposal={pendingProposal?.boardId === board.id && pendingProposal?.cardId === card.id ? pendingProposal.value : null}
                      proposalStale={Boolean(pendingProposal && pendingProposal.boardId === board.id && pendingProposal.cardId === card.id
                        && pendingProposal.value.board_updated_at !== board.updated_at)}
                      acceptedHunkIds={acceptedHunkIds}
                      onToggleHunk={(id) => setAcceptedHunkIds((ids) => ids.includes(id) ? ids.filter((x) => x !== id) : [...ids, id])}
                      onApplyProposal={() => void handleApplyProposal(card)}
                      onRejectProposal={() => { forgetPending(board.id); setPendingProposal(null); setAcceptedHunkIds([]); setRecoveryNotice(null); }}
                      busy={busy}
                      onUndoAccepted={lastAccepted?.boardId === board.id && lastAccepted.cardId === card.id
                        && lastAccepted.appliedVersion === latest.version ? () => {
                          void handlePatchCard(card, { rollback_to_version: lastAccepted.baseVersion }).then((ok) => { if (ok) setLastAccepted(null); });
                        } : undefined}
                    />
                  )}
                </article>
              );
            })}
          </div>
        </>
      )}

      <MissionCheckpointStrip lang={lang} />
    </div>
  );
}

export default WorkshopPage;

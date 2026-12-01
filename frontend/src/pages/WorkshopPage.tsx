import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { SourceLabel } from '../frame/kit';
import { fmt, pick, type Lang } from '../frame/strings';
import {
  createWorkshopBoard,
  createWorkshopCard,
  deleteWorkshopBoard,
  deleteWorkshopCard,
  getWorkshopBoard,
  listWorkshopBoards,
  mutateWorkshopComment,
  refineWorkshopBoard,
  updateWorkshopBoard,
  updateWorkshopCard,
} from '../workshop-studio/api';
import { DataChartLens } from '../workshop-studio/DataChartLens';
import { MissionCheckpointStrip } from '../workshop-studio/MissionCheckpointStrip';
import { WORKSHOP_STRINGS } from '../workshop-studio/strings';
import { SvgDiagramRenderer } from '../workshop-studio/SvgDiagramRenderer';
import type {
  CardKind,
  ContextRefKind,
  StylePreset,
  StylePresetId,
  WorkshopBoard,
  WorkshopBoardSummary,
  WorkshopCard,
} from '../workshop-studio/types';
import { VersionDiffView } from '../workshop-studio/VersionDiffView';
import './pages.css';
import './WorkshopPage.css';

const DEMO_PRESETS: StylePreset[] = [
  { id: 'architect', label_en: 'Systems Architect', label_ro: 'Arhitect de sistem', directive: '' },
  { id: 'visual', label_en: 'Visual-First', label_ro: 'Vizual în prim-plan', directive: '' },
  { id: 'concise', label_en: 'Concise Executive', label_ro: 'Executiv concis', directive: '' },
  { id: 'audit', label_en: 'Critical Audit', label_ro: 'Audit critic', directive: '' },
  { id: 'custom', label_en: 'Custom Voice', label_ro: 'Stil personalizat', directive: '' },
];

function makeDemoBoard(): WorkshopBoard {
  return {
    id: 'demo-board',
    title: 'Nerva Beyond-Chat Workbench',
    goal: 'Co-create visual architectures, KPI lenses and verifiable diffs on one spatial board.',
    instructions: 'Prefer deterministic visual cards over long chat walls.',
    style_preset: 'visual',
    context_refs: [
      { kind: 'vault', ref: 'architecture/hud-v2', label: 'HUD v2 Contract' },
      { kind: 'skill', ref: 'file_patch', label: 'H304 Multi-Hunk Patch' },
    ],
    cards: [
      {
        id: 'demo-diag',
        kind: 'diagram',
        title: 'Visual Co-Creation Loop',
        col_span: 1,
        pinned: true,
        versions: [
          {
            version: 1,
            content: 'graph LR\n  Intent[Owner Goal] --> Board[Spatial Pinboard]\n  Board -->|Margin Review| Agent[Governed AI]\n  Agent --> Diff[Version vN+1]',
            author: 'owner',
            summary: 'Initial topology',
            created_at: 1,
          },
        ],
        comments: [
          {
            id: 'c-demo-1',
            anchor: 'Board',
            text: 'Highlight spatial dependency links across cards.',
            author: 'owner',
            resolved: false,
            created_at: 1,
          },
        ],
      },
      {
        id: 'demo-data',
        kind: 'data',
        title: 'AI Workspace Capability Index',
        col_span: 1,
        pinned: true,
        versions: [
          {
            version: 1,
            content: JSON.stringify([
              { Platform: 'Nerva Workshop', Visual: 96, Governance: 98 },
              { Platform: 'Antigravity', Visual: 91, Governance: 92 },
              { Platform: 'Claude Artifacts', Visual: 86, Governance: 78 },
              { Platform: 'ChatGPT Canvas', Visual: 84, Governance: 75 },
            ], null, 2),
            author: 'owner',
            summary: 'Benchmark matrix',
            created_at: 1,
          },
        ],
        comments: [],
      },
    ],
    links: [
      { id: 'l-demo-1', from_card_id: 'demo-diag', to_card_id: 'demo-data', label: 'measures' },
    ],
    created_at: 1,
    updated_at: 1,
    markdown_export: '# Nerva Beyond-Chat Workbench\n',
  };
}

export interface WorkshopPageProps {
  lang: Lang | string;
  demo?: boolean;
}

export function WorkshopPage({ lang, demo = false }: WorkshopPageProps) {
  const s = pick(WORKSHOP_STRINGS, lang);
  const isRo = lang === 'ro';

  const [boards, setBoards] = useState<WorkshopBoardSummary[]>([]);
  const [presets, setPresets] = useState<StylePreset[]>(DEMO_PRESETS);
  const [board, setBoard] = useState<WorkshopBoard | null>(demo ? makeDemoBoard() : null);
  const [loading, setLoading] = useState<boolean>(!demo);
  const [loadErr, setLoadErr] = useState<string | null>(null);

  const [selectedCardId, setSelectedCardId] = useState<string | null>(null);
  const [reviewCardId, setReviewCardId] = useState<string | null>(null);
  const [editingCardId, setEditingCardId] = useState<string | null>(null);
  const [editDraft, setEditDraft] = useState<string>('');
  const [selectedNodeAnchor, setSelectedNodeAnchor] = useState<string>('');

  const [creatingBoard, setCreatingBoard] = useState<boolean>(false);
  const [newBoardTitle, setNewBoardTitle] = useState<string>('');
  const [newBoardGoal, setNewBoardGoal] = useState<string>('');

  const [creatingCard, setCreatingCard] = useState<boolean>(false);
  const [newCardTitle, setNewCardTitle] = useState<string>('');
  const [newCardKind, setNewCardKind] = useState<CardKind>('diagram');
  const [newCardContent, setNewCardContent] = useState<string>('graph TD\n  Start[Idea] --> Next[Prototype]');

  const [addingContext, setAddingContext] = useState<boolean>(false);
  const [ctxKind, setCtxKind] = useState<ContextRefKind>('vault');
  const [ctxRef, setCtxRef] = useState<string>('');

  const [instruction, setInstruction] = useState<string>('');
  const [targetKind, setTargetKind] = useState<CardKind>('diagram');
  const [refining, setRefining] = useState<boolean>(false);
  const [copiedToast, setCopiedToast] = useState<boolean>(false);

  const loadBoardById = useCallback(async (id: string) => {
    const res = await getWorkshopBoard(id);
    if (res?.board) {
      setBoard(res.board);
    }
  }, []);

  const refreshAll = useCallback(async (preferredBoardId?: string) => {
    if (demo) {
      setBoard(makeDemoBoard());
      setLoading(false);
      return;
    }
    setLoading(true);
    setLoadErr(null);
    try {
      const listRes = await listWorkshopBoards();
      const summaries = listRes.boards || [];
      setBoards(summaries);
      if (listRes.style_presets?.length) setPresets(listRes.style_presets);
      const targetId = preferredBoardId || summaries[0]?.id;
      if (targetId) {
        await loadBoardById(targetId);
      } else {
        setBoard(null);
      }
    } catch (err: any) {
      setLoadErr(String(err?.message || 'unavailable'));
    } finally {
      setLoading(false);
    }
  }, [demo, loadBoardById]);

  useEffect(() => {
    refreshAll();
  }, [refreshAll]);

  const sortedCards = useMemo(() => {
    const list = board?.cards || [];
    return [...list].sort((a, b) => Number(b.pinned) - Number(a.pinned));
  }, [board?.cards]);

  const selectedCard = useMemo(
    () => sortedCards.find((c) => c.id === selectedCardId) || null,
    [sortedCards, selectedCardId],
  );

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
    if (demo) {
      setBoard({ ...board, style_preset: presetId });
      return;
    }
    const res = await updateWorkshopBoard(board.id, { style_preset: presetId });
    if (res?.board) setBoard(res.board);
  };

  const handleCreateBoard = async () => {
    if (!newBoardTitle.trim()) return;
    if (demo) {
      setCreatingBoard(false);
      return;
    }
    const res = await createWorkshopBoard({
      title: newBoardTitle.trim(),
      goal: newBoardGoal.trim(),
      style_preset: 'visual',
    });
    setNewBoardTitle('');
    setNewBoardGoal('');
    setCreatingBoard(false);
    if (res?.board) {
      await refreshAll(res.board.id);
    }
  };

  const handleDeleteBoard = async () => {
    if (!board || demo || boards.length <= 1) return;
    await deleteWorkshopBoard(board.id);
    await refreshAll();
  };

  const handleAttachContext = async () => {
    if (!board || !ctxRef.trim()) return;
    const nextRefs = [
      ...(board.context_refs || []),
      { kind: ctxKind, ref: ctxRef.trim(), label: ctxRef.trim().split('/').pop() || ctxRef.trim() },
    ];
    setCtxRef('');
    setAddingContext(false);
    if (demo) {
      setBoard({ ...board, context_refs: nextRefs });
      return;
    }
    const res = await updateWorkshopBoard(board.id, { context_refs: nextRefs });
    if (res?.board) setBoard(res.board);
  };

  const handleRemoveContext = async (idx: number) => {
    if (!board) return;
    const nextRefs = (board.context_refs || []).filter((_, i) => i !== idx);
    if (demo) {
      setBoard({ ...board, context_refs: nextRefs });
      return;
    }
    const res = await updateWorkshopBoard(board.id, { context_refs: nextRefs });
    if (res?.board) setBoard(res.board);
  };

  const handleCreateCard = async () => {
    if (!board || !newCardTitle.trim()) return;
    if (demo) {
      const created: WorkshopCard = {
        id: `demo-${Date.now()}`,
        title: newCardTitle.trim(),
        kind: newCardKind,
        col_span: 1,
        pinned: false,
        versions: [{ version: 1, content: newCardContent, author: 'owner', summary: 'Created', created_at: 2 }],
        comments: [],
      };
      setBoard({ ...board, cards: [...board.cards, created] });
      setNewCardTitle('');
      setCreatingCard(false);
      return;
    }
    await createWorkshopCard(board.id, {
      title: newCardTitle.trim(),
      kind: newCardKind,
      content: newCardContent,
      link_from_card_id: selectedCardId,
    });
    setNewCardTitle('');
    setCreatingCard(false);
    await loadBoardById(board.id);
  };

  const handlePatchCard = async (card: WorkshopCard, patch: Parameters<typeof updateWorkshopCard>[2]) => {
    if (!board) return;
    if (demo) {
      const updatedCards = board.cards.map((c) => {
        if (c.id !== card.id) return c;
        const nextVersions = patch.content !== undefined
          ? [...c.versions, {
            version: c.versions[c.versions.length - 1].version + 1,
            content: patch.content,
            author: 'owner',
            summary: patch.summary || 'Edited',
            created_at: Date.now() / 1000,
          }]
          : c.versions;
        return {
          ...c,
          title: patch.title ?? c.title,
          pinned: patch.pinned ?? c.pinned,
          col_span: patch.col_span ?? c.col_span,
          versions: nextVersions,
        };
      });
      setBoard({ ...board, cards: updatedCards });
      return;
    }
    await updateWorkshopCard(board.id, card.id, patch);
    await loadBoardById(board.id);
  };

  const handleDeleteCard = async (cardId: string) => {
    if (!board) return;
    if (selectedCardId === cardId) setSelectedCardId(null);
    if (reviewCardId === cardId) setReviewCardId(null);
    if (demo) {
      setBoard({
        ...board,
        cards: board.cards.filter((c) => c.id !== cardId),
        links: board.links.filter((l) => l.from_card_id !== cardId && l.to_card_id !== cardId),
      });
      return;
    }
    await deleteWorkshopCard(board.id, cardId);
    await loadBoardById(board.id);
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
    if (demo) {
      setBoard({ ...board, links: nextLinks });
      return;
    }
    const res = await updateWorkshopBoard(board.id, { links: nextLinks });
    if (res?.board) setBoard(res.board);
  };

  const handleRefine = async (overrideInstruction?: string) => {
    if (!board) return;
    const promptText = (overrideInstruction ?? instruction).trim();
    if (!promptText) return;
    setRefining(true);
    try {
      if (demo) {
        if (selectedCard) {
          const latest = selectedCard.versions[selectedCard.versions.length - 1];
          await handlePatchCard(selectedCard, {
            content: `${latest.content}\n\n// Refined: ${promptText}`,
            summary: promptText,
          });
        } else {
          const created: WorkshopCard = {
            id: `demo-ai-${Date.now()}`,
            title: promptText.slice(0, 48),
            kind: targetKind,
            col_span: 1,
            pinned: false,
            versions: [{
              version: 1,
              content: targetKind === 'diagram'
                ? `graph LR\n  Goal[Prompt] --> Out[${promptText.slice(0, 24)}]`
                : `### ${promptText}\nSynthesised in demo preview.`,
              author: 'workshop-demo',
              summary: promptText,
              created_at: Date.now() / 1000,
            }],
            comments: [],
          };
          setBoard({ ...board, cards: [...board.cards, created] });
        }
        setInstruction('');
        return;
      }

      const res = await refineWorkshopBoard(board.id, {
        instruction: promptText,
        card_id: selectedCard?.id || null,
        target_kind: selectedCard ? selectedCard.kind : targetKind,
        link_from_card_id: selectedCard?.id || null,
        resolve_comments: true,
      });
      if (res?.board) setBoard(res.board);
      setInstruction('');
    } finally {
      setRefining(false);
    }
  };

  const handleCopyMarkdown = () => {
    if (!board?.markdown_export) return;
    try {
      navigator.clipboard?.writeText(board.markdown_export);
    } catch {
      // ignore clipboard permissions in headless test
    }
    setCopiedToast(true);
    setTimeout(() => setCopiedToast(false), 2000);
  };

  return (
    <div className="n-ws" data-page="workshop" data-demo={demo ? 'true' : undefined}>
      <p className="n-ws__subtitle">{s.subtitle}</p>

      {demo && (
        <p className="n-pgnote" data-demo-note="">
          <SourceLabel reading={{ state: 'demo', lastGoodAt: null }} lang={lang} /> {s.demoNotice}
        </p>
      )}

      {loading && <p className="n-pgnote">{s.loading}</p>}
      {loadErr && <p className="n-pgnote n-pgnote--alert">{fmt(s.errorLoad, { reason: loadErr })}</p>}

      {board && (
        <>
          <div className="n-ws__toolbar">
            <div className="n-ws__group">
              <span>{s.boardLabel}</span>
              {!demo && boards.length > 0 ? (
                <select
                  className="n-field n-ws-select"
                  aria-label={s.boardLabel}
                  value={board.id}
                  onChange={(e) => {
                    setSelectedCardId(null);
                    setReviewCardId(null);
                    loadBoardById(e.target.value);
                  }}
                >
                  {boards.map((b) => (
                    <option key={b.id} value={b.id}>{b.title} ({b.card_count})</option>
                  ))}
                </select>
              ) : (
                <strong>{board.title}</strong>
              )}
              <button type="button" className="n-btn" onClick={() => setCreatingBoard(!creatingBoard)}>
                {s.newBoard}
              </button>
              {!demo && boards.length > 1 && (
                <button type="button" className="n-btn" onClick={handleDeleteBoard}>
                  {s.deleteCard}
                </button>
              )}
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

            <button type="button" className="n-btn" onClick={() => setCreatingCard(!creatingCard)}>
              + {s.newCard}
            </button>
            <button type="button" className="n-btn" onClick={handleCopyMarkdown}>
              {copiedToast ? s.exportedToast : s.exportMarkdown}
            </button>
          </div>

          {creatingBoard && (
            <div className="n-ws__composer">
              <div className="n-ws__composerrow">
                <input
                  className="n-field n-ws__composerinput"
                  placeholder={s.newBoardPlaceholder}
                  value={newBoardTitle}
                  onChange={(e) => setNewBoardTitle(e.target.value)}
                />
                <input
                  className="n-field n-ws__composerinput"
                  placeholder={s.goalPlaceholder}
                  value={newBoardGoal}
                  onChange={(e) => setNewBoardGoal(e.target.value)}
                />
                <button type="button" className="n-btn n-btn--primary" onClick={handleCreateBoard}>
                  {s.createBoardBtn}
                </button>
                <button type="button" className="n-btn" onClick={() => setCreatingBoard(false)}>
                  {s.cancelBtn}
                </button>
              </div>
            </div>
          )}

          <div className="n-ws__goalbar">
            <p className="n-ws__goaltext">{board.goal || board.title}</p>
            <div className="n-ws__lens">
              <span className="n-ws__lenslabel">{s.contextLens}:</span>
              {(board.context_refs || []).map((ref, idx) => (
                <span key={`${ref.kind}-${ref.ref}-${idx}`} className="n-ws__chip">
                  <b>{ref.kind}</b> {ref.label}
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
                    value={ctxKind}
                    onChange={(e) => setCtxKind(e.target.value as ContextRefKind)}
                  >
                    <option value="vault">vault</option>
                    <option value="file">file</option>
                    <option value="skill">skill</option>
                    <option value="session">session</option>
                  </select>
                  <input
                    className="n-field"
                    placeholder={s.contextRefPlaceholder}
                    value={ctxRef}
                    onChange={(e) => setCtxRef(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter') handleAttachContext(); }}
                  />
                  <button type="button" className="n-btn" onClick={handleAttachContext}>+</button>
                </>
              ) : (
                <button type="button" className="n-btn" onClick={() => setAddingContext(true)}>
                  + {s.addContextBtn}
                </button>
              )}
            </div>
          </div>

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
            <div className="n-ws__composerrow">
              {!selectedCard && (
                <select
                  className="n-field n-ws-select"
                  aria-label="Target card kind"
                  value={targetKind}
                  onChange={(e) => setTargetKind(e.target.value as CardKind)}
                >
                  <option value="diagram">{s.kindDiagram}</option>
                  <option value="data">{s.kindData}</option>
                  <option value="markdown">{s.kindMarkdown}</option>
                  <option value="checklist">{s.kindChecklist}</option>
                  <option value="code">{s.kindCode}</option>
                </select>
              )}
              <input
                className="n-field n-ws__composerinput"
                placeholder={s.composerPlaceholder}
                aria-label={s.composerTitle}
                value={instruction}
                onChange={(e) => setInstruction(e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Enter' && !refining) handleRefine(); }}
              />
              <button
                type="button"
                className="n-btn n-btn--primary"
                disabled={refining || !instruction.trim()}
                onClick={() => handleRefine()}
              >
                {refining ? s.runningRefine : s.runRefine}
              </button>
            </div>
          </div>

          {creatingCard && (
            <div className="n-ws__composer">
              <div className="n-ws__composerrow">
                <input
                  className="n-field n-ws__composerinput"
                  placeholder={s.cardTitlePlaceholder}
                  value={newCardTitle}
                  onChange={(e) => setNewCardTitle(e.target.value)}
                />
                <select
                  className="n-field n-ws-select"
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
                <button type="button" className="n-btn n-btn--primary" onClick={handleCreateCard}>
                  {s.createCardBtn}
                </button>
                <button type="button" className="n-btn" onClick={() => setCreatingCard(false)}>
                  {s.cancelBtn}
                </button>
              </div>
              <textarea
                className="n-ws-textarea"
                value={newCardContent}
                onChange={(e) => setNewCardContent(e.target.value)}
              />
            </div>
          )}

          {/* Spatial Dependency Ribbon (Pure SVG) */}
          {(board.links || []).length > 0 && (
            <div className="n-ws__linksribbon" aria-label="Spatial card topology">
              <svg className="n-ws__linkssvg" viewBox={`0 0 ${Math.max(480, sortedCards.length * 180)} 64`}>
                {sortedCards.map((c, idx) => {
                  const x = 24 + idx * 170;
                  const active = c.id === selectedCardId;
                  return (
                    <g key={c.id} onClick={() => setSelectedCardId(c.id)} style={{ cursor: 'pointer' }}>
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
          <div className="n-ws__grid">
            {sortedCards.map((card) => {
              const latest = card.versions[card.versions.length - 1] || { version: 1, content: '', author: 'owner' };
              const isSelected = selectedCardId === card.id;
              const isReviewOpen = reviewCardId === card.id;
              const isEditing = editingCardId === card.id;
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
                      <span className="n-tag">{kindLabel(card.kind)}</span>
                      <h3
                        className="n-ws-card__title"
                        onClick={() => setSelectedCardId(isSelected ? null : card.id)}
                      >
                        {card.title}
                      </h3>
                      <span className="n-ws-card__meta">v{latest.version} · {latest.author}</span>
                      {openComments.length > 0 && (
                        <span className="n-tag">💬 {openComments.length}</span>
                      )}
                    </div>

                    <div className="n-ws-card__actions">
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
                          value={editDraft}
                          onChange={(e) => setEditDraft(e.target.value)}
                        />
                        <div>
                          <button
                            type="button"
                            className="n-btn n-btn--primary"
                            onClick={async () => {
                              await handlePatchCard(card, { content: editDraft, summary: 'Manual edit' });
                              setEditingCardId(null);
                            }}
                          >
                            {s.saveVersion}
                          </button>
                        </div>
                      </div>
                    ) : card.kind === 'diagram' ? (
                      <SvgDiagramRenderer
                        source={latest.content}
                        lang={lang}
                        selectedNodeId={selectedNodeAnchor}
                        commentedAnchors={commentedAnchors}
                        onSelectNode={(nodeId) => {
                          setSelectedNodeAnchor(nodeId);
                          setReviewCardId(card.id);
                        }}
                      />
                    ) : card.kind === 'data' ? (
                      <DataChartLens source={latest.content} lang={lang} />
                    ) : card.kind === 'checklist' ? (
                      <ul className="n-ws-checklist">
                        {latest.content.split(/\r?\n/).filter((l) => l.trim()).map((line, lineIdx) => {
                          const checked = /^-\s*\[[xX]\]/.test(line.trim());
                          const label = line.replace(/^-\s*\[[ xX]\]\s*/, '').replace(/^-\s*/, '');
                          return (
                            <li key={lineIdx} className={`n-ws-checklist__item${checked ? ' is-done' : ''}`}>
                              <input
                                type="checkbox"
                                checked={checked}
                                onChange={() => {
                                  const lines = latest.content.split(/\r?\n/).filter((l) => l.trim());
                                  lines[lineIdx] = `- [${checked ? ' ' : 'x'}] ${label}`;
                                  handlePatchCard(card, { content: lines.join('\n'), summary: 'Checklist toggle' });
                                }}
                              />
                              <span>{label}</span>
                            </li>
                          );
                        })}
                      </ul>
                    ) : card.kind === 'code' ? (
                      <pre className="n-ws-pre">{latest.content}</pre>
                    ) : (
                      <div className="n-ws-prose">{latest.content}</div>
                    )}
                  </div>

                  {isReviewOpen && (
                    <VersionDiffView
                      boardId={board.id}
                      card={card}
                      lang={lang}
                      demo={demo}
                      initialAnchor={selectedNodeAnchor}
                      onRollback={(ver) => handlePatchCard(card, { rollback_to_version: ver })}
                      onAddComment={async (anchor, text) => {
                        if (demo) {
                          const nextCmt = {
                            id: `c-${Date.now()}`,
                            anchor,
                            text,
                            author: 'owner',
                            resolved: false,
                            created_at: Date.now() / 1000,
                          };
                          setBoard({
                            ...board,
                            cards: board.cards.map((c) => (c.id === card.id ? { ...c, comments: [...c.comments, nextCmt] } : c)),
                          });
                          return;
                        }
                        await mutateWorkshopComment(board.id, card.id, { anchor, text });
                        await loadBoardById(board.id);
                      }}
                      onToggleResolveComment={async (commentId, resolved) => {
                        if (demo) {
                          setBoard({
                            ...board,
                            cards: board.cards.map((c) => (
                              c.id === card.id
                                ? { ...c, comments: c.comments.map((cm) => (cm.id === commentId ? { ...cm, resolved } : cm)) }
                                : c
                            )),
                          });
                          return;
                        }
                        await mutateWorkshopComment(board.id, card.id, {
                          resolve_comment_id: commentId,
                          resolved,
                        });
                        await loadBoardById(board.id);
                      }}
                      onRefineWithComments={() => {
                        setSelectedCardId(card.id);
                        handleRefine('Address all open inline margin review comments on this card.');
                      }}
                    />
                  )}
                </article>
              );
            })}
          </div>
        </>
      )}

      <MissionCheckpointStrip lang={lang} demo={demo} />
    </div>
  );
}

export default WorkshopPage;

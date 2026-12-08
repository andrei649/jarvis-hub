import React, { useEffect, useState } from 'react';
import { pick } from '../frame/strings';
import {
  createDeepResearchReport,
  exportDeepResearchToWorkshop,
  getDeepResearchReport,
  listDeepResearchReports,
  type DeepResearchCitation,
  type DeepResearchReport,
} from './api';
import { WORKSHOP_STRINGS } from './strings';
import type { WorkshopBoard } from './types';

interface Props {
  board: WorkshopBoard | null;
  lang: string;
  onImported?: (boardId: string) => void;
}

export function WorkshopDeepResearch({ board, lang, onImported }: Props) {
  const s = pick(WORKSHOP_STRINGS, lang);
  const [question, setQuestion] = useState('');
  const [sourceTitle, setSourceTitle] = useState('');
  const [sourceText, setSourceText] = useState('');
  const [reports, setReports] = useState<DeepResearchReport[]>([]);
  const [activeReport, setActiveReport] = useState<DeepResearchReport | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [errorMsg, setErrorMsg] = useState('');

  useEffect(() => {
    let alive = true;
    listDeepResearchReports(10)
      .then((res) => {
        if (alive && Array.isArray(res?.reports)) {
          setReports(res.reports);
        }
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, []);

  const badgeLabel = (status: DeepResearchCitation['status']) => {
    if (status === 'exact_match') return s.deepResearchBadgeExact;
    if (status === 'normalized_match') return s.deepResearchBadgeNormalized;
    return s.deepResearchBadgeUnverified;
  };

  const handleBuildReport = async () => {
    if (busy || question.trim().length < 3) return;
    setBusy(true);
    setErrorMsg('');
    setNotice('');
    try {
      const manualSources = sourceText.trim()
        ? [
            {
              label: sourceTitle.trim() || 'Local Research Note',
              text: sourceText,
              kind: 'vault' as const,
            },
          ]
        : [];
      const res = await createDeepResearchReport({
        question: question.trim(),
        board_id: board?.id ?? null,
        sources: manualSources,
        max_subqueries: 3,
      });
      setActiveReport(res.report);
      setReports((prev) => [
        res.report,
        ...prev.filter((item) => item.report_id !== res.report.report_id),
      ]);
    } catch (err: any) {
      setErrorMsg(String(err?.message || 'deep research failed'));
    } finally {
      setBusy(false);
    }
  };

  const handleInspectReport = async (reportId: string) => {
    if (busy) return;
    setBusy(true);
    setErrorMsg('');
    try {
      const res = await getDeepResearchReport(reportId);
      setActiveReport(res.report);
    } catch (err: any) {
      setErrorMsg(String(err?.message || 'report read failed'));
    } finally {
      setBusy(false);
    }
  };

  const handleExportToBoard = async () => {
    if (busy || !activeReport || !board) return;
    setBusy(true);
    setErrorMsg('');
    setNotice('');
    try {
      await exportDeepResearchToWorkshop(activeReport.report_id, {
        board_id: board.id,
        col_span: 2,
      });
      setNotice(s.deepResearchImportedNote);
      onImported?.(board.id);
    } catch (err: any) {
      setErrorMsg(String(err?.message || 'workshop export failed'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      role="region"
      aria-label={s.deepResearchHeading}
      style={{ display: 'grid', gap: 8, padding: '8px 0' }}
    >
      <strong>{s.deepResearchHeading}</strong>

      <label style={{ display: 'grid', gap: 4 }}>
        {s.deepResearchQuestionLabel}
        <input
          className="n-field"
          value={question}
          placeholder={s.deepResearchQuestionPlaceholder}
          onChange={(e) => setQuestion(e.target.value)}
        />
      </label>

      <div style={{ display: 'grid', gap: 6 }}>
        <label style={{ display: 'grid', gap: 4 }}>
          {s.deepResearchSourceTitleLabel}
          <input
            className="n-field"
            value={sourceTitle}
            onChange={(e) => setSourceTitle(e.target.value)}
          />
        </label>
        <label style={{ display: 'grid', gap: 4 }}>
          {s.deepResearchSourceTextLabel}
          <textarea
            className="n-field"
            rows={3}
            value={sourceText}
            placeholder={s.deepResearchSourceTextPlaceholder}
            onChange={(e) => setSourceText(e.target.value)}
          />
        </label>
      </div>

      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        <button
          type="button"
          className="n-btn n-btn--primary"
          disabled={busy || question.trim().length < 3}
          onClick={() => void handleBuildReport()}
        >
          {s.deepResearchRunBtn}
        </button>
        {activeReport && board && (
          <button
            type="button"
            className="n-btn"
            disabled={busy}
            onClick={() => void handleExportToBoard()}
          >
            {s.deepResearchImportBtn}
          </button>
        )}
      </div>

      {errorMsg && (
        <p role="alert" className="n-pgnote n-pgnote--alert">
          {errorMsg}
        </p>
      )}
      {notice && (
        <p role="status" className="n-pgnote">
          {notice}
        </p>
      )}

      {reports.length > 0 && (
        <div role="group" aria-label={s.deepResearchHistoryLabel} style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
          <span>{s.deepResearchHistoryLabel}:</span>
          {reports.slice(0, 6).map((item) => (
            <button
              key={item.report_id}
              type="button"
              className="n-btn"
              aria-label={`${s.deepResearchInspectBtn} ${item.question}`}
              onClick={() => void handleInspectReport(item.report_id)}
            >
              {s.deepResearchInspectBtn} · {item.question.slice(0, 36)}
            </button>
          ))}
        </div>
      )}

      {activeReport && (
        <div
          style={{
            border: '1px solid var(--n-rule)',
            borderRadius: 'var(--n-r-1)',
            padding: 8,
            display: 'grid',
            gap: 8,
          }}
        >
          <div>
            <strong>{activeReport.question}</strong> ·{' '}
            <span>
              {activeReport.grounding_summary.exact_match_count +
                activeReport.grounding_summary.normalized_match_count}
              /{activeReport.grounding_summary.total_citations}
            </span>
          </div>

          <div>
            <strong>{s.deepResearchSubqueriesHeading}</strong>
            <ol style={{ margin: '4px 0 0 18px', padding: 0 }}>
              {activeReport.subqueries.map((sq, idx) => (
                <li key={idx}>{sq}</li>
              ))}
            </ol>
          </div>

          <ul style={{ listStyle: 'none', margin: 0, padding: 0, display: 'grid', gap: 6 }}>
            {activeReport.citations.map((cit) => (
              <li
                key={cit.citation_id}
                style={{
                  borderLeft: '2px solid var(--n-rule-strong)',
                  paddingLeft: 8,
                }}
              >
                <div>
                  <strong>[{badgeLabel(cit.status)}]</strong> {cit.statement} ({cit.source_label}
                  {cit.start_line ? ` L${cit.start_line}–L${cit.end_line}` : ''})
                </div>
                <blockquote style={{ margin: '2px 0 0 0', color: 'var(--n-text-2)' }}>
                  {cit.quote}
                </blockquote>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

import React, { Suspense } from 'react';
import {
  CRASH_STRINGS, CopyButton, KeptTexts, ReloadButton, describeError, isPageFileFailure, losesNothing, pageLang, recoverPage, unsentNow, type RecoveryEnd, type Unsent,
} from './crash-recovery';
import { pick } from './frame/strings';

const messageStyle = (overlay = false): React.CSSProperties => overlay ? { position: 'fixed', inset: '10% 5% auto', zIndex: 90, padding: 24, background: 'var(--void-2)', border: '1px solid var(--panel-line)' } : { padding: 24 };

export function RouteFallback({ overlay = false }: { overlay?: boolean }) { return <div role="status" aria-live="polite" style={messageStyle(overlay)}>Loading page…</div>; }

/* One page or overlay that failed; the frame around it still works. A page file that did not load
   (after an update its name changed) can only come back with a fresh page, so that one reloads by
   itself within the budget of crash-recovery.tsx. Any other error stays here and says so. */
type Failure = { error: unknown; end: RecoveryEnd | null; before: Unsent; lost: readonly string[] };
class RouteError extends React.Component<{ children: React.ReactNode; overlay?: boolean }, { failure: Failure | null }> {
  state: { failure: Failure | null } = { failure: null };
  private gone = false;
  static getDerivedStateFromError(error: unknown) { return { failure: { error, end: null, before: unsentNow(), lost: [] } }; }
  componentDidMount() { this.gone = false; }
  componentWillUnmount() { this.gone = true; }
  componentDidCatch(error: unknown) {
    // What was typed on the part that is gone now, and is held nowhere else (the composer, a form).
    const before = this.state.failure?.before ?? { busy: false, texts: [] }, still = unsentNow();
    const lost = before.texts.filter((text) => !still.texts.includes(text));
    const lostSecret = before.busy && !still.busy;   // it cannot be given back, so the owner is told
    const say = (end: RecoveryEnd | null) => { if (!this.gone) this.setState({ failure: { error, end, before, lost } }); };
    if (!isPageFileFailure(error)) say(null);
    else void recoverPage(error, () => !this.gone && !lost.length && !lostSecret && losesNothing()).then(say);
  }
  render() {
    const { failure } = this.state;
    if (!failure) return this.props.children;
    const lang = pageLang();
    const s = pick(CRASH_STRINGS, lang);
    const missing = isPageFileFailure(failure.error);
    if (missing && (failure.end === null || failure.end === 'reloading')) return <div role="status" style={messageStyle(this.props.overlay)}>{s.reloading}</div>;
    const detail = describeError(failure.error);
    return (
      <div role="alert" lang={lang} style={{ ...messageStyle(this.props.overlay), overflowWrap: 'anywhere' }}>
        <p>{s.route}{missing && failure.end && failure.end !== 'reloading' ? ` ${s[failure.end]}` : ''}</p>
        <KeptTexts texts={failure.lost} lang={lang} />
        {!missing && <button type="button" className="tool-btn" onClick={() => this.setState({ failure: null })}>{s.again}</button>}{' '}
        <ReloadButton lang={lang} />
        <details><summary>{s.details}</summary><code>{detail}</code> <CopyButton text={detail} label={s.copyDetail} lang={lang} /></details>
      </div>
    );
  }
}
export function RouteBoundary({ children, routeKey, overlay = false }: { children: React.ReactNode; routeKey?: string; overlay?: boolean }) {
  return <RouteError key={routeKey} overlay={overlay}><Suspense fallback={<RouteFallback overlay={overlay} />}>{children}</Suspense></RouteError>;
}

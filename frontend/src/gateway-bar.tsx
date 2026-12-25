/* H175 — says, on every page, that this window is on another hub, and is the way back.
   When that hub does not answer, or the gateway was removed, it says so here: every panel would
   otherwise show its own "offline" with no hint that this hub is fine. Renders nothing on this
   hub. */
import React, { useEffect, useState, useSyncExternalStore } from 'react';
import { currentGateway, gatewayTrouble, LOCAL, onGatewayTrouble, openGateway } from './gateway';
import { gatewayMessage, GATEWAY_STRINGS } from './gateway-strings';
import { apiPost } from './api/client';
import { fmt, pick } from './frame/strings';
import './gateway-bar.css';

function usePageLang(): string {
  return useSyncExternalStore((changed) => {
    const observer = new MutationObserver(changed);
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['lang'] });
    return () => observer.disconnect();
  }, () => document.documentElement.lang);
}

export function GatewayBar() {
  const gateway = currentGateway();
  const s = pick(GATEWAY_STRINGS, usePageLang());
  const [trouble, setTrouble] = useState(gatewayTrouble);
  useEffect(() => onGatewayTrouble(() => setTrouble(gatewayTrouble())), []);
  if (!gateway) return null;
  const back = async () => {
    // Recorded so that "last used" opens this hub next time; going back never waits on it.
    try { await apiPost(`/api/gateways/${LOCAL}/use`, {}, { admin: true, timeoutMs: 3000 }); } catch { /* go back anyway */ }
    openGateway({ id: LOCAL, label: '' });
  };
  return (
    <div className="gateway-bar" data-testid="gateway-bar">
      <span role="status">{fmt(s.onGateway, { name: gateway.label })}</span>
      {trouble && <span role="alert">{gatewayMessage(s, trouble)}</span>}
      {trouble && <button type="button" className="tool-btn" onClick={() => window.location.reload()}>{s.again}</button>}
      <button type="button" className="tool-btn" onClick={() => { void back(); }}>{s.useThisHub}</button>
    </div>
  );
}

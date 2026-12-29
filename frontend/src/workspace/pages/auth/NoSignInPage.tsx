/* Shown instead of sign-in, setup and the invite page where the server refuses to open a session:
   plain HTTP from another device, or a proxy that changes the address (H509). A form here would
   send a password only to have it refused, so there is none; the page says what to change. On an
   https:// page the browser's side is already right: the proxy in front has to be corrected. */
import React from 'react';
import type { SessionInfo } from '../../api/types';
import { useI18n } from '../../i18n';
import { Notice } from '../../ui';
import { AuthLayout } from './AuthLayout';

export function NoSignInPage({ reason }: { reason: SessionInfo['reason'] }) {
  const { t } = useI18n();
  const secure = window.location.protocol === 'https:';
  return (
    <AuthLayout title={t(secure ? 'auth.insecure.proxyTitle' : 'auth.insecure.title')}>
      <Notice tone="warning" live="polite">
        {t(reason === 'origin_mismatch' ? 'auth.insecure.origin'
          : secure ? 'auth.insecure.proxy' : 'auth.insecure.https')}
      </Notice>
      <p className="ws-auth__help">{t(secure ? 'auth.insecure.proxyHelp' : 'auth.insecure.help')}</p>
    </AuthLayout>
  );
}

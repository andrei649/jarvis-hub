import React, { useEffect, useState } from 'react';
import { appUrl } from '../../base-path';
import { api, baseHeaders, toApiError } from '../api/client';
import { describeError } from '../app/errors';
import { useI18n } from '../i18n';
import { useDocumentTitle } from '../router';
import { Button, Card, EmptyState, LoadingBlock, Notice, PageHeader } from '../ui';

type Publication = {
  id: number;
  title: string;
  current_revision_id: number | null;
  sha256: string | null;
  preview: {
    card_count: number;
    version_count: number;
    source_manifest: { source_id: string; sha256: string }[];
  } | null;
};

export function WorkshopPublicationsPage() {
  const i18n = useI18n();
  const { t, tn } = i18n;
  useDocumentTitle(t('nav.workshopPublications'));
  const [items, setItems] = useState<Publication[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const refresh = async () => {
    setError(null);
    try {
      const response = await api.get<{ items: Publication[] }>(appUrl('/api/workspace/workshop-publications'));
      setItems(response.items);
    } catch (reason) {
      setError(reason);
    }
  };
  useEffect(() => { void refresh(); }, []);

  const download = async (item: Publication) => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const response = await fetch(appUrl(`/api/workspace/workshop-publications/${item.id}/download`),
        { headers: baseHeaders('GET'), credentials: 'same-origin', cache: 'no-store' });
      if (!response.ok) throw await toApiError(response);
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `workshop-${(item.sha256 || '').slice(0, 12)}.json`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (reason) {
      setError(reason);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section>
      <PageHeader
        title={t('nav.workshopPublications')}
        description={t('workshopPublications.description')}
        actions={(
          <Button size="sm" icon="refresh" disabled={busy} onClick={() => void refresh()}>
            {t('common.refresh')}
          </Button>
        )}
      />
      <Notice tone="accent">{t('workshopPublications.officeNote')}</Notice>
      {error ? (
        <Notice tone="danger" live="assertive" action={<Button size="sm" icon="refresh" onClick={() => void refresh()}>{t('common.retry')}</Button>}>
          {describeError(i18n, error)}
        </Notice>
      ) : null}
      {items === null && !error ? (
        <LoadingBlock label={t('common.loading')} />
      ) : items && items.length === 0 ? (
        <EmptyState
          icon="layers"
          title={t('workshopPublications.empty')}
          body={t('workshopPublications.emptyBody')}
        />
      ) : items ? (
        <div className="ws-stack">
          {items.map((item) => (
            <Card key={item.id}>
              <div className="ws-row ws-row--between">
                <div>
                  <strong>{item.title}</strong> · #{item.id} · <code>{item.sha256 || t('workshopPublications.draft')}</code>
                  {item.preview ? (
                    <p className="ws-muted">
                      {tn('workshopPublications.cards', item.preview.card_count)}
                      {' · '}
                      {tn('workshopPublications.versions', item.preview.version_count)}
                      {' · '}
                      {tn('workshopPublications.sources', item.preview.source_manifest.length)}
                    </p>
                  ) : null}
                </div>
                {item.current_revision_id !== null ? (
                  <Button variant="primary" size="sm" icon="download" disabled={busy} onClick={() => void download(item)}>
                    {t('workshopPublications.download')}
                  </Button>
                ) : null}
              </div>
            </Card>
          ))}
        </div>
      ) : null}
    </section>
  );
}

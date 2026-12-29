import type { Citation } from '../../api/types';
import type { I18n } from '../../i18n';

/** Whether the citation quotes a document that OCR read: its figures may be misread. */
export function fromScan(citation: Citation): boolean {
  return 'ocr' in citation && citation.ocr === true;
}

/** A source in words, for text that leaves the app: its title, page, and whether it is a scan. */
export function sourceLine({ t }: Pick<I18n, 't'>, citation: Citation): string {
  const page = citation.page !== null && citation.page !== undefined ? `, ${t('source.page', { page: String(citation.page) })}` : '';
  return `${citation.title}${page}${fromScan(citation) ? `. ${t('source.scan')}` : ''}`;
}

/** A line for each scanned source: for text that leaves the app without a list
    of its sources (a copied answer, an emailed or printed report). */
export function scanLines(i18n: Pick<I18n, 't'>, citations: Citation[]): string[] {
  return citations.filter(fromScan).map((c) => `[${c.n}] ${sourceLine(i18n, c)}`);
}

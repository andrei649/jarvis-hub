/** Public deployment URLs live here; route registries and API paths stay logical. */
declare global { interface Window { __NERVA_BASE_PATH__?: string } }
export function basePath(): string { return window.__NERVA_BASE_PATH__ || ''; }
/** H175: the gateway this window is opened on ('' = this hub), set once at boot (gateway.ts). */
let gatewayRoot = '';
export function setGatewayRoot(id: string): void { gatewayRoot = id ? '/api/gateways/' + id + '/hub' : ''; }
/** True for a request that this hub passes on to the window's gateway. */
export function goesToGateway(url: string): boolean {
  return !!gatewayRoot && url.startsWith(basePath() + gatewayRoot + '/');
}
// The page itself, its sign-in and its gateway list always belong to the hub that served it.
const OWN = /^\/(?:$|(?:v2|static|workspace|_backup-save|sw-v2\.js|manifest[^/]*)(?:[/?#]|$)|api\/(?:auth|gateways)(?:[/?#]|$))/;
export function appUrl(path: string): string {
  if (!path.startsWith('/') || path.startsWith('//') || path.includes('\\') || /[\u0000-\u0020\u007f]/.test(path)) {
    throw new Error('logical root path required');
  }
  return basePath() + (gatewayRoot && !OWN.test(path) ? gatewayRoot : '') + path;
}
/** null distinguishes another application from our root (including exact boundaries). */
export function logicalPath(path: string): string | null {
  const base = basePath();
  if (!base) return path;
  if (path === base) return '/';
  return path.startsWith(base + '/') ? path.slice(base.length) : null;
}
/** Server-provided links may be external or blob URLs: leave those untouched. */
export function internalLink(url: string): string {
  return url.startsWith('/') && !url.startsWith('//') && !url.includes('\\') ? appUrl(url) : url;
}

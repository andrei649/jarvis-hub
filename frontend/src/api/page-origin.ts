/* Whether this page was opened over the network, and the address it was opened by (H509).

   A browser marks a request as same-origin (Sec-Fetch-Site) only over HTTPS or on loopback,
   and sends no Origin on a same-origin read. So every networked page states its address: over
   plain HTTP it is the hub's only evidence that a read comes from its own page, and over HTTPS
   it shows the hub that a proxy changes the address, before a sign-in fails for it. Another
   site cannot add this header: the browser would ask the hub first, and the hub says no. */

const LOOPBACK = new Set(['localhost', '127.0.0.1', '[::1]', '::1']);
const PROFILE_LOOPBACK = /^nerva-[0-9a-f]{32}\.localhost$/;

/** True when the page was opened by a network name or address, not loopback. */
export function isNetworkedOrigin(): boolean {
  if (typeof window === 'undefined' || !window.location) return false;
  const host = (window.location.hostname || '').toLowerCase();
  return !!host && !LOOPBACK.has(host) && !PROFILE_LOOPBACK.test(host);
}

/** The page-address header on a networked page; nothing on loopback. */
export function pageOriginHeaders(): Record<string, string> {
  return isNetworkedOrigin() ? { 'X-Nerva-Page-Origin': window.location.origin } : {};
}

/* A browser hides the microphone from a page that another device opened over plain http. The address
   has to change then, not the browser, so the message says so and names the steps. */
export function micNeedsHttps(): boolean {
  return globalThis.isSecureContext === false && typeof navigator !== 'undefined' && !navigator.mediaDevices?.getUserMedia;
}

/** The section of docs/PHONE_ACCESS.md with the steps, in the HUD's own documentation page. */
export const HTTPS_STEPS = '/v2/console/docs?doc=phone-access#https-for-the-microphone';

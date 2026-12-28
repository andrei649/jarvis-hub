export const FIRST_RUN_DISMISS_KEY = 'hud.firstrun.dismissed';

export function shouldShowFirstRun(cc: any): boolean {
  if (!cc || !cc.model || !cc.wizard) return false;
  // A model that is only waiting for its first message is no reason to ask again at every start.
  return (cc.model.ready !== true && cc.model.loads_on_use !== true) || cc.wizard.complete !== true;
}


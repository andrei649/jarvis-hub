import './gateway-boot';   // first: it decides which hub every other module talks to
import { createRoot } from 'react-dom/client';
import App from './app';
import { AppBoundary, ReloadedNote } from './crash-recovery';
import { isFloatingDesktop } from './desktop';
import { chooseGateway, gatewayUndecided } from './gateway';
import { GatewayBar } from './gateway-bar';
import { OwnerSignIn } from './owner-sign-in';
import { applyInitialAppearance } from './theme/apply';
import { readCachedAppearance } from './appearance';
import { loadRomanian } from './romanian/words';
import './styles.css';
import './theme/index.css';

// Theme contract v1 §7: the cached appearance goes onto <html> before React renders, so the first
// paint is already in the owner's theme (index.html carries the default theme until this runs).
applyInitialAppearance();

function start() {
  createRoot(document.getElementById('root')!).render(
    // Two boundaries: a broken app keeps the way back from a gateway and the sign-in screen.
    <AppBoundary>
      <GatewayBar />
      <ReloadedNote />
      <AppBoundary>{isFloatingDesktop() ? <App floating /> : <App />}</AppBoundary>
      <OwnerSignIn />
    </AppBoundary>,
  );
}

/** In Romanian the first page waits for its words, instead of being drawn in English and then again. */
function begin() {
  if (readCachedAppearance().lang === 'ro') void loadRomanian().then(start);
  else start();
}

if (gatewayUndecided()) void chooseGateway().then((elsewhere) => (elsewhere ? window.location.reload() : begin()));
else begin();

/* H211 - the first script in the frame of a UI plugin. It takes away what could reach the network past the
   frame's policy, and gives the plugin `nerva`: read a fact the owner allowed, ask the owner to open a page,
   follow the look and the language, and build elements (HTML text is refused in this frame).
   Guide: docs/developer/ui-plugins.md. */
(function () {
  'use strict';
  // A content policy does not cover WebRTC. No other window with these names can be made in this frame.
  ['RTCPeerConnection', 'webkitRTCPeerConnection', 'mozRTCPeerConnection', 'RTCIceGatherer', 'RTCIceTransport', 'WebTransport']
    .forEach(function (name) {
      try { delete window[name]; } catch (error) { /* not removable: hidden below */ }
      Object.defineProperty(window, name, { value: undefined, writable: false, configurable: false });
    });

  var port = null, last = 0, calls = new Map(), held = [], followers = { theme: [], language: [] }, known = {};

  function deliver(event) {
    var message = event.data;
    if (!message || typeof message !== 'object') return;
    if (message.changed === 'theme' || message.changed === 'language') { changed(message.changed, message.value); return; }
    var call = calls.get(message.id);
    if (!call) return;
    calls.delete(message.id);
    if (message.ok) call.resolve(message.value); else call.reject(new Error(String(message.error || 'refused')));
  }

  function changed(name, value) {
    known[name] = value;
    if (name === 'theme' && value && value.colors) {
      Object.keys(value.colors).forEach(function (key) { document.documentElement.style.setProperty('--nerva-' + key, value.colors[key]); });
      document.documentElement.style.colorScheme = value.scheme === 'light' ? 'light' : 'dark';
    }
    if (name === 'language') document.documentElement.lang = value === 'ro' ? 'ro' : 'en';
    followers[name].slice().forEach(function (tell) { tell(value); });
  }

  window.addEventListener('message', function begin(event) {
    if (port || event.source !== window.parent || event.data !== 'nerva' || !event.ports[0]) return;
    event.stopImmediatePropagation();
    window.removeEventListener('message', begin);
    port = event.ports[0];
    port.onmessage = deliver;
    held.forEach(function (message) { port.postMessage(message); });
    held = [];
  });

  function ask(message) {
    return new Promise(function (resolve, reject) {
      message.id = ++last;
      calls.set(message.id, { resolve: resolve, reject: reject });
      if (port) port.postMessage(message); else held.push(message);
    });
  }

  function element(tag, properties) {
    var made = document.createElement(tag);
    Object.entries(properties || {}).forEach(function (entry) {
      var name = entry[0], value = entry[1];
      if (/^on/.test(name) && typeof value === 'function') made.addEventListener(name.slice(2).toLowerCase(), value);
      else if (name === 'text') made.textContent = value;
      else if (value === true) made.setAttribute(name, '');
      else if (value !== false && value != null) made.setAttribute(name, String(value));
    });
    Array.prototype.slice.call(arguments, 2).flat().forEach(function (child) {
      made.append(child instanceof Node ? child : document.createTextNode(String(child)));
    });
    return made;
  }

  window.nerva = Object.freeze({
    api: 1,
    root: document.getElementById('plugin'),
    /** A fact named in "reads" of nerva-ui.json. Rejects when the owner turned it off. */
    read: function (name) { return ask({ call: 'read', name: String(name) }); },
    /** Ask the owner to open a page of Nerva, by its id. Resolves with true or false: what they chose. */
    navigate: function (page) { return ask({ call: 'navigate', page: String(page) }); },
    /** follow('theme' | 'language', fn): now, and each time it changes. Needs the same entry in "reads". */
    follow: function (name, tell) {
      if (!followers[name] || typeof tell !== 'function') throw new TypeError('follow theme or language');
      followers[name].push(tell);
      if (name in known) tell(known[name]);
    },
    element: element
  });
})();

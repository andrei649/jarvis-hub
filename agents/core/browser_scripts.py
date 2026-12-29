"""JavaScript in the page of the hub's own browser, as an approved step (H306).

``read_js`` reads: Chrome itself ends the script the moment it would change anything
(``throwOnSideEffect``), so a value can be looked up and nothing clicked, stored or sent. ``execute_js`` may
change the page and is approved as a mutation, like a click. Both run the exact text on the card, for about
three seconds (:data:`MAX_SCRIPT_MS`, not counting a dialog that waits for the owner), and hand back at most :data:`MAX_RESULT_CHARS` characters of what it returned.
"""
from __future__ import annotations

import asyncio
import contextlib

from .browser_dialogs import DialogWatch

MAX_SCRIPT = 4_000
MAX_RESULT_CHARS = 4_000
MAX_ERROR_CHARS = 300
MAX_SCRIPT_MS = 3_000

DETAILS = {
    'browser_script_would_change_page': (
        'A "read_js" script may only read, and this one would have changed something, so Chrome ended it. Reads '
        'that Chrome cannot tell from a change, such as localStorage and "new URL", are refused too. Ask for '
        '"execute_js" when the page has to change.'),
    'browser_script_failed': 'The script ended with an error, so the steps after it were not done.',
    'browser_script_timeout': 'The script was not finished in about three seconds, so the steps after it were not done.',
}

# The script is an expression in one, and a function body in the other. JSON is made in the page, so only the
# bounded text leaves it.
_SHOWN = """const text = typeof value === 'string' ? value : JSON.stringify(value);
  return {kind: value === null ? 'null' : Array.isArray(value) ? 'array' : typeof value,
          text: typeof text === 'string' ? text.slice(0, MAX_RESULT_CHARS) : '', length: typeof text === 'string' ? text.length : 0};
""".replace('MAX_RESULT_CHARS', str(MAX_RESULT_CHARS))
_READ = '(() => {\n  const value = (\n%s\n  );\n  ' + _SHOWN + '})()'
_EXECUTE = '(async () => {\n  const value = await (async () => {\n%s\n  })();\n  ' + _SHOWN + '})()'


def plain(text: str) -> str:
    """*text* without half characters: a page can cut one in two, and such a half cannot be stored."""
    return text.encode('utf-16-le', 'surrogatepass').decode('utf-16-le', 'replace')


class ScriptRefused(Exception):
    """A script that did not end well; the text is a key of :data:`DETAILS`."""

    def __init__(self, reason: str, error: str = '') -> None:
        super().__init__(reason)
        self.reason, self.error = reason, plain(error)[:MAX_ERROR_CHARS]


def valid_script(script: object) -> bool:
    return type(script) is str and bool(script.strip()) and len(script) <= MAX_SCRIPT


async def _end(devtools) -> None:
    """End the script that runs now. Chrome would end the next one instead when none does, so one is given."""
    with contextlib.suppress(Exception):
        async with asyncio.timeout(2):
            await devtools.send('Runtime.terminateExecution')
            await devtools.send('Runtime.evaluate', {'expression': '0', 'silent': True})


async def run_script(devtools, dialogs: DialogWatch, script: str, *, may_change: bool) -> dict:
    """Run *script* in the page that *devtools*, a DevTools session, belongs to."""
    # Not str.format or %: the script is put in as it is.
    source = (_EXECUTE if may_change else _READ).replace('%s', script, 1)
    # Chrome's own limit would also run while a dialog of the script waits for the owner, so a script that may
    # open one is ended from here.
    call = devtools.send('Runtime.evaluate', {
        'expression': source, 'returnByValue': True, 'silent': True, 'throwOnSideEffect': not may_change,
        **({'awaitPromise': True} if may_change else {'timeout': MAX_SCRIPT_MS})})
    try:
        answer = await dialogs.until_dialog(call, keep=may_change, limit=(MAX_SCRIPT_MS + 1_000) / 1000)
    except TimeoutError:
        await _end(devtools)
        raise ScriptRefused('browser_script_timeout') from None
    except Exception as exc:
        if 'terminated' in str(exc):
            raise ScriptRefused('browser_script_timeout') from None
        if may_change and 'navigated' in str(exc):          # it went to another page, and ended with its own
            return {'observation': 'javascript', 'kind': 'undefined', 'text': '', 'truncated': False,
                    'untrusted': True, 'left_page': True}
        raise
    problem = answer.get('exceptionDetails')
    if problem:
        said = str((problem.get('exception') or {}).get('description') or problem.get('text') or 'error').splitlines()[0]
        if not may_change and 'side-effect' in said:
            raise ScriptRefused('browser_script_would_change_page')
        raise ScriptRefused('browser_script_failed', said)
    value = (answer.get('result') or {}).get('value')
    if type(value) is not dict:
        raise ScriptRefused('browser_script_failed')
    text, length = value.get('text'), value.get('length')
    text = text[:MAX_RESULT_CHARS] if type(text) is str else ''
    units = len(text.encode('utf-16-le', 'surrogatepass')) // 2         # the page counts an emoji as two
    return {'observation': 'javascript', 'kind': plain(str(value.get('kind')))[:16], 'text': plain(text),
            'truncated': type(length) is int and length > units, 'untrusted': True}

"""contract.py: the words, the bounds and the refusals every desktop driver shares.

The actions fall into two classes, and the difference is what a person at the same
computer notices:

* a **background** action works on a named control through the accessibility interface
  of the system. It needs neither the pointer nor the front of the screen, so somebody
  can go on typing in another window meanwhile;
* a **foreground** action takes the front of the screen, the keyboard focus or the
  pointer. A step that does one says so (``"foreground": true``), and the approval
  card shows it. Without that word it is refused.

``launch`` is neither: a program that is started decides itself where it appears. Nor is a
**system** action: it changes the computer itself, so it names no window and no control.
"""

from __future__ import annotations

from agents.core.host_probe import REFUSAL_REASONS

OBSERVE_ACTIONS = frozenset({"observe", "read", "locate", "screenshot", "list_apps", "list_windows"})
#: The two that say what is open. They read titles, not controls.
DISCOVERY_ACTIONS = frozenset({"list_apps", "list_windows"})
#: The clicks that only a pointer can do: (button, presses).
POINTER_CLICKS = {"double_click": ("left", 2), "right_click": ("right", 1), "middle_click": ("middle", 1)}

# ``key`` is the one mutation with no named element, which is exactly why it is the most
# constrained: the chord must come from the allowlist in ``keys.py`` and a chord that
# closes, quits, hides or switches apps is refused by policy, since each of those makes
# every later step act on something the plan never observed.
#
# ``focus`` is a mutation even though nothing visibly happens: it changes where the next
# keystroke lands.
BACKGROUND_ACTIONS = frozenset({"click", "type", "set_value", "scroll"})
FOREGROUND_ACTIONS = frozenset({"key", "focus", "focus_app", "drag", *POINTER_CLICKS})
MUTATE_ACTIONS = BACKGROUND_ACTIONS | FOREGROUND_ACTIONS
SUPPORTED_ACTIONS = OBSERVE_ACTIONS | MUTATE_ACTIONS
#: Sound, brightness, media keys, the lock and the display. Only the Windows driver has them.
SYSTEM_ACTIONS = frozenset({"volume_set", "volume_mute", "brightness_set", "media_playpause", "media_next",
                            "media_prev", "lock_screen", "sleep_display"})

# Actions that act on the frontmost window rather than on a named element.
UNTARGETED_ACTIONS = frozenset({"key"})

# Scrolling is bounded in both directions. "Scroll to the bottom" of an infinite feed is
# a loop with a budget attached, so the amount is always a finite number of notches.
MAX_SCROLL_NOTCHES = 20
DEFAULT_SCROLL_NOTCHES = 3
SCROLL_DIRECTIONS = frozenset({"up", "down", "left", "right"})

# Bounds. An adapter that forgot to check would otherwise be the one place a screenshot
# or a paste could grow without limit.
MAX_ELEMENTS = 200
#: In one named window more controls are read: the search is already limited to it.
MAX_WINDOW_ELEMENTS = 1_000
MAX_WINDOWS = 64
MAX_NAME_CHARS = 200
MAX_TYPE_CHARS = 4_000
MAX_VALUE_CHARS = 512
MAX_SCREENSHOT_BYTES = 4 * 1024 * 1024

#: What a person or a model can do about a refusal, where the code alone does not say it.
#: Fixed sentences: a title or a name from the screen never enters one.
DETAILS = {
    "element_list_truncated": "More controls are in sight than Nerva reads at once. Name one window in the step; "
                              "list_windows shows what is open.",
    "element_ambiguous": "Two or more controls have this name. Name the window in the step, or make the choice yourself.",
    "window_not_found": "No open window has this title. list_windows shows what is open.",
    "window_ambiguous": "Two or more windows have this title. Use the whole `window` text that list_windows gives for the "
                        "one you mean.",
    "window_changed": "The window with this number shows another title now. Look again with list_windows and plan anew.",
    "window_closed": "The window that this plan worked in was closed. Look again and plan anew.",
    "window_not_in_front": "The system did not let this window come to the front, so nothing was pressed.",
    "element_covered": "Another window lies over that place, so the pointer was not used.",
    "element_off_screen": "The control is not in sight on the screen, so the pointer cannot reach it. Scroll to it first.",
    "element_not_editable": "This control does not take text.",
    "element_not_scrollable": "Neither this control nor what it is in has a scroll bar of its own to move.",
    "value_not_settable": "This control has no value that can be set.",
    "value_not_a_number": "This control takes a number.",
    "value_out_of_range": "The number is outside what this control takes.",
    "level_invalid": "A level is a whole number from 0 to 100.",
    "level_out_of_range": "A level is a whole number from 0 to 100.",
    "on_or_off_required": "Say true to switch the sound off and false to switch it on.",
    "no_sound_output": "Windows names no speaker or headphones to play on.",
    "sound_not_changed": "Windows took the request, but the sound is not what was asked for.",
    "brightness_unsupported": "Windows can set the brightness of a built-in screen only, and it found none that takes it. "
                              "Use the buttons of the screen.",
    "lock_refused": "Windows did not lock the screen.",
    "display_sleep_refused": "Windows did not take the request to switch the display off.",
    "focus_stolen": "The step was carried out, but its program came to the front of the screen by itself. The plan "
                    "stopped there. If that is all right, plan the rest with \"foreground\": true on the step.",
    "foreground_grant_required": "This action takes the front of the screen or the pointer. Add \"foreground\": true to "
                                 "the step; the approval card then shows it.",
    "interrupted": "Stopped while it was dragging: the pointer went back to where it began and the button was let go.",
    "no_answer_in_time": "The program did not answer. Whether the step took effect is not known, so look before you "
                         "plan the next one.",
    "human_control": "The owner has the desktop now. Ask again after it was handed back; a plan that was stopped is not "
                     "resumed.",
    "desktop_busy": "Another desktop plan is still running. Try again when it has ended.",
}


class DriverError(RuntimeError):
    """A bounded driver failure. ``reason`` is a public, enumerable code."""

    def __init__(self, reason: str) -> None:
        self.reason = str(reason or "driver_error")
        super().__init__(self.reason)


class DriverUnavailable(DriverError):
    """This host cannot offer the driver. ``reason`` is host-probe vocabulary.

    Raised at construction or first use, never mid-action: a driver that becomes
    unavailable half way through a click would leave the desktop in a state
    nothing recorded.
    """

    def __init__(self, reason: str) -> None:
        if reason not in REFUSAL_REASONS:
            raise ValueError(f"refusal outside the host-probe vocabulary: {reason!r}")
        super().__init__(reason)


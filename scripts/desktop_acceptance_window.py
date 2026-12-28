#!/usr/bin/env python3
"""The disposable window of desktop_acceptance.py on Linux (GTK 3) and macOS (AppKit).

    python scripts/desktop_acceptance_window.py TITLE LOGFILE

It has a button, a field, a slider and three places for the pointer, and writes what is done
to them into LOGFILE, one JSON object a line. It holds nothing else, so nothing is lost when
it is closed. Windows has the same window in desktop_acceptance_window.ps1.
"""
from __future__ import annotations

import json
import sys

BUTTONS = {1: "left", 2: "middle", 3: "right"}


def writer(path: str):
    log = open(path, "a", encoding="utf-8", newline="\n", buffering=1)      # noqa: SIM115 - open as long as the window

    def write(event: str, **more) -> None:
        log.write(json.dumps({"event": event, **more}) + "\n")

    return write


def gtk_window(title: str, write) -> None:
    import gi

    gi.require_version("Gdk", "3.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gdk, Gtk

    window, box = Gtk.Window(title=title), Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    window.add(box)
    save = Gtk.Button(label="Save")
    save.connect("clicked", lambda *_: write("clicked", name="Save"))
    field = Gtk.Entry()
    field.get_accessible().set_name("Title")
    field.connect("changed", lambda entry: write("text", value=entry.get_text()))
    slider = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
    slider.get_accessible().set_name("Volume")
    slider.connect("value-changed", lambda scale: write("value", value=int(scale.get_value())))
    lines = Gtk.ScrolledWindow(min_content_height=60)
    text = Gtk.Label(label="\n".join(f"Line {n}" for n in range(200)))
    text.get_accessible().set_name("Lines")
    lines.add(text)
    lines.get_vadjustment().connect("value-changed", lambda moved: write("scrolled", down=moved.get_value() > 0))
    places = {name: Gtk.Button(label=name) for name in ("Pad", "Card", "Tray")}

    def over(event) -> str:
        """The place that lies under the pointer when a button is let go."""
        for name, place in places.items():
            _, left, top = place.get_window().get_origin()
            area = place.get_allocation()
            x, y = event.x_root - left - area.x, event.y_root - top - area.y
            if 0 <= x < area.width and 0 <= y < area.height:
                return name
        return ""

    counts = {Gdk.EventType.BUTTON_PRESS: 1, Gdk.EventType._2BUTTON_PRESS: 2}
    for name, place in places.items():
        place.connect("button-press-event", lambda _w, event, name=name: write(
            "pressed", name=name, button=BUTTONS.get(event.button, ""), count=counts.get(event.type, 3)))
        place.connect("button-release-event", lambda _w, event, name=name: write(
            "released", name=name, on=over(event), button=BUTTONS.get(event.button, "")))
    window.connect("key-press-event", lambda _w, event: write("key", key=Gdk.keyval_name(event.keyval)))
    window.connect("destroy", lambda *_: Gtk.main_quit())
    for widget in (save, field, slider, lines, *places.values()):
        box.pack_start(widget, True, True, 0)
    window.set_default_size(360, 420)
    window.connect("map-event", lambda *_: write("ready"))
    window.show_all()
    Gtk.main()


def appkit_window(title: str, write) -> None:
    import AppKit
    import objc
    from PyObjCTools import AppHelper

    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyRegular)
    places = {}

    class Place(AppKit.NSButton):
        def acceptsFirstMouse_(self, _event):
            return True

        @objc.python_method
        def told(self, event, what, button):
            at = self.window().contentView().convertPoint_fromView_(event.locationInWindow(), None)
            on = next((name for name, place in places.items() if AppKit.NSPointInRect(at, place.frame())), "")
            write(what, name=str(self.title()), on=on, button=button, count=int(event.clickCount()))

        def mouseDown_(self, event):
            self.told(event, "pressed", "left")

        def mouseUp_(self, event):
            self.told(event, "released", "left")

        def rightMouseDown_(self, event):
            self.told(event, "pressed", "right")

        def otherMouseDown_(self, event):
            self.told(event, "pressed", "middle")

    class Told(AppKit.NSObject):
        def saved_(self, _sender):
            write("clicked", name="Save")

        def slid_(self, sender):
            write("value", value=int(sender.intValue()))

        def windowWillClose_(self, _note):
            AppHelper.stopEventLoop()

    told = Told.alloc().init()
    style = AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable
    window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        ((200, 200), (360, 420)), style, AppKit.NSBackingStoreBuffered, False)
    window.setTitle_(title)
    window.setDelegate_(told)
    view = window.contentView()
    rows = iter(range(370, 0, -50))

    def put(kind, name):
        widget = kind.alloc().initWithFrame_(((20, next(rows)), (320, 32)))
        widget.setAccessibilityLabel_(name)
        view.addSubview_(widget)
        return widget

    save = put(AppKit.NSButton, "Save")
    save.setTitle_("Save")
    save.setTarget_(told)
    save.setAction_("saved:")
    field = put(AppKit.NSTextField, "Title")
    slider = put(AppKit.NSSlider, "Volume")
    slider.setMinValue_(0)
    slider.setMaxValue_(100)
    slider.setTarget_(told)
    slider.setAction_("slid:")
    for name in ("Pad", "Card", "Tray"):
        places[name] = put(Place, name)
        places[name].setTitle_(name)
    lines = put(AppKit.NSScrollView, "")
    lines.setHasVerticalScroller_(True)
    text = AppKit.NSTextView.alloc().initWithFrame_(((0, 0), (300, 60)))
    text.setString_("\n".join(f"Line {n}" for n in range(200)))
    text.setAccessibilityLabel_("Lines")
    text.setEditable_(False)
    lines.setDocumentView_(text)
    seen = {"text": "", "value": 0, "top": float(lines.contentView().bounds().origin.y)}

    def look(_timer):
        # A value that is set from outside raises no event of the control's own.
        if str(field.stringValue()) != seen["text"]:
            seen["text"] = str(field.stringValue())
            write("text", value=seen["text"])
        if int(slider.intValue()) != seen["value"]:
            seen["value"] = int(slider.intValue())
            write("value", value=seen["value"])
        top = float(lines.contentView().bounds().origin.y)
        if top != seen["top"]:
            seen["top"] = top
            write("scrolled", down=True)

    def key(event):
        named = {AppKit.NSF5FunctionKey: "F5"}
        text = str(event.charactersIgnoringModifiers() or "")
        write("key", key=named.get(ord(text[0]), text) if text else "")
        return event

    AppKit.NSTimer.scheduledTimerWithTimeInterval_repeats_block_(0.1, True, look)
    AppKit.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(AppKit.NSEventMaskKeyDown, key)
    window.makeKeyAndOrderFront_(None)
    app.activateIgnoringOtherApps_(True)
    write("ready")
    AppHelper.runEventLoop()


if __name__ == "__main__":
    (appkit_window if sys.platform == "darwin" else gtk_window)(sys.argv[1], writer(sys.argv[2]))

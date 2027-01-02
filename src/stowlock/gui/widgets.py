"""Small widgets that exist in newer libadwaita but not in Ubuntu 22.04's."""
import math
import os
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GdkPixbuf, GLib, Gtk, Pango  # noqa: E402

from ..system import WINDOWS, clean  # noqa: E402

THEMES = {"system": ("Follow system", Adw.ColorScheme.DEFAULT),
          "light": ("Light", Adw.ColorScheme.FORCE_LIGHT),
          "dark": ("Dark", Adw.ColorScheme.FORCE_DARK)}


# The blues of the logo instead of the desktop's accent, for light and dark:
# (background, text, ends of a button's gradient, ends of the window's gradient)
ACCENTS = {False: ("#2b4796", "#27438c", ("#3557ab", "#1f3478"), ("#e6ecf9", "#fafbfd")),
           True: ("#4565bd", "#a9bdf5", ("#4b6cc6", "#33509f"), ("#1a2242", "#17181d"))}
LOOKS = """
button.suggested-action {{ background-image: linear-gradient(160deg, {top}, {bottom}); }}
progressbar > trough > progress {{ background-image: linear-gradient(90deg, {bottom}, {top}); }}
progressbar > text {{ color: @window_fg_color; opacity: 1; }}
window.stowlock {{ background-image: linear-gradient(180deg, {above}, {below} 55%); }}
window.message {{ background-image: linear-gradient(170deg, mix({above}, {top}, {lift}), {above}); }}
button, row.activatable {{ transition: background-color 180ms cubic-bezier(0.2, 0, 0, 1), box-shadow 180ms; }}
@keyframes rise {{ from {{ opacity: 0; transform: translateY(10px); }} to {{ opacity: 1; transform: none; }} }}
.strip {{ border-top: 1px solid alpha(currentColor, 0.12); background-color: alpha(currentColor, 0.04); }}
.rise {{ animation: rise 260ms cubic-bezier(0.2, 0, 0, 1); }}
"""
# On Windows GTK draws with the processor. Soft shadows, and colours that run at an angle across the
# whole window, take so long there that a maximized window could not follow the screen.
if WINDOWS:
    LOOKS += ".boxed-list, .card {{ box-shadow: 0 0 0 1px alpha(black, 0.07); }}\n"
SWITCH = 260  # milliseconds for moving between pages
_css = Gtk.CssProvider()


def _paint(style, *_):
    background, text, (top, bottom), (above, below) = ACCENTS[style.get_dark()]
    colors = {"accent-bg-color": background, "accent-fg-color": "#ffffff", "accent-color": text}
    css = "".join(f"@define-color {name.replace('-', '_')} {value};\n" for name, value in colors.items())
    if Gtk.get_minor_version() >= 16:  # newer releases read variables instead
        css += ":root {" + "".join(f"--{name}: {value};" for name, value in colors.items()) + "}"
    css += LOOKS.format(lift=0.3 if style.get_dark() else 0, top=top, bottom=bottom, above=above, below=below)
    _css.load_from_data(css.encode())


def apply_theme(name):
    style = Adw.StyleManager.get_default()
    if not getattr(apply_theme, "ready", False):
        apply_theme.ready = True
        # Above the user's level, where Ubuntu puts its own accent colour.
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), _css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_USER + 1)
        style.connect("notify::dark", _paint)
    style.set_color_scheme(THEMES.get(name, THEMES["system"])[1])
    _paint(style)


def _picture(name):
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), name)


def logo(size):
    return Gtk.Image(file=_picture("logo.png"), pixel_size=size, accessible_role=Gtk.AccessibleRole.PRESENTATION)


def animate_windows():
    """Minimizing and maximizing, which GTK does without any animation on Windows."""
    if WINDOWS:
        try:
            from ..windows import frame
            frame.animate(lambda run: GLib.timeout_add(0, lambda: run() and False))
        except Exception as error:  # the window matters more than how it moves
            print(f"no animations: {error}", file=sys.stderr)


def moving():
    """False when the person asked their computer for fewer animations."""
    return Gtk.Settings.get_default().get_property("gtk-enable-animations")


class Loader(Gtk.Overlay):
    """The logo, drawing its own line again and again while something is going on."""
    FRAMES, SIDE, COLUMNS = 40, 192, 8
    DRAW, REST, FADE = 1100, 500, 300  # milliseconds
    frames = []

    def __init__(self, size=72):
        super().__init__(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        name_for_screen_readers(self, "Working")
        if not self.frames:
            sheet = GdkPixbuf.Pixbuf.new_from_file(_picture("logo-line.png"))
            self.frames += [Gdk.Texture.new_for_pixbuf(sheet.new_subpixbuf(
                n % self.COLUMNS * self.SIDE, n // self.COLUMNS * self.SIDE, self.SIDE, self.SIDE))
                for n in range(self.FRAMES)]
        self.tile = Gtk.Image(file=_picture("logo-tile.png"), pixel_size=size)
        self.line = Gtk.Image.new_from_paintable(self.frames[-1])
        self.line.set_pixel_size(size)
        self.set_child(self.tile)
        self.add_overlay(self.line)
        self.began = None
        self.ticking = self.add_tick_callback(self._tick) if moving() else None
        if not self.ticking:
            self.stop()

    def _tick(self, _, clock):
        now = clock.get_frame_time() / 1000
        self.began = self.began or now
        at = (now - self.began) % (self.DRAW + self.REST + self.FADE)
        frame = self.frames[min(self.FRAMES - 1, int(at / self.DRAW * self.FRAMES))]
        if self.line.get_paintable() is not frame:
            self.line.set_from_paintable(frame)
        self.line.set_opacity(min(1, max(0, (self.DRAW + self.REST + self.FADE - at) / self.FADE)))
        return True

    def stop(self):
        """Rest as the finished logo."""
        if self.ticking:
            self.remove_tick_callback(self.ticking)
        self.ticking = None
        self.tile.set_from_file(_picture("logo.png"))
        self.line.set_visible(False)


def loading(text, size=64):
    """The moving logo with a line of text, in the place where something will appear."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=18, margin_bottom=18,
                  css_classes=["rise"])
    box.append(Loader(size))
    box.append(Gtk.Label(label=clean(text), wrap=True, css_classes=["dim-label"]))
    return box


class Glide:
    """Lets a page glide to where the mouse wheel sends it. GTK itself jumps there in one step."""
    PACE = 0.06  # seconds in which it covers most of the way that is left

    def __init__(self, view):
        self.place, self.goal, self.at, self.time = view.get_vadjustment(), None, 0, 0
        wheel = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL)
        wheel.connect("scroll", self._turn)
        view.get_child().add_controller(wheel)  # asked before the view itself, and after a row that uses the wheel

    def _turn(self, wheel, _, steps):
        other = Gdk.ModifierType.SHIFT_MASK | Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK
        if wheel.get_unit() != Gdk.ScrollUnit.WHEEL or wheel.get_current_event_state() & other or not moving():
            return False  # a touchpad glides already
        place, resting = self.place, self.goal is None
        goal = (place.get_value() if resting else self.goal) + steps * place.get_page_size() ** (2 / 3)
        goal = max(place.get_lower(), min(goal, place.get_upper() - place.get_page_size()))
        if resting and goal == place.get_value():
            return False
        if resting:
            self.at, self.time = place.get_value(), 0
            wheel.get_widget().add_tick_callback(self._tick)
        self.goal = goal
        return True

    def _tick(self, _, clock):
        now, before = clock.get_frame_time() / 1e6, self.place.get_value()
        passed, self.time = min(now - self.time, 0.05) if self.time else 1 / 60, now
        left = self.goal - before
        if before == self.at:  # otherwise something else moved it, such as the scroll bar
            self.place.set_value(self.goal if abs(left) < 0.5 else before + left * (1 - math.exp(-passed / self.PACE)))
            self.at = self.place.get_value()
            if self.at not in (before, self.goal):
                return True
        self.goal = None
        return False


NO_HYPHENS = Pango.AttrList.from_string("0 -1 insert-hyphens false")  # they would look like a part of a name


class Smooth:
    """Moves a progress bar to each new value instead of jumping there."""

    def __init__(self, bar):
        self.bar, self.goal = bar, None
        self.move = Adw.TimedAnimation.new(bar, 0, 0, 450, Adw.CallbackAnimationTarget.new(bar.set_fraction))

    def to(self, share):
        if share != self.goal:
            self.goal = share
            self.move.pause()
            self.move.set_value_from(self.bar.get_fraction())
            self.move.set_value_to(share)
            self.move.play()

    def stop(self):
        self.goal = None
        self.move.pause()


def later(milliseconds, run):
    """After a transition: run once, a moment later than it ends."""
    GLib.timeout_add(milliseconds + 60, lambda: run() and False)


def name_for_screen_readers(widget, text):
    widget.update_property([Gtk.AccessibleProperty.LABEL], [clean(text)])


def _dress(item, title, subtitle):
    # Rows read their text as markup, so file names must be escaped.
    item.set_title(GLib.markup_escape_text(clean(title)))
    item.set_subtitle(GLib.markup_escape_text(clean(subtitle)))


def row(title, subtitle="", icon=None):
    item = Adw.ActionRow()
    _dress(item, title, subtitle)
    if icon:
        item.add_prefix(Gtk.Image(icon_name=icon))
    return item


def button(label=None, icon=None, tip=None, run=None, style=None):
    item = Gtk.Button(valign=Gtk.Align.CENTER)
    if icon:
        item.set_icon_name(icon)
    if label:
        item.set_label(label)
    if tip:
        item.set_tooltip_text(tip)
        name_for_screen_readers(item, tip)
    if style:
        item.add_css_class(style)
    if run:
        item.connect("clicked", lambda _: run())
    return item


class EntryRow(Adw.ActionRow):
    def __init__(self, title, text=""):
        super().__init__()
        _dress(self, title, "")
        self.entry = Gtk.Entry(text=text, valign=Gtk.Align.CENTER, hexpand=True, width_chars=22)
        name_for_screen_readers(self.entry, title)
        self.add_suffix(self.entry)
        self.set_activatable_widget(self.entry)

    def get_text(self):
        return self.entry.get_text()

    def on_change(self, run):
        self.entry.connect("changed", lambda _: run())


class SwitchRow(Adw.ActionRow):
    def __init__(self, title, subtitle="", active=False):
        super().__init__()
        _dress(self, title, subtitle)
        self.switch = Gtk.Switch(active=active, valign=Gtk.Align.CENTER)
        name_for_screen_readers(self.switch, title)
        self.add_suffix(self.switch)
        self.set_activatable_widget(self.switch)

    def get_active(self):
        return self.switch.get_active()

    def on_change(self, run):
        self.switch.connect("notify::active", lambda s, _: run(s.get_active()))


class NumberRow(Adw.ActionRow):
    def __init__(self, title, subtitle, value, top):
        super().__init__()
        _dress(self, title, subtitle)
        self.number = Gtk.SpinButton.new_with_range(0, top, 1)
        self.number.set_valign(Gtk.Align.CENTER)
        self.number.set_value(value)
        name_for_screen_readers(self.number, title)
        self.add_suffix(self.number)

    def get_value(self):
        return self.number.get_value()


def ask(parent, title, text, action=None, run=None, danger=False, extra=None, check=None):
    """A message with OK, or a question with Cancel and an action button.

    check() may return what is wrong with the typed text. The question then stays open and shows it.
    """
    dialog = Gtk.Window(transient_for=parent, modal=True, resizable=False, title=clean(title))
    dialog.set_titlebar(Gtk.Box(visible=False))
    dialog.add_css_class("message")
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=24,
                  margin_bottom=24, margin_start=24, margin_end=24, css_classes=["rise"])
    for words, style in filter(all, ((title, "title-3"), (text, "body"))):
        label = Gtk.Label(label=clean(words), wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=44,
                          selectable=style == "body", justify=Gtk.Justification.CENTER, focusable=False)
        label.set_attributes(NO_HYPHENS)
        label.add_css_class(style)
        if style == "body" and sum(1 + len(line) // 44 for line in words.splitlines()) > 16:  # the buttons must stay on the screen
            label = Gtk.ScrolledWindow(child=label, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                       propagate_natural_width=True, min_content_height=340)
        box.append(label)
    if extra:
        box.append(extra)

    wrong = Gtk.Label(wrap=True, max_width_chars=44, justify=Gtk.Justification.CENTER, visible=False,
                      css_classes=["error"], accessible_role=Gtk.AccessibleRole.ALERT)
    box.append(wrong)

    def go():
        problem = check() if check else ""
        wrong.set_label(clean(problem))
        wrong.set_visible(bool(problem))
        if not problem:
            dialog.close()
            run()
    buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER, homogeneous=True)
    buttons.append(button("Cancel" if action else "OK", run=dialog.close))
    if action:
        main = button(action, style="destructive-action" if danger else "suggested-action", run=go)
        buttons.append(main)
        if not danger:
            dialog.set_default_widget(main)
    box.append(buttons)
    dialog.set_child(box)
    keys = Gtk.EventControllerKey()
    keys.connect("key-pressed", lambda _, key, *__: key == Gdk.KEY_Escape and (dialog.close() or True))
    dialog.add_controller(keys)
    dialog.present()
    dialog.set_focus(None)  # GTK may have chosen the first field already, and would go on to the next
    (extra or dialog.get_default_widget() or buttons).child_focus(Gtk.DirectionType.TAB_FORWARD)  # ready for typing, or Enter
    return dialog


def busy(parent, text):
    """A message that stays until its destroy() is called, with the moving logo."""
    dialog = Gtk.Window(transient_for=parent, modal=True, resizable=False, deletable=False, title="StowLock")
    dialog.set_titlebar(Gtk.Box(visible=False))
    dialog.add_css_class("message")
    box = loading(text, 88)
    for side in ("top", "bottom", "start", "end"):
        box.set_property(f"margin-{side}", 30)
    dialog.set_child(box)
    dialog.connect("close-request", lambda _: True)
    dialog.present()
    return dialog


def choose_folder(parent, title, run):
    picker = Gtk.FileChooserNative.new(title, parent, Gtk.FileChooserAction.SELECT_FOLDER,
                                       "Choose", "Cancel")

    def answered(dialog, response):
        folder = dialog.get_file() if response == Gtk.ResponseType.ACCEPT else None
        parent.picker = None
        if folder and folder.get_path():
            run(folder.get_path())
    picker.connect("response", answered)
    parent.picker = picker  # GTK does not keep native dialogs alive by itself
    picker.show()

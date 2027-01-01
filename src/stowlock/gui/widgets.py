"""Small widgets that exist in newer libadwaita but not in Ubuntu 22.04's."""
import os

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402


THEMES = {"system": ("Follow system", Adw.ColorScheme.DEFAULT),
          "light": ("Light", Adw.ColorScheme.FORCE_LIGHT),
          "dark": ("Dark", Adw.ColorScheme.FORCE_DARK)}


def apply_theme(name):
    Adw.StyleManager.get_default().set_color_scheme(THEMES.get(name, THEMES["system"])[1])


def logo(size):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logo.png")
    return Gtk.Image(file=path, pixel_size=size, accessible_role=Gtk.AccessibleRole.PRESENTATION)


def clean(text):
    """File names can hold bytes that are not text; GTK only accepts valid text."""
    return str(text).encode(errors="replace").decode().replace("\0", "")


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


def ask(parent, title, text, action=None, run=None, danger=False, extra=None):
    """A message with OK, or a question with Cancel and an action button."""
    dialog = Gtk.Window(transient_for=parent, modal=True, resizable=False, title=clean(title))
    dialog.set_titlebar(Gtk.Box(visible=False))
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=24,
                  margin_bottom=24, margin_start=24, margin_end=24)
    for words, style in ((title, "title-3"), (text, None)):
        label = Gtk.Label(label=clean(words), wrap=True, max_width_chars=44, selectable=not style,
                          justify=Gtk.Justification.CENTER, focusable=False)
        if style:
            label.add_css_class(style)
        box.append(label)
    if extra:
        box.append(extra)

    def go():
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

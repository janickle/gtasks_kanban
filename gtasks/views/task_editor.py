"""Adaptive native editor for the task fields exposed by Google Tasks."""
from datetime import date, timedelta
from collections.abc import Callable

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gio, GLib, Gtk

from gtasks.i18n import _
from gtasks.models.task import Task
from gtasks.views.spellcheck import attach_entry_spellcheck, create_details_view


def create_task_editor(
    task: Task, on_save: Callable, settings: Gio.Settings | None = None,
    *, autosave=False, extra=None,
) -> Adw.Dialog:
    dialog = Adw.Dialog(title=_("Edit Task"), content_width=440, content_height=550)
    toolbar = Adw.ToolbarView()
    header = Adw.HeaderBar(show_start_title_buttons=False, show_end_title_buttons=False)
    cancel = Gtk.Button(label=_("Close") if autosave else _("Cancel"))
    cancel.connect("clicked", lambda _button: dialog.close())
    header.pack_start(cancel)
    save = Gtk.Button(label=_("Save"))
    save.add_css_class("suggested-action")
    header.pack_end(save)
    toolbar.add_top_bar(header)

    body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
    for side in ("top", "bottom", "start", "end"):
        getattr(body, f"set_margin_{side}")(18)
    group = Adw.PreferencesGroup()
    title = Adw.EntryRow(title=_("Title"), text=task.title)
    attach_entry_spellcheck(title, settings)
    group.add(title)
    body.append(group)

    details_group = Adw.PreferencesGroup(
        title=_("Details"), description=_("Right-click to see suggestions and choose a language.")
    )
    notes = create_details_view(task.notes, settings)
    notes.set_sensitive(not task.assigned)
    if task.assigned:
        details_group.set_description(_("The details of this task are managed by Google."))
    notes_scroll = Gtk.ScrolledWindow(min_content_height=100)
    notes_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    notes_scroll.add_css_class("card")
    notes_scroll.set_child(notes)
    notes.update_property([Gtk.AccessibleProperty.LABEL], [_("Task Details")])
    details_group.add(notes_scroll)
    body.append(details_group)

    date_group = Adw.PreferencesGroup(title=_("Date"), description=_("The day scheduled for this task."))
    enabled = Adw.SwitchRow(title=_("Set a Date"), active=task.due is not None)
    date_group.add(enabled)
    calendar = Gtk.Calendar()
    calendar.set_show_day_names(True)
    if task.due:
        calendar.select_day(GLib.DateTime.new_from_iso8601(task.due + "T12:00:00Z", None))
    popover = Gtk.Popover()
    popover.set_child(calendar)
    date_button = Gtk.MenuButton(popover=popover, hexpand=True)
    date_button.set_sensitive(enabled.get_active())

    def update_date(*_args):
        date_button.set_label(calendar.get_date().format("%x"))

    calendar.connect("day-selected", update_date)
    update_date()
    enabled.connect("notify::active", lambda *_: date_button.set_sensitive(enabled.get_active()))
    dates = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    dates.set_margin_top(8)
    dates.append(date_button)
    for label, offset in ((_("Today"), 0), (_("Tomorrow"), 1)):
        button = Gtk.Button(label=label)
        def choose(_button, days=offset):
            day = date.today() + timedelta(days=days)
            calendar.select_day(GLib.DateTime.new_from_iso8601(day.isoformat() + "T12:00:00Z", None))
            enabled.set_active(True)
        button.connect("clicked", choose)
        dates.append(button)
    date_group.add(dates)
    body.append(date_group)

    error_label = Gtk.Label(wrap=True, xalign=0, visible=False)
    error_label.add_css_class("error")
    body.append(error_label)
    scroll = Gtk.ScrolledWindow(vexpand=True)
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroll.set_child(body)
    toolbar.set_content(scroll)
    dialog.set_child(toolbar)

    timer = None
    busy = False
    closing = False

    def fields():
        buffer = notes.get_buffer()
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)
        due = calendar.get_date().format("%Y-%m-%d") if enabled.get_active() else None
        return title.get_text(), None if task.assigned else text, due

    saved = fields()

    def validate(*_args):
        save.set_sensitive(bool(title.get_text().strip()))
    title.connect("changed", validate)
    validate()

    def submit(_button=None, after=None):
        nonlocal busy, timer
        if timer is not None:
            GLib.source_remove(timer)
            timer = None
        current = fields()
        if busy:
            return
        if autosave and current == saved:
            if after is not None:
                after()
            elif closing or _button is not None:
                dialog.force_close()
            return
        if not current[0].strip():
            error_label.set_label(_("The title must contain between 1 and 1024 characters."))
            error_label.set_visible(True)
            return
        busy = True
        toolbar.set_sensitive(False)
        dialog.set_can_close(False)

        def succeeded(_result):
            nonlocal saved, busy
            saved = current
            busy = False
            if after is not None:
                after()
            elif not autosave or closing or _button is not None:
                dialog.force_close()
            else:
                toolbar.set_sensitive(True)
                error_label.set_visible(False)

        def failed(error):
            nonlocal busy, closing
            busy = False
            closing = False
            dialog.set_can_close(not autosave)
            toolbar.set_sensitive(True)
            error_label.set_label(str(error) if isinstance(error, (ValueError, RuntimeError))
                                  else _("The task could not be saved. Try again."))
            error_label.set_visible(True)

        on_save(*current, succeeded, failed)

    def changed(*_args):
        nonlocal timer
        if timer is not None:
            GLib.source_remove(timer)

        def timed():
            nonlocal timer
            timer = None
            submit()
            return GLib.SOURCE_REMOVE

        timer = GLib.timeout_add(500, timed)

    if autosave:
        dialog.set_can_close(False)
        for widget, signal in ((title, "changed"), (notes.get_buffer(), "changed"),
                               (calendar, "day-selected"), (enabled, "notify::active")):
            widget.connect(signal, changed)

        def close_requested(*_args):
            nonlocal closing
            closing = True
            submit()

        def closed(*_args):
            nonlocal timer
            if timer is not None:
                GLib.source_remove(timer)
                timer = None

        dialog.connect("close-attempt", close_requested)
        dialog.connect("closed", closed)

    if extra is not None:
        extra(body, dialog, lambda after: submit(after=after))
    save.connect("clicked", submit)
    return dialog


def create_board_task_editor(window, task_list, task, save, settings):
    controller = window._controller

    def extra(body, dialog, after_save):
        destinations = [item for item in controller.get_lists() if item.source == task_list.source]
        group = Adw.PreferencesGroup(title=_("List"))
        choice = Adw.ComboRow(
            title=_("Move Task"),
            model=Gtk.StringList.new([item.name for item in destinations]),
            selected=destinations.index(task_list),
            sensitive=not task.assigned and len(destinations) > 1,
        )

        def move_selected(widget, _property):
            destination = destinations[widget.get_selected()]
            if destination != task_list:
                def move():
                    dialog.force_close()
                    window.board_move(task_list, task, destination)

                after_save(move)

        choice.connect("notify::selected", move_selected)
        group.add(choice)
        body.append(group)

        subtasks = Adw.PreferencesGroup(title=_("Subtasks"))
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)

        def redraw(_result=None):
            window._refresh_changed_list(task_list)
            while child := rows.get_first_child():
                rows.remove(child)
            for child in controller.cached_tasks(task_list) or []:
                if child.parent != task.id:
                    continue
                row = Gtk.Box(spacing=6)
                box = Gtk.CheckButton(active=child.completed)
                box.update_property([Gtk.AccessibleProperty.LABEL], [child.title])

                def toggle(button, item=child):
                    def rollback():
                        redraw()
                    window._request(
                        lambda success, error: controller.set_completed_async(
                            task_list, item.id, button.get_active(), success, error
                        ), redraw, _("Updating task…"), on_error=rollback,
                    )

                box.connect("toggled", toggle)
                row.append(box)
                label = Gtk.Label(label=child.title, wrap=True, xalign=0, hexpand=True)
                row.append(label)
                remove = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text=_("Delete"))

                def remove_child(_button, item=child):
                    window._request(
                        lambda success, error: controller.delete_task_async(
                            task_list, item.id, success, error
                        ), redraw, _("Deleting task…"),
                    )

                remove.connect("clicked", remove_child)
                row.append(remove)
                rows.append(row)

        entry = Gtk.Entry(placeholder_text=_("Subtask Title"), max_length=1024, sensitive=not task.assigned)
        attach_entry_spellcheck(entry, settings)

        def add(widget):
            name = widget.get_text().strip()
            if name:
                def added(item):
                    widget.set_text("")
                    redraw(item)
                window._request(
                    lambda success, error: controller.create_subtask_async(
                        task_list, task.id, name, success, error
                    ), added, _("Creating subtask…"),
                )

        entry.connect("activate", add)
        subtasks.add(rows)
        subtasks.add(entry)
        body.append(subtasks)
        redraw()
        delete = Gtk.Button(label=_("Delete Task"))
        delete.add_css_class("destructive-action")

        def delete_clicked(_button):
            dialog.force_close()
            window._task_action(task, "delete", task_list)

        delete.connect("clicked", delete_clicked)
        body.append(delete)

    return create_task_editor(task, save, settings, autosave=True, extra=extra)

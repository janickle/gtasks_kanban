from dataclasses import replace
from uuid import uuid4

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib, Gtk

from gtasks.i18n import _
from gtasks.controllers.task_controller import TaskController
from gtasks.models.task import Task
from gtasks.models.task_list import TaskList
from gtasks.views.board import Board, PAGE_SIZE, key_for
from gtasks.views.list_sidebar import ListSidebar
from gtasks.views.task_panel import TaskPanel
from gtasks.views.task_editor import create_task_editor
from gtasks.views.spellcheck import attach_entry_spellcheck


class MainWindow(Adw.ApplicationWindow):
    """Composes the sidebar and task panel, connecting them to the controller."""

    def __init__(
        self,
        application: Adw.Application,
        controller: TaskController,
        settings: Gio.Settings,
    ) -> None:
        super().__init__(application=application, title="GTasks")
        self._controller = controller
        self._settings = settings
        self._sync_timer: int | None = None
        self._restore_pending = settings.get_boolean("restore-last-list")
        self._interval_handler = settings.connect(
            "changed::sync-interval", self._on_interval_changed
        )
        self._completed_handler = settings.connect(
            "changed::show-completed", lambda *_: self._refresh_tasks()
        )
        self._closed = False
        self._accounts_generation = 0
        self._auto_sync_run = False
        self._refreshing = False
        self._sync_sources = set()
        self._sync_failed = False
        self._refresh_on_finish = False
        self._optimistic = {}
        self._moving = {}
        self._ordering = {}
        self._pending_deletes = {}
        self._board_interval_handler = settings.connect(
            "changed::board-sync-interval", self._on_interval_changed
        )
        self.set_default_size(900, 560)
        self.connect("close-request", self._on_close)
        close_action = Gio.SimpleAction.new("close", None)
        close_action.connect("activate", self._close_current)
        self.add_action(close_action)
        refresh_action = Gio.SimpleAction.new("refresh", None)
        refresh_action.connect("activate", lambda *_: self._refresh_google(force=True))
        self.add_action(refresh_action)
        toggle = Gio.SimpleAction.new("toggle-board", None)
        toggle.connect("activate", self._toggle_board)
        self.add_action(toggle)
        self.connect("notify::is-active", self._focus_sync)

        # Breakpoints require an explicit minimum size; support phone-sized widths.
        self.set_size_request(360, 294)
        sidebar_toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()

        main_menu = Gio.Menu()
        main_menu.append(_("Preferences"), "app.preferences")
        main_menu.append(_("Keyboard Shortcuts"), "app.shortcuts")
        main_menu.append(_("About GTasks"), "app.about")
        main_menu.append(_("Quit"), "app.quit")
        menu_button = Gtk.MenuButton(icon_name="open-menu-symbolic")
        menu_button.set_tooltip_text(_("Main Menu (F10)"))
        menu_button.set_primary(True)
        menu_button.set_menu_model(main_menu)
        header.pack_start(menu_button)
        refresh_button = Gtk.Button(icon_name="view-refresh-symbolic")
        refresh_button.set_tooltip_text(_("Refresh Lists and Tasks"))
        refresh_button.set_action_name("win.refresh")
        header.pack_end(refresh_button)
        board_button = Gtk.Button(label=_("Board View"))
        board_button.set_action_name("win.toggle-board")
        header.pack_end(board_button)
        sidebar_toolbar.add_top_bar(header)

        self._sidebar = ListSidebar(
            on_create_list=self._show_create_list_dialog,
            on_select_list=self._select_list,
            on_edit_list=self._show_edit_list_dialog,
            on_delete_list=self._show_delete_list_dialog,
        )
        self._task_panel = TaskPanel(
            on_add_task=self._add_task,
            on_toggle_task=self._toggle_task,
            on_task_action=self._task_action,
            settings=self._settings,
        )

        sidebar_toolbar.set_content(self._sidebar)
        sidebar_page = Adw.NavigationPage.new(sidebar_toolbar, _("Lists"))
        sidebar_page.add_css_class("sidebar")

        content_toolbar = Adw.ToolbarView()
        content_header = Adw.HeaderBar()
        self._content_title = Adw.WindowTitle(title="GTasks")
        content_header.set_title_widget(self._content_title)
        board_button = Gtk.Button(icon_name="view-grid-symbolic", tooltip_text=_("Board View"))
        board_button.set_action_name("win.toggle-board")
        content_header.pack_end(board_button)
        content_toolbar.add_top_bar(content_header)
        clamp = Adw.Clamp(maximum_size=720, tightening_threshold=480)
        clamp.set_child(self._task_panel)
        content_toolbar.set_content(clamp)
        self._content_page = Adw.NavigationPage.new(content_toolbar, _("Tasks"))

        self._split_view = Adw.NavigationSplitView(
            min_sidebar_width=260, max_sidebar_width=320,
            sidebar_width_fraction=0.3,
        )
        self._split_view.set_sidebar(sidebar_page)
        self._split_view.set_content(self._content_page)
        breakpoint = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 660sp"))
        breakpoint.add_setter(self._split_view, "collapsed", True)
        self.add_breakpoint(breakpoint)

        self._toast_overlay = Adw.ToastOverlay()
        self._board = Board(self, settings)
        self._views = Gtk.Stack(hhomogeneous=False, vhomogeneous=False)
        self._views.add_named(self._split_view, "list")
        self._views.add_named(self._board, "board")
        self._views.set_visible_child_name("board" if settings.get_boolean("board-view") else "list")
        self._toast_overlay.set_child(self._views)
        self.set_content(self._toast_overlay)

        self._refresh_lists()
        self._refresh_google()
        self._configure_auto_sync()

    def _close_current(self, _action, _parameter) -> None:
        dialog = self.get_visible_dialog()
        if dialog is not None:
            dialog.close()
        else:
            self.close()

    def _on_close(self, _window: Adw.ApplicationWindow) -> bool:
        if self._closed:
            return False
        self._closed = True
        if self._sync_timer is not None:
            GLib.source_remove(self._sync_timer)
            self._sync_timer = None
        self._settings.disconnect(self._interval_handler)
        self._settings.disconnect(self._completed_handler)
        self._settings.disconnect(self._board_interval_handler)
        for timer in self._pending_deletes.values():
            GLib.source_remove(timer)
        self._pending_deletes.clear()
        self._controller.close()
        return False

    def _on_interval_changed(self, _settings: Gio.Settings, _key: str) -> None:
        self._configure_auto_sync()

    def _configure_auto_sync(self) -> None:
        if self._sync_timer is not None:
            GLib.source_remove(self._sync_timer)
            self._sync_timer = None
        interval = (
            self._settings.get_int("board-sync-interval") if self._views.get_visible_child_name() == "board"
            else self._settings.get_int("sync-interval") * 60
        )
        if interval > 0:
            self._sync_timer = GLib.timeout_add_seconds(
                interval, self._periodic_sync
            )

    def _periodic_sync(self) -> bool:
        if self._closed:
            return GLib.SOURCE_REMOVE
        self._auto_sync_run = True
        self._refresh_google()
        return GLib.SOURCE_CONTINUE

    def _try_restore_selection(self) -> None:
        if not self._restore_pending:
            return
        source = self._settings.get_string("last-source")
        list_id = self._settings.get_string("last-list-id")
        if not source or not list_id:
            self._restore_pending = False
            return
        if any(
            item.source == source and item.id == list_id
            for item in self._controller.get_lists()
        ):
            self._controller.select_list(list_id, source)
            self._split_view.set_show_content(True)
            self._restore_pending = False

    def _remember_selection(self) -> None:
        selected = self._controller.selected_list
        if selected is None:
            return
        self._restore_pending = False
        self._settings.set_string("last-source", selected.source)
        self._settings.set_string("last-list-id", selected.id)

    def _request(self, submit, callback, message: str, on_error=None) -> None:
        if self._closed:
            return
        self._sidebar.set_status(message)

        def succeeded(result) -> None:
            if not self._closed:
                self._sidebar.set_status("")
                callback(result)

        def failed(error: Exception) -> None:
            if self._closed:
                return
            if on_error is not None:
                on_error()
            if isinstance(error, KeyError):
                self._show_error(_("The list or task is no longer available."))
            elif isinstance(error, (ValueError, RuntimeError)):
                self._show_error(str(error))
            else:
                self._show_error(_("The operation could not be completed."))

        submit(succeeded, failed)

    def _show_error(self, message: str) -> None:
        self._sidebar.set_status(message)
        self._toast_overlay.add_toast(Adw.Toast.new(message))

    def _refresh_google(
        self, _button: Gtk.Button | None = None, *, force: bool = False
    ) -> None:
        if self._closed or self._refreshing or self._sync_sources:
            return
        self._refreshing = True
        self._sync_failed = False
        self._board.set_sync_status("syncing")
        if _button is not None or force:
            self._auto_sync_run = True
        self._accounts_generation += 1
        generation = self._accounts_generation

        def found(accounts: list[tuple[str, str]]) -> None:
            if generation != self._accounts_generation:
                return
            self._refreshing = False
            force_sync = self._auto_sync_run
            self._auto_sync_run = False
            self._sidebar.set_accounts(accounts)
            self._board.set_accounts(accounts)
            self._refresh_lists()
            if accounts and (self._settings.get_boolean("sync-on-startup") or force_sync):
                self._sync_sources.update(source for source, _identity in accounts)
                for source, _identity in accounts:
                    self._sync_account(source)
            else:
                self._board.set_sync_status("synced")

        def discovery_failed():
            self._refreshing = False
            self._board.set_sync_status("error")

        self._request(
            self._controller.discover_remote_async,
            found,
            _("Looking for Google accounts…"), on_error=discovery_failed,
        )

    def _sync_account(self, source: str) -> None:
        def progress(updated_list) -> None:
            if updated_list is None:
                # Refresh the index as soon as it arrives; tasks follow in the background.
                self._refresh_lists()
            else:
                self._refresh_board_tasks(updated_list)
                column = self._board.columns.get(key_for(updated_list))
                if (self._views.get_visible_child_name() == "board" and column is not None
                        and column.completed.get_expanded() and column.completed_loaded
                        and column.completed_limit == PAGE_SIZE):
                    self._board_load_completed(column, reset=True)
                if self._controller.selected_list == updated_list:
                    self._refresh_tasks()

        def finished():
            self._sync_sources.discard(source)
            if not self._sync_sources:
                self._board.set_sync_status("error" if self._sync_failed else "synced")
                if self._refresh_on_finish:
                    self._refresh_on_finish = False
                    GLib.idle_add(lambda: (self._refresh_google(force=True), GLib.SOURCE_REMOVE)[1])

        def completed() -> None:
            finished()
            self._sidebar.set_status("")
            selected = self._controller.selected_list
            if selected is not None and selected.source == source:
                self._refresh_tasks()

        def failed(error: Exception) -> None:
            self._sync_failed = True
            finished()
            self._show_error(
                str(error) if isinstance(error, RuntimeError)
                else _("The account could not be synchronized.")
            )
            selected = self._controller.selected_list
            if (selected is not None and selected.source == source
                    and self._controller.cached_tasks(selected) is None):
                self._task_panel.show_message(_("Offline with no cached tasks."))

        self._controller.sync_account_async(
            source, progress, completed, failed,
            pending_only=self._views.get_visible_child_name() == "board",
        )

    def _show_create_list_dialog(self, source: str) -> None:
        dialog = Adw.AlertDialog.new(_("New List"), _("Choose a name for the list."))
        entry = Gtk.Entry(text=_("New List"))
        attach_entry_spellcheck(entry, self._settings)
        entry.select_region(0, -1)
        dialog.set_extra_child(entry)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("create", _("Create"))
        dialog.set_response_appearance("create", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("create")
        dialog.set_close_response("cancel")
        entry.connect("changed", lambda widget: dialog.set_response_enabled(
            "create", bool(widget.get_text().strip())
        ))
        dialog.connect("response", self._create_list, entry, source)
        dialog.present(self)

    def _create_list(
        self, _dialog: Adw.AlertDialog, response: str, entry: Gtk.Entry, source: str
    ) -> None:
        if response != "create" or not entry.get_text().strip():
            return
        name = entry.get_text()
        self._request(
            lambda success, error: self._controller.create_list_async(
                name, source, success, error
            ),
            lambda _created: self._after_create_list(),
            _("Creating list…"),
        )

    def _show_edit_list_dialog(self, task_list: TaskList) -> None:
        dialog = Adw.AlertDialog.new(_("Edit List"), _("Change the name of the list."))
        entry = Gtk.Entry(text=task_list.name)
        attach_entry_spellcheck(entry, self._settings)
        entry.select_region(0, -1)
        dialog.set_extra_child(entry)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("save", _("Save"))
        dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("save")
        dialog.set_close_response("cancel")
        dialog.set_response_enabled("save", bool(entry.get_text().strip()))
        entry.connect("changed", lambda widget: dialog.set_response_enabled(
            "save", bool(widget.get_text().strip())
        ))

        def responded(_dialog, response):
            if response == "save":
                self._request(
                    lambda success, error: self._controller.rename_list_async(
                        task_list, entry.get_text(), success, error
                    ),
                    lambda _updated: self._refresh_lists(),
                    _("Saving list…"),
                )

        dialog.connect("response", responded)
        dialog.present(self)

    def _show_delete_list_dialog(self, task_list: TaskList) -> None:
        dialog = Adw.AlertDialog.new(
            _("Delete List?"),
            _("The list “{name}” and all its tasks will be deleted. This cannot be undone.").format(name=task_list.name),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("delete", _("Delete"))
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def deleted(_result):
            if (self._settings.get_string("last-source") == task_list.source
                    and self._settings.get_string("last-list-id") == task_list.id):
                self._settings.set_string("last-source", "")
                self._settings.set_string("last-list-id", "")
                self._restore_pending = False
            self._refresh_lists()

        def responded(_dialog, response):
            if response == "delete":
                self._request(
                    lambda success, error: self._controller.delete_list_async(
                        task_list, success, error
                    ),
                    deleted,
                    _("Deleting list…"),
                )

        dialog.connect("response", responded)
        dialog.present(self)

    def _after_create_list(self) -> None:
        self._remember_selection()
        self._refresh_lists()
        self._split_view.set_show_content(True)

    def _select_list(self, source: str, list_id: str) -> None:
        self._controller.select_list(list_id, source)
        self._remember_selection()
        self._refresh_tasks()
        self._split_view.set_show_content(True)

    def _refresh_lists(self) -> None:
        self._try_restore_selection()
        self._sidebar.set_lists(
            self._controller.get_lists(),
            self._controller.selected_list,
        )
        self._board.update_lists(self._controller.get_lists())
        self._refresh_board_tasks()
        self._refresh_tasks()

    def _add_task(self, title: str) -> None:
        selected = self._controller.selected_list
        if selected is None:
            return
        self._task_panel.set_input_enabled(False)

        def created(_task: Task) -> None:
            if self._controller.selected_list == selected:
                self._task_panel.clear_entry()
                self._refresh_changed_list(selected)

        def failed() -> None:
            self._task_panel.set_input_enabled(
                self._controller.selected_list is not None
            )

        self._request(
            lambda success, error: self._controller.create_task_async(
                selected, title, success, error
            ),
            created,
            _("Saving task…"),
            on_error=failed,
        )

    def _task_action(self, task: Task, action: str, task_list: TaskList | None = None) -> None:
        selected = task_list or self._controller.selected_list
        if selected is None or selected.id != task.list_id:
            return
        if action == "edit":
            def save(title, notes, due, success, error):
                def saved(updated):
                    self._refresh_changed_list(selected)
                    success(updated)
                self._controller.update_task_async(
                    selected, task.id, title, notes, due, saved, error
                )
            if task_list is None:
                create_task_editor(task, save, self._settings).present(self)
            else:
                self._show_board_task(task_list, task, save)
        elif action == "delete":
            if task_list is not None and not task.assigned:
                self.board_delete(task_list, task)
                return
            description = _("The task “{title}” and its subtasks will be deleted.").format(title=task.title)
            if task.assigned:
                description += " " + _("This also deletes the task in the original Google document or space.")
            dialog = Adw.AlertDialog.new(_("Delete Task?"), description)
            dialog.add_response("cancel", _("Cancel"))
            dialog.add_response("delete", _("Delete"))
            dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
            dialog.set_default_response("cancel")
            dialog.set_close_response("cancel")
            def delete(_dialog, response):
                if response == "delete":
                    self._request(
                        lambda success, error: self._controller.delete_task_async(
                            selected, task.id, success, error
                        ), lambda _result: self._refresh_changed_list(selected), _("Deleting task…"),
                    )
            dialog.connect("response", delete)
            dialog.present(self)
        elif action == "subtask":
            dialog = Adw.AlertDialog.new(_("Add Subtask"), _("In “{title}”.").format(title=task.title))
            entry = Gtk.Entry(placeholder_text=_("Subtask Title"), activates_default=True)
            attach_entry_spellcheck(entry, self._settings)
            entry.set_max_length(1024)
            dialog.set_extra_child(entry)
            dialog.add_response("cancel", _("Cancel"))
            dialog.add_response("create", _("Add"))
            dialog.set_response_appearance("create", Adw.ResponseAppearance.SUGGESTED)
            dialog.set_default_response("create")
            dialog.set_close_response("cancel")
            dialog.set_response_enabled("create", False)
            entry.connect("changed", lambda widget: dialog.set_response_enabled(
                "create", bool(widget.get_text().strip())
            ))
            def create(_dialog, response):
                if response == "create":
                    self._request(
                        lambda success, error: self._controller.create_subtask_async(
                            selected, task.id, entry.get_text(), success, error
                        ), lambda _result: self._refresh_changed_list(selected), _("Creating subtask…"),
                    )
            dialog.connect("response", create)
            dialog.present(self)
        elif action == "move":
            lists = [item for item in self._controller.get_lists()
                     if item.source == selected.source and item.id != selected.id]
            if not lists:
                self._show_error(_("Create another list in this account or on this device to move the task."))
                return
            dialog = Adw.AlertDialog.new(_("Move Task"), _("Choose a list from the same account or device."))
            group = Adw.PreferencesGroup()
            choice = Adw.ComboRow(title=_("List"), model=Gtk.StringList.new([item.name for item in lists]))
            group.add(choice)
            dialog.set_extra_child(group)
            dialog.add_response("cancel", _("Cancel"))
            dialog.add_response("move", _("Move"))
            dialog.set_response_appearance("move", Adw.ResponseAppearance.SUGGESTED)
            dialog.set_default_response("move")
            dialog.set_close_response("cancel")
            def move(_dialog, response):
                if response == "move":
                    self._request(
                        lambda success, error: self._controller.move_task_async(
                            selected, task.id, lists[choice.get_selected()], success, error
                        ), lambda _result: self._refresh_changed_list(selected), _("Moving task…"),
                    )
            dialog.connect("response", move)
            dialog.present(self)

    def _toggle_task(self, task_id: str, completed: bool) -> None:
        selected = self._controller.selected_list
        if selected is None:
            return

        def failed() -> None:
            if self._controller.selected_list == selected:
                self._task_panel.restore_tasks()

        def succeeded(_task: Task) -> None:
            self._refresh_changed_list(selected)
            if completed:
                toast = Adw.Toast.new(_("Task completed"))
                toast.set_button_label(_("Undo"))
                toast.connect(
                    "button-clicked",
                    lambda _toast: self._request(
                        lambda success, error: self._controller.set_completed_async(
                            selected, task_id, False, success, error
                        ),
                        lambda _task: self._refresh_changed_list(selected),
                        _("Updating task…"),
                    ),
                )
                self._toast_overlay.add_toast(toast)

        self._request(
            lambda success, error: self._controller.set_completed_async(
                selected, task_id, completed, success, error
            ),
            succeeded,
            _("Updating task…"),
            on_error=failed,
        )

    def _toggle_board(self, *_args):
        board = self._views.get_visible_child_name() != "board"
        self._views.set_visible_child_name("board" if board else "list")
        self._settings.set_boolean("board-view", board)
        self._configure_auto_sync()
        if board:
            self._refresh_lists()
        if self._sync_sources:
            self._refresh_on_finish = True
        else:
            self._refresh_google(force=True)

    def _focus_sync(self, *_args):
        if hasattr(self, "_views") and self.is_active() and self._views.get_visible_child_name() == "board":
            self._refresh_google(force=True)

    def open_online_accounts(self):
        try:
            Gio.Subprocess.new(["gnome-control-center", "online-accounts"], Gio.SubprocessFlags.NONE)
        except GLib.Error:
            self._show_error(_("Open Online Accounts in GNOME Settings."))

    def _refresh_changed_list(self, task_list):
        self._refresh_board_tasks(task_list)
        if self._controller.selected_list == task_list:
            self._refresh_tasks()

    def _refresh_board_tasks(self, task_list=None):
        lists = [task_list] if task_list is not None else self._controller.get_lists()
        for item in lists:
            tasks = self._controller.cached_tasks(item)
            changes = self._optimistic.get(key_for(item), {})
            if changes:
                tasks = list(tasks or [])
                known = {task.id for task in tasks}
                tasks = [changes.get(task.id, task) for task in tasks]
                tasks.extend(task for identifier, task in changes.items() if identifier not in known)
            key = key_for(item)
            for origin, destination, moved in self._moving.values():
                ids = {task.id for task in moved}
                if key == origin:
                    tasks = [task for task in tasks or [] if task.id not in ids]
                elif key == destination:
                    tasks = [*moved, *(task for task in tasks or [] if task.id not in ids)]
            if key in self._ordering:
                task_id, previous = self._ordering[key]
                current = list(tasks or [])
                index = next((i for i, task in enumerate(current) if task.id == task_id), None)
                if index is not None:
                    moved = current.pop(index)
                    position = next((i + 1 for i, task in enumerate(current)
                                     if task.id == previous), 0)
                    current.insert(position, moved)
                    tasks = current
            self._board.update_tasks(item, tasks)

    def board_task_pending(self, task_list, task_id):
        key = key_for(task_list)
        return (task_id in self._optimistic.get(key, {}) or
                any(key in (origin, destination) and any(task.id == task_id for task in tasks)
                    for origin, destination, tasks in self._moving.values()))

    def _board_mutation(self, task_list, optimistic, submit, message, after=None, failed=None):
        key = key_for(task_list)
        if self.board_task_pending(task_list, optimistic.id):
            return
        changes = self._optimistic.setdefault(key, {})
        changes[optimistic.id] = optimistic
        self._refresh_board_tasks(task_list)

        def finish():
            del changes[optimistic.id]
            if not changes:
                self._optimistic.pop(key, None)
            self._refresh_changed_list(task_list)

        def success(result):
            finish()
            if after is not None:
                after(result)

        def failure():
            finish()
            if failed is not None:
                failed()

        self._request(submit, success, message, on_error=failure)

    def board_add_task(self, column, title):
        task_list = column.task_list
        optimistic = Task(str(uuid4()), task_list.id, title)
        self._board_mutation(
            task_list, optimistic, lambda success, error: self._controller.create_task_async(
                task_list, title, success, error
            ), _("Saving task…"),
            failed=lambda: column.entry.set_text(title) if not column.entry.get_text() else None,
        )

    def board_edit_title(self, task_list, task, title):
        self._board_mutation(
            task_list, replace(task, title=title),
            lambda success, error: self._controller.update_task_async(
                task_list, task.id, title, None, task.due, success, error
            ), _("Saving task…"),
        )

    def _undo_toast(self, message, callback):
        toast = Adw.Toast.new(message)
        toast.set_timeout(5)
        toast.set_button_label(_("Undo"))
        toast.connect("button-clicked", lambda *_: callback())
        self._toast_overlay.add_toast(toast)

    def board_toggle(self, task_list, task, undo=False):
        self._board_mutation(
            task_list, replace(task, completed=not task.completed),
            lambda success, error: self._controller.set_completed_async(
                task_list, task.id, not task.completed, success, error
            ), _("Updating task…"),
            after=None if undo else lambda updated: self._undo_toast(
                _("Task reopened") if task.completed else _("Task completed"),
                lambda: self.board_toggle(task_list, updated, undo=True),
            ),
        )

    def board_move(self, task_list, task, destination, undo=False):
        origin, target = key_for(task_list), key_for(destination)
        if any(key in (origin, target) for pair in self._moving for key in pair):
            return
        ids = self._subtree_ids(task_list, task.id)
        moved_tasks = [replace(item, list_id=destination.id,
                               parent=None if item.id == task.id else item.parent)
                       for item in self._controller.cached_tasks(task_list) or []
                       if item.id in ids]
        self._moving[origin, target] = (origin, target, moved_tasks)
        self._refresh_board_tasks(task_list)
        self._refresh_board_tasks(destination)

        def finish():
            del self._moving[origin, target]
            self._refresh_changed_list(task_list)
            self._refresh_changed_list(destination)

        def succeeded(moved):
            finish()
            if not undo:
                self._undo_toast(
                    _("Task moved"),
                    lambda: self.board_move(destination, moved, task_list, undo=True),
                )

        self._request(
            lambda success, error: self._controller.move_task_async(
                task_list, task.id, destination, success, error
            ),
            succeeded, _("Moving task…"), on_error=finish,
        )

    def board_reorder(self, task_list, task, previous):
        siblings = [item for item in self._controller.cached_tasks(task_list) or []
                    if item.parent == task.parent and not item.completed]
        old = next((siblings[index - 1].id if index else None
                    for index, item in enumerate(siblings) if item.id == task.id), None)
        if old == previous:
            return

        def reorder(before, undo=False):
            key = key_for(task_list)
            if key in self._ordering:
                return
            self._ordering[key] = (task.id, before)
            self._refresh_board_tasks(task_list)

            def finish():
                self._ordering.pop(key, None)
                self._refresh_changed_list(task_list)

            def finished(_result):
                finish()
                if not undo:
                    self._undo_toast(_("Task moved"), lambda: reorder(old, undo=True))
            self._request(
                lambda success, error: self._controller.reorder_task_async(
                    task_list, task, before, success, error
                ), finished, _("Moving task…"), on_error=finish,
            )

        reorder(previous)

    def _subtree_ids(self, task_list, root):
        children = {}
        for task in self._controller.cached_tasks(task_list) or []:
            children.setdefault(task.parent, []).append(task.id)
        stack = [root]
        identifiers = set()
        while stack:
            identifier = stack.pop()
            if identifier not in identifiers:
                identifiers.add(identifier)
                stack.extend(children.get(identifier, []))
        return identifiers

    def board_delete(self, task_list, task):
        key = key_for(task_list), task.id
        if key in self._pending_deletes or self.board_task_pending(task_list, task.id):
            return
        hidden = self._board.hidden_tasks
        identifiers = self._subtree_ids(task_list, task.id)
        affected = {(key[0], identifier) for identifier in identifiers}
        hidden.update(affected)
        self._board.refresh_rows()

        def restore():
            hidden.difference_update(affected)
            self._refresh_changed_list(task_list)
            self._board.refresh_rows()

        def undo():
            if (timer := self._pending_deletes.pop(key, None)) is not None:
                GLib.source_remove(timer)
                restore()

        def commit():
            self._pending_deletes.pop(key, None)
            self._request(
                lambda success, error: self._controller.delete_task_async(
                    task_list, task.id, success, error
                ), lambda _result: restore(), _("Deleting task…"), on_error=restore,
            )
            return GLib.SOURCE_REMOVE

        self._pending_deletes[key] = GLib.timeout_add(5000, commit)
        self._undo_toast(_("Task deleted"), undo)

    def _board_load_completed(self, column, reset=False):
        if (self._views.get_visible_child_name() != "board" or column.loading_completed
                or column.task_list.source == "local"):
            return
        if not reset and column.completed_loaded and not column.completed_token:
            return
        column.loading_completed = True
        column.more.set_sensitive(False)
        task_list = column.task_list

        def finish():
            column.loading_completed = False
            column.more.set_sensitive(True)
            self._refresh_changed_list(task_list)
            column.render()

        def loaded(token):
            column.completed_loaded = True
            column.completed_token = token
            finish()

        self._request(
            lambda success, error: self._controller.load_completed_async(
                task_list, None if reset else column.completed_token, success, error
            ), loaded, _("Synchronizing tasks…"), on_error=finish,
        )

    def board_delete_completed(self, task_list):
        dialog = Adw.AlertDialog.new(
            _("Delete completed tasks?"),
            _("Completed tasks with pending subtasks and tasks assigned in another service are kept."),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("delete", _("Delete all"))
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response("cancel")

        def responded(_dialog, response):
            if response == "delete":
                self._request(
                    lambda success, error: self._controller.delete_completed_async(
                        task_list, success, error
                    ), lambda _result: self._refresh_changed_list(task_list),
                    _("Deleting tasks…"), on_error=lambda: self._refresh_changed_list(task_list),
                )

        dialog.connect("response", responded)
        dialog.present(self)

    def _show_board_task(self, task_list, task, save):
        from gtasks.views.task_editor import create_board_task_editor

        create_board_task_editor(self, task_list, task, save, self._settings).present(self)

    def _refresh_tasks(self) -> None:
        selected = self._controller.selected_list
        self._task_panel.set_list(selected)
        title = selected.name if selected else _("Tasks")
        self._content_page.set_title(title)
        self._content_title.set_title(title)
        self._content_title.set_subtitle(
            _("On This Device") if selected and selected.source == "local"
            else "Google Tasks" if selected else ""
        )
        if selected is None:
            self._split_view.set_show_content(False)
            self._task_panel.show_message(
                _("Select a List to View Tasks")
                if self._controller.get_lists() else _("Create a List to Get Started")
            )
            return

        # The remote cache is read immediately; selecting a list causes no HTTP call.
        cached = self._controller.cached_tasks(selected)
        if cached is not None:
            if self._settings.get_boolean("show-completed"):
                self._task_panel.show_tasks(cached)
            else:
                self._task_panel.show_tasks(
                    [task for task in cached if not task.completed],
                    empty_message=_("No Pending Tasks"),
                )
        elif self._controller.is_syncing(selected.source):
            self._task_panel.show_message(_("Synchronizing tasks…"))
        else:
            self._task_panel.show_message(
                _("No local copy is available. Refresh to synchronize.")
            )

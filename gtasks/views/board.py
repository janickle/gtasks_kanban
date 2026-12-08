"""Scrollable GTK board backed by the same task snapshots as the list view."""

import json
import unicodedata
from collections import defaultdict
from datetime import date, timedelta

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango

from gtasks.i18n import _
from gtasks.views.spellcheck import attach_entry_spellcheck

PAGE_SIZE = 100

BOARD_CSS = """
.gtasks-board { background: #191b20; color: #eef0f5; }
.gtasks-board headerbar { background: #20232b; color: #eef0f5; }
.gtasks-board button, .gtasks-board entry { color: #eef0f5; }
.gtasks-board entry { background: #323745; }
.gtasks-board .board-heading { padding: 20px 20px 14px; }
.gtasks-board .board-lane { background: #262a34; border-radius: 12px; padding: 10px; }
.gtasks-board .board-task-list { background: transparent; color: inherit; }
.gtasks-board .board-task { padding: 3px; border-radius: 7px; }
.gtasks-board .board-task button { min-width: 20px; min-height: 26px; padding: 3px; }
.gtasks-board .board-task .board-task-title { font-size: 14px; font-weight: normal; }
.gtasks-board.compact .board-task button { min-height: 32px; }
.gtasks-board .board-lane .board-add-task { padding-left: 8px; }
.gtasks-board .board-task:hover { background: #323745; }
.gtasks-board:not(.compact) .board-row-control { opacity: 0.35; }
.gtasks-board .board-task:hover .board-row-control,
.gtasks-board .board-task:focus-within .board-row-control { opacity: 1; }
.gtasks-board .board-completed { color: #b7becd; }
.gtasks-board .board-accent { color: #a8c9ff; }
.gtasks-board .board-due { border: 1px solid #727a8c; border-radius: 12px; padding: 2px 7px; }
.gtasks-board .board-overdue { color: #ffb4ab; }
.gtasks-board .board-drop { box-shadow: inset 0 2px #a8c9ff; }
.gtasks-board button:focus-visible,
.gtasks-board entry:focus-visible,
.gtasks-board dropdown:focus-visible { outline: 2px solid #a8c9ff; outline-offset: -2px; }
.gtasks-board .board-add-list { border: 1px dashed #727a8c; border-radius: 12px; padding: 8px; }
"""


def key_for(task_list):
    return json.dumps([task_list.source, task_list.id], ensure_ascii=False)


def fold(text):
    return unicodedata.normalize("NFC", text).casefold()


def date_label(due):
    day = date.fromisoformat(due)
    today = date.today()
    if day == today:
        return _("Today")
    if day == today + timedelta(days=1):
        return _("Tomorrow")
    if today < day < today + timedelta(days=7):
        return day.strftime("%A")
    return day.strftime("%x")


def icon_button(icon, label):
    button = Gtk.Button(icon_name=icon, tooltip_text=label)
    button.add_css_class("flat")
    button.update_property([Gtk.AccessibleProperty.LABEL], [label])
    return button


def menu_button(icon, label):
    button = Gtk.MenuButton(icon_name=icon, tooltip_text=label)
    button.add_css_class("flat")
    button.update_property([Gtk.AccessibleProperty.LABEL], [label])
    return button


def menu_contents(button):
    popover = Gtk.Popover()
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    popover.set_child(box)
    button.set_popover(popover)
    return box


def menu_action(box, label, callback):
    button = Gtk.Button(label=label)
    button.add_css_class("flat")

    def clicked(widget):
        widget.get_ancestor(Gtk.Popover).popdown()
        callback()

    button.connect("clicked", clicked)
    box.append(button)


class TaskItem(GObject.Object):
    def __init__(self, task, depth, has_children, pending):
        super().__init__()
        self.task = task
        self.depth = depth
        self.has_children = has_children
        self.pending = pending


class Board(Gtk.Box):
    def __init__(self, window, settings):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.window = window
        self.settings = settings
        self.columns = {}
        self.accounts = []
        self.drag = None
        self.hidden_tasks = set()
        self.filters = set()
        self.query = ""
        self.edge_speed = 0
        self.edge_timer = None
        self.snap_timer = None
        self.add_css_class("gtasks-board")
        provider = Gtk.CssProvider()
        provider.load_from_string(BOARD_CSS)
        Gtk.StyleContext.add_provider_for_display(
            self.get_display(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        self.connect("map", self._start_resize)
        self.connect("unmap", self._stop_resize)

        header = Adw.HeaderBar()
        self.search = Gtk.Entry(placeholder_text=_("Search tasks"), hexpand=True, width_chars=5)
        self.search.set_icon_from_icon_name(Gtk.EntryIconPosition.PRIMARY, "system-search-symbolic")
        self.search.connect("changed", self._search_changed)
        search_box = Gtk.Box(spacing=4)
        search_box.append(self.search)
        filter_menu = menu_button("view-sort-ascending-symbolic", _("Filter tasks"))
        filters = menu_contents(filter_menu)
        for name, label in (
            ("pending", _("Hide completed")), ("today", _("Due today")),
            ("overdue", _("Overdue")), ("dated", _("Has due date")),
        ):
            check = Gtk.CheckButton(label=label)
            check.connect("toggled", self._filter_changed, name)
            filters.append(check)
        search_box.append(filter_menu)
        search_pill = Adw.Clamp(maximum_size=540, tightening_threshold=400)
        search_pill.set_child(search_box)
        header.set_title_widget(search_pill)
        logo = Gtk.Image.new_from_icon_name("io.github.rafatosta.gtasks")
        logo.set_pixel_size(24)
        branding = Gtk.Box(spacing=5, visible=False)
        branding.append(logo)
        self.brand_name = Gtk.Label(label="GTasks")
        self.brand_name.add_css_class("heading")
        branding.append(self.brand_name)
        self.branding = branding
        header.pack_start(branding)
        self.sync = icon_button("view-refresh-symbolic", _("Refresh Lists and Tasks"))
        self.sync.set_action_name("win.refresh")
        header.pack_start(self.sync)
        preferences = icon_button("emblem-system-symbolic", _("Preferences"))
        preferences.set_action_name("app.preferences")
        header.pack_end(preferences)
        self.account_menu = menu_button("avatar-default-symbolic", _("Online Accounts"))
        header.pack_end(self.account_menu)
        self.append(header)

        heading = Gtk.Box(spacing=8)
        heading.add_css_class("board-heading")
        title = Gtk.Label(label=_("Main Board"), xalign=0, hexpand=True)
        title.add_css_class("title-2")
        heading.append(title)
        switch = Gtk.Button(label=_("List View"))
        switch.set_action_name("win.toggle-board")
        heading.append(switch)
        self.append(heading)

        self.tabs = Gtk.DropDown(visible=False, margin_start=20, margin_end=20, margin_bottom=8)
        self.tabs.connect("notify::selected", self._jump_to_column)
        self.append(self.tabs)
        self.lanes = Gtk.Box(spacing=18, margin_start=20, margin_end=20, margin_bottom=16)
        self.scroll = Gtk.ScrolledWindow(vexpand=True)
        self.scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        self.scroll.set_child(self.lanes)
        self.scroll.get_hadjustment().connect("value-changed", self._queue_snap)
        self.append(self.scroll)

        self.add_list = Gtk.MenuButton(label=_("+ Add list"), valign=Gtk.Align.START)
        self.add_list.add_css_class("board-add-list")
        self.lanes.append(self.add_list)
        self.set_accounts([])

        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key_pressed)
        self.add_controller(keys)
        motion = Gtk.DropControllerMotion()
        motion.connect("motion", self._edge_motion)
        motion.connect("leave", self._stop_edge_scroll)
        self.scroll.add_controller(motion)

    def set_sync_status(self, state):
        icon, label = {
            "syncing": ("network-transmit-receive-symbolic", _("Synchronizing tasks…")),
            "error": ("dialog-warning-symbolic", _("Synchronization failed. Click to retry.")),
            "synced": ("view-refresh-symbolic", _("Refresh Lists and Tasks")),
        }[state]
        self.sync.set_icon_name(icon)
        self.sync.set_tooltip_text(label)
        self.sync.update_property([Gtk.AccessibleProperty.LABEL], [label])

    def set_accounts(self, accounts):
        self.accounts = accounts
        choices = menu_contents(self.add_list)
        for source, identity in [*accounts, ("local", _("On This Device"))]:
            menu_action(choices, identity,
                        lambda source=source: self.window._show_create_list_dialog(source))
        account = menu_contents(self.account_menu)
        for _source, identity in accounts:
            account.append(Gtk.Label(label=identity))
        menu_action(account, _("Online Accounts"), self.window.open_online_accounts)
        identities = dict(accounts)
        for column in self.columns.values():
            column.set_identity(identities)

    def update_lists(self, lists):
        order = {key: index for index, key in enumerate(self.settings.get_strv("board-order"))}
        lists = sorted(lists, key=lambda item: order.get(key_for(item), len(order)))
        expected = {key_for(item) for item in lists}
        old_keys = list(self.columns)
        for key in self.columns.keys() - expected:
            self.lanes.remove(self.columns.pop(key))
        previous = None
        columns = {}
        for item in lists:
            key = key_for(item)
            column = self.columns.get(key)
            if column is None:
                column = BoardColumn(self, item)
                self.lanes.insert_child_after(column, previous)
            else:
                self.lanes.reorder_child_after(column, previous)
            column.task_list = item
            column.title.set_text(item.name)
            column.set_identity(dict(self.accounts))
            columns[key] = column
            previous = column
        self.columns = columns
        self.lanes.reorder_child_after(self.add_list, previous)
        if old_keys != list(columns) or getattr(self, "tab_names", None) != [item.name for item in lists]:
            self.tab_names = [item.name for item in lists]
            self.tabs.set_model(Gtk.StringList.new(self.tab_names))
        self.tabs.set_sensitive(bool(lists))
        self._resize_columns()

    def update_tasks(self, task_list, tasks):
        column = self.columns.get(key_for(task_list))
        if column is not None:
            column.set_tasks(tasks)

    def _start_resize(self, _widget):
        self.resize_tick = GLib.timeout_add(100, self._watch_size)
        GLib.idle_add(self._initialize_size)

    def _stop_resize(self, _widget):
        GLib.source_remove(self.resize_tick)
        self._stop_edge_scroll()
        if self.snap_timer is not None:
            GLib.source_remove(self.snap_timer)
            self.snap_timer = None

    def _initialize_size(self):
        if self.get_mapped():
            self._watch_size()
        return GLib.SOURCE_REMOVE

    def _watch_size(self):
        width, height = self.window.get_width(), self.window.get_height()
        if (width, height) != (getattr(self, "allocated_width", 0),
                               getattr(self, "allocated_height", 0)):
            self.allocated_width, self.allocated_height = width, height
            self._resize_columns()
        return GLib.SOURCE_CONTINUE

    def _resize_columns(self):
        width = getattr(self, "allocated_width", 1100)
        self.tabs.set_visible(width < 600)
        self.branding.set_visible(self.get_mapped() and width >= 600)
        if width < 600:
            self.add_css_class("compact")
        else:
            self.remove_css_class("compact")
        column_width = max(270, width - 40) if width < 600 else 266 if width < 1024 else 304
        available = max(170, getattr(self, "allocated_height", 600) - 205)
        for column in self.columns.values():
            column.set_size_request(column_width, -1)
            completed_height = min(174, available // 3) if column.completed.get_expanded() else 0
            column.done_scroll.set_max_content_height(max(50, completed_height))
            column.active_scroll.set_max_content_height(max(72, available - completed_height - (
                80 if column.completed.get_expanded() else 0
            )))
        return GLib.SOURCE_REMOVE

    def _queue_snap(self, _adjustment):
        if not self.tabs.get_visible() or self.drag is not None:
            return
        if self.snap_timer is not None:
            GLib.source_remove(self.snap_timer)
        self.snap_timer = GLib.timeout_add(180, self._snap_to_column)

    def _snap_to_column(self):
        self.snap_timer = None
        adjustment = self.scroll.get_hadjustment()
        alignment = adjustment.get_value()
        far_edge = adjustment.get_upper() - adjustment.get_page_size()
        positions = [far_edge]
        for column in self.columns.values():
            found, point = column.compute_bounds(self.lanes)
            if found:
                positions.append(min(far_edge, point.origin.x))
        adjustment.set_value(min(positions, key=lambda position: abs(position - alignment)))
        return GLib.SOURCE_REMOVE

    def _jump_to_column(self, dropdown, _param):
        position = dropdown.get_selected()
        keys = list(self.columns)
        if position < len(keys):
            column = self.columns[keys[position]]
            found, point = column.compute_bounds(self.lanes)
            if found:
                self.scroll.get_hadjustment().set_value(point.origin.x)

    def _search_changed(self, entry):
        self.query = fold(entry.get_text().strip())
        self.refresh_rows()

    def _filter_changed(self, button, name):
        if button.get_active():
            self.filters.add(name)
        else:
            self.filters.discard(name)
        self.refresh_rows()

    def refresh_rows(self):
        for column in self.columns.values():
            column.render()

    def _key_pressed(self, _controller, key, _code, modifiers):
        focus = self.window.get_focus()
        if isinstance(focus, (Gtk.Editable, Gtk.TextView)) or (
            focus is not None and focus.get_ancestor(Gtk.Entry) is not None
        ):
            return False
        if key == Gdk.KEY_slash and not modifiers & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK):
            return self.search.grab_focus()
        column = focus.get_ancestor(BoardColumn) if focus is not None else None
        if column is None:
            column = next(iter(self.columns.values()), None)
        if column is None:
            return False
        if key == Gdk.KEY_n and not modifiers & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK):
            column.start_add()
            return True
        if key in (Gdk.KEY_Left, Gdk.KEY_Right) and not modifiers & Gdk.ModifierType.ALT_MASK:
            keys = list(self.columns)
            index = keys.index(key_for(column.task_list))
            neighbor = index + (1 if key == Gdk.KEY_Right else -1)
            if 0 <= neighbor < len(keys):
                other = self.columns[keys[neighbor]]
                if modifiers & Gdk.ModifierType.CONTROL_MASK:
                    self.reorder_column(column, other)
                    column.add.grab_focus()
                else:
                    other.add.grab_focus()
                return True
        return False

    def add_drag_source(self, widget, payload):
        source = Gtk.DragSource(actions=Gdk.DragAction.MOVE)

        def prepare(*_args):
            self.drag = payload()
            return Gdk.ContentProvider.new_for_value("gtasks-board") if self.drag else None

        source.connect("prepare", prepare)
        source.connect("drag-end", self._end_drag)
        widget.add_controller(source)

    def _end_drag(self, *_args):
        self.drag = None
        self._stop_edge_scroll()

    def add_drop_target(self, widget, accepts, callback):
        target = Gtk.DropTarget.new(str, Gdk.DragAction.MOVE)

        def highlight(*_args):
            if self.drag is not None and accepts(self.drag):
                widget.add_css_class("board-drop")
                return Gdk.DragAction.MOVE
            return Gdk.DragAction(0)

        def drop(_target, value, _x, y):
            widget.remove_css_class("board-drop")
            return bool(value == "gtasks-board" and self.drag is not None
                        and accepts(self.drag) and callback(self.drag, y))

        target.connect("enter", highlight)
        target.connect("motion", highlight)
        target.connect("leave", lambda *_: widget.remove_css_class("board-drop"))
        target.connect("drop", drop)
        widget.add_controller(target)

    def reorder_column(self, source, destination):
        order = list(self.columns)
        source_key = key_for(source.task_list)
        index = order.index(key_for(destination.task_list))
        order.remove(source_key)
        order.insert(index, source_key)
        self.settings.set_strv("board-order", order)
        self.update_lists([column.task_list for column in self.columns.values()])
        return True

    def _edge_motion(self, _controller, x, _y):
        if self.drag is None:
            return
        self.edge_speed = -16 if x < 52 else 16 if x > self.scroll.get_width() - 52 else 0
        if self.edge_speed and self.edge_timer is None:
            self.edge_timer = GLib.timeout_add(32, self._edge_tick)

    def _edge_tick(self):
        if not self.edge_speed or self.drag is None:
            self.edge_timer = None
            return GLib.SOURCE_REMOVE
        adjustment = self.scroll.get_hadjustment()
        adjustment.set_value(adjustment.get_value() + self.edge_speed)
        return GLib.SOURCE_CONTINUE

    def _stop_edge_scroll(self, *_args):
        self.edge_speed = 0
        if self.edge_timer is not None:
            GLib.source_remove(self.edge_timer)
            self.edge_timer = None


class BoardColumn(Gtk.Box):
    def __init__(self, board, task_list):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=7, valign=Gtk.Align.START)
        self.board = board
        self.task_list = task_list
        self.tasks = None
        self.sort = "position"
        self.collapsed = set()
        self.completed_limit = PAGE_SIZE
        self.completed_loaded = task_list.source == "local"
        self.completed_token = None
        self.loading_completed = False
        self.add_css_class("board-lane")

        header = Gtk.Box(spacing=6)
        heading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        self.title = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.title.add_css_class("heading")
        self.identity = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.identity.add_css_class("board-completed")
        self.identity.add_css_class("caption")
        heading.append(self.title)
        heading.append(self.identity)
        header.append(heading)
        options = menu_button("view-more-symbolic", _("List options"))
        choices = menu_contents(options)
        for label, action in (
            (_("Edit List"), lambda: board.window._show_edit_list_dialog(self.task_list)),
            (_("Delete List"), lambda: board.window._show_delete_list_dialog(self.task_list)),
            (_("My order"), lambda: self._set_sort("position")),
            (_("Due date"), lambda: self._set_sort("due")),
            (_("Title"), lambda: self._set_sort("title")),
            (_("Delete completed tasks"), lambda: board.window.board_delete_completed(self.task_list)),
        ):
            menu_action(choices, label, action)
        header.append(options)
        self.append(header)
        board.add_drag_source(heading, lambda: ("column", self, None))
        board.add_drop_target(
            header, lambda drag: drag[0] == "column" and drag[1] is not self,
            lambda drag, _y: board.reorder_column(drag[1], self),
        )

        self.add = Gtk.Button(child=Gtk.Label(label=_("+ Add a task"), xalign=0))
        self.add.add_css_class("board-add-task")
        self.add.add_css_class("flat")
        self.add.add_css_class("board-accent")
        self.add.connect("clicked", lambda *_: self.start_add())
        self.append(self.add)
        board.add_drop_target(self.add, self._accept_task, lambda drag, _y: self._drop_task(drag))
        self.entry = Gtk.Entry(placeholder_text=_("Task title"), max_length=1024, visible=False)
        attach_entry_spellcheck(self.entry, board.settings)
        board.add_drop_target(self.entry, self._accept_task, lambda drag, _y: self._drop_task(drag))
        self.entry.connect("activate", self._create_task)
        entry_keys = Gtk.EventControllerKey()
        entry_keys.connect("key-pressed", self._entry_key)
        self.entry.add_controller(entry_keys)
        self.append(self.entry)

        self.hint = Gtk.Label(xalign=0, wrap=True, visible=False)
        self.hint.add_css_class("board-completed")
        self.append(self.hint)
        self.active, self.active_scroll = self._task_list(420)
        self.append(self.active_scroll)
        self.completed = Gtk.Expander(visible=False)
        self.completed.connect("notify::expanded", self._completed_expanded)
        self.append(self.completed)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        delete = Gtk.Button(label=_("Delete all"))
        delete.add_css_class("flat")
        delete.connect("clicked", lambda *_: board.window.board_delete_completed(self.task_list))
        body.append(delete)
        self.done, self.done_scroll = self._task_list(174)
        body.append(self.done_scroll)
        self.more = Gtk.Button(label=_("Load more"))
        self.more.connect("clicked", self._load_more)
        body.append(self.more)
        self.completed.set_child(body)

    def _task_list(self, max_height):
        model = Gio.ListStore.new(TaskItem)
        factory = Gtk.SignalListItemFactory()
        factory.connect("bind", self._bind_row)
        factory.connect("unbind", lambda _factory, item: item.set_child(None))
        selection = Gtk.NoSelection.new(model)
        view = Gtk.ListView(model=selection, factory=factory)
        view.add_css_class("board-task-list")
        view.update_property([Gtk.AccessibleProperty.LABEL], [self.task_list.name])
        scroll = Gtk.ScrolledWindow(propagate_natural_height=True, max_content_height=max_height)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_child(view)
        return model, scroll

    def set_identity(self, accounts):
        source = self.task_list.source
        self.identity.set_text(_("On This Device") if source == "local" else accounts.get(source, "Google Tasks"))

    def _set_sort(self, order):
        self.sort = order
        self.render()

    def _completed_expanded(self, expander, _property):
        if expander.get_expanded() and not self.completed_loaded:
            self.board.window._board_load_completed(self)
        self.render()
        self.board._resize_columns()

    def _load_more(self, _button):
        self.completed_limit += PAGE_SIZE
        if not self.completed_loaded or self.completed_token:
            self.board.window._board_load_completed(self)
        self.render()

    def start_add(self):
        self.add.set_visible(False)
        self.entry.set_visible(True)
        self.entry.grab_focus()

    def _entry_key(self, _controller, key, _code, _state):
        if key == Gdk.KEY_Escape:
            self.entry.set_text("")
            self.entry.set_visible(False)
            self.add.set_visible(True)
            self.add.grab_focus()
            return True
        return False

    def _create_task(self, entry):
        title = entry.get_text().strip()
        if not title:
            return
        entry.set_text("")
        self.board.window.board_add_task(self, title)

    def set_tasks(self, tasks):
        if tasks != self.tasks:
            self.tasks = tasks
            self.render()

    def render(self):
        query, filters = self.board.query, self.board.filters
        today = date.today().isoformat()

        def matches(task):
            return (
                (not query or query in fold(task.title) or query in fold(task.notes))
                and ("today" not in filters or task.due == today)
                and ("overdue" not in filters or (not task.completed and bool(task.due and task.due < today)))
                and ("dated" not in filters or bool(task.due))
            )

        hidden = self.board.hidden_tasks
        list_key = key_for(self.task_list)
        tasks = [task for task in self.tasks or [] if (list_key, task.id) not in hidden]
        if self.sort == "title":
            tasks.sort(key=lambda task: fold(task.title))
        elif self.sort == "due":
            tasks.sort(key=lambda task: task.due or "9999-12-31")
        active = [task for task in tasks if not task.completed]
        all_done = [task for task in tasks if task.completed]
        done = [task for task in all_done if matches(task)]
        more_remote = not self.completed_loaded or bool(self.completed_token)
        self.completed.set_visible((bool(all_done) or more_remote) and "pending" not in filters)
        count = str(min(len(all_done), self.completed_limit))
        if more_remote or len(all_done) > self.completed_limit:
            count += "+"
        self.completed.set_label(_("Completed ({count})").format(count=count))
        self.more.set_visible(more_remote or len(done) > self.completed_limit)
        self._render_pending(active, matches)
        self._replace_items(self.done, [(task, 0, False) for task in done[:self.completed_limit]]
                            if self.completed.get_expanded() and "pending" not in filters else [])
        self.done_scroll.set_visible(bool(self.done.get_n_items()))
        no_results = (query or filters - {"pending"}) and not self.active.get_n_items() and (
            not done or "pending" in filters
        )
        self.hint.set_visible(bool(no_results) or self.tasks is None)
        self.hint.set_text(_("No matching tasks") if no_results else _("Waiting for tasks to sync…"))

    def _render_pending(self, tasks, matches):
        children = defaultdict(list)
        identifiers = {task.id for task in tasks}
        roots = []
        for task in tasks:
            if task.parent in identifiers:
                children[task.parent].append(task)
            else:
                roots.append(task)
        items = []
        stack = [(task, 0) for task in reversed(roots)]
        searching = bool(self.board.query or self.board.filters - {"pending"})
        while stack:
            task, depth = stack.pop()
            if matches(task):
                items.append((task, depth, bool(children[task.id])))
            if searching or task.id not in self.collapsed:
                stack.extend((child, depth + 1) for child in reversed(children[task.id]))
        self._replace_items(self.active, items)
        self.active_scroll.set_visible(bool(items))

    def _replace_items(self, model, items):
        items = [(*item, self.board.window.board_task_pending(self.task_list, item[0].id))
                 for item in items]
        for index in range(min(len(items), model.get_n_items())):
            previous = model.get_item(index)
            if (previous.task, previous.depth, previous.has_children, previous.pending) != items[index]:
                break
        else:
            index = min(len(items), model.get_n_items())
        model.splice(index, model.get_n_items() - index, [TaskItem(*item) for item in items[index:]])

    def _bind_row(self, _factory, item):
        entry = item.get_item()
        task = entry.task
        board = self.board
        row = Gtk.Box(spacing=4, margin_start=min(3, entry.depth) * 12)
        row.add_css_class("board-task")
        item.set_child(row)
        row.set_sensitive(not entry.pending)
        toggle = icon_button("object-select-symbolic" if task.completed else "radio-symbolic",
                             _("Reopen task") if task.completed else _("Complete task"))
        toggle.connect("clicked", lambda *_: board.window.board_toggle(self.task_list, task))
        row.append(toggle)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True)
        row.append(body)
        title = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        attributes = Pango.AttrList()
        attributes.insert(Pango.attr_line_height_new(1.5))
        if task.completed:
            attributes.insert(Pango.attr_strikethrough_new(True))
            title.add_css_class("board-completed")
        title.set_attributes(attributes)
        title.add_css_class("board-task-title")
        title.set_text(task.title)

        open_task = Gtk.Button(child=title, hexpand=True)
        open_task.add_css_class("flat")
        click = Gtk.GestureClick(button=1)
        click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        pending_click = None
        double_click = False

        def open_details():
            nonlocal pending_click
            pending_click = None
            if open_task.get_mapped():
                board.window._task_action(task, "edit", self.task_list)
            return GLib.SOURCE_REMOVE

        def pressed(_gesture, count, _x, _y):
            nonlocal pending_click, double_click
            if count == 2:
                double_click = True
                if pending_click is not None:
                    GLib.source_remove(pending_click)
                    pending_click = None
                self._inline_edit(body, open_task, task)

        def clicked(_button):
            nonlocal pending_click, double_click
            if double_click:
                double_click = False
                return
            if pending_click is None:
                delay = Gtk.Settings.get_default().get_property("gtk-double-click-time")
                pending_click = GLib.timeout_add(delay, open_details)

        click.connect("pressed", pressed)
        open_task.connect("clicked", clicked)
        open_task.add_controller(click)
        body.append(open_task)
        if task.due or task.notes:
            meta = Gtk.Box(spacing=5, margin_start=5, margin_bottom=3)
            if task.due:
                chip = Gtk.Label(label=date_label(task.due))
                chip.add_css_class("board-due")
                if not task.completed and task.due < date.today().isoformat():
                    chip.add_css_class("board-overdue")
                meta.append(chip)
            if task.notes:
                note = Gtk.Image.new_from_icon_name("document-edit-symbolic")
                note.set_tooltip_text(_("Task Details"))
                meta.append(note)
            body.append(meta)
        options = menu_button("view-more-symbolic", _("Task options"))
        options.add_css_class("board-row-control")
        choices = menu_contents(options)
        for action, label in (("inline", _("Edit title")), ("edit", _("Edit Task")),
                              ("move", _("Move Task")), ("subtask", _("Add Subtask")),
                              ("delete", _("Delete"))):
            handler = (lambda: self._inline_edit(body, open_task, task)) if action == "inline" else (
                lambda action=action: board.window._task_action(task, action, self.task_list)
            )
            menu_action(choices, label, handler)
        row.append(options)
        if entry.has_children:
            collapse = icon_button(
                "pan-end-symbolic" if task.id in self.collapsed else "pan-down-symbolic",
                _("Toggle subtasks"),
            )
            collapse.connect("clicked", lambda *_: self._collapse(task))
            row.append(collapse)
        if not task.completed:
            handle = icon_button("list-drag-handle-symbolic", _("Drag to reorder or move"))
            handle.add_css_class("board-row-control")
            row.append(handle)
            board.add_drag_source(handle, lambda: ("task", self, task))
            board.add_drop_target(
                row, lambda drag: self._accept_task(drag, task),
                lambda drag, y: self._drop_task(drag, task, y >= row.get_height() / 2),
            )
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._task_key, task, body, open_task)
        row.add_controller(keys)

    def _collapse(self, task):
        if task.id in self.collapsed:
            self.collapsed.remove(task.id)
        else:
            self.collapsed.add(task.id)
        # The toggle icon belongs to a recycled row; rebind it along with its children.
        self.active.remove_all()
        self.render()

    def _inline_edit(self, body, button, task):
        if not button.get_visible():
            return
        entry = Gtk.Entry(text=task.title, max_length=1024)
        attach_entry_spellcheck(entry, self.board.settings)
        button.set_visible(False)
        body.prepend(entry)
        entry.grab_focus()
        entry.select_region(0, -1)

        def close():
            body.remove(entry)
            button.set_visible(True)
            button.grab_focus()

        def save(widget):
            title = widget.get_text().strip()
            if title:
                close()
                self.board.window.board_edit_title(self.task_list, task, title)

        def escape(_controller, key, _code, _state):
            if key != Gdk.KEY_Escape:
                return False
            close()
            return True

        entry.connect("activate", save)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", escape)
        entry.add_controller(keys)

    def _accept_task(self, drag, target=None):
        kind, source, task = drag
        if (kind != "task" or source.task_list.source != self.task_list.source
                or self.board.window.board_task_pending(source.task_list, task.id)):
            return False
        if source is not self:
            return not task.assigned
        return (
            self.sort == "position" and not self.board.query and not self.board.filters
            and (target is None and task.parent is None or
                 target is not None and target.id != task.id and task.parent == target.parent)
        )

    def _drop_task(self, drag, target=None, after=False):
        _kind, source, task = drag
        if source is not self:
            self.board.window.board_move(source.task_list, task, self.task_list)
            return True
        siblings = [item for item in self.tasks or []
                    if not item.completed and item.parent == task.parent and item.id != task.id]
        position = 0 if target is None else siblings.index(target) + int(after)
        previous = siblings[position - 1].id if position else None
        self.board.window.board_reorder(self.task_list, task, previous)
        return True

    def _task_key(self, _controller, key, _code, state, task, body, button):
        if not button.get_visible():
            return False
        if key == Gdk.KEY_space:
            self.board.window.board_toggle(self.task_list, task)
            return True
        if key == Gdk.KEY_Delete:
            if task.assigned:
                self.board.window._task_action(task, "delete", self.task_list)
            else:
                self.board.window.board_delete(self.task_list, task)
            return True
        if key == Gdk.KEY_F2:
            self._inline_edit(body, button, task)
            return True
        if key in (Gdk.KEY_Left, Gdk.KEY_Right) and state & Gdk.ModifierType.ALT_MASK:
            targets = [column for column in self.board.columns.values()
                       if column.task_list.source == self.task_list.source]
            index = targets.index(self) + (1 if key == Gdk.KEY_Right else -1)
            if 0 <= index < len(targets) and not task.assigned:
                self.board.window.board_move(self.task_list, task, targets[index].task_list)
            return True
        if key in (Gdk.KEY_Up, Gdk.KEY_Down) and state & Gdk.ModifierType.CONTROL_MASK:
            if task.completed or self.sort != "position" or self.board.query or self.board.filters:
                return False
            siblings = [item for item in self.tasks or []
                        if not item.completed and item.parent == task.parent]
            index = siblings.index(task) + (1 if key == Gdk.KEY_Down else -1)
            if 0 <= index < len(siblings):
                self._drop_task(("task", self, task), siblings[index], key == Gdk.KEY_Down)
            return True
        if key in (Gdk.KEY_Up, Gdk.KEY_Down):
            model = self.done if task.completed else self.active
            view = button.get_ancestor(Gtk.ListView)
            index = next((i for i in range(model.get_n_items())
                          if model.get_item(i).task.id == task.id), None)
            if index is not None:
                index += 1 if key == Gdk.KEY_Down else -1
                if 0 <= index < model.get_n_items():
                    view.scroll_to(index, Gtk.ListScrollFlags.FOCUS, None)
                    return True
        return False

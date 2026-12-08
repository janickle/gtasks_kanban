# GTasks Kanban

A GNOME app for organizing Google Tasks and local tasks on a Kanban board.
Every task list appears as a column, with a switch to the original list view.

This project is a fork of [rafatosta/gtasks](https://github.com/rafatosta/gtasks).

Use GTasks to plan your week, keep projects in separate lists, and track what
you have finished. You can start without a Google account and connect one later.

The following screenshots show the original list view.

![GTasks showing lists, tasks, dates, and subtasks](data/screenshots/tasks-en_US.png)

*Screenshots use fictional tasks and an account for demonstration purposes.*

## What you can do

### Organize your lists

- Create lists for work, studies, shopping, and other activities.
- Rename or delete a list using the **⋮** menu next to its name.
- Keep lists on your computer under **On This Device**.
- Access lists from multiple Google accounts, grouped by account.

Deleting a list also deletes its tasks. GTasks asks you to confirm before
continuing. The last list in a Google account cannot be deleted.

### Manage your tasks

- **Add:** type in the field above the list, then press Enter or click **+**.
- **Complete or reopen:** click the checkbox beside a task.
- **Edit:** click a task to open its editor. Double-click its title to edit it inline, or use its **⋮** menu.
- **Add details:** change the title and write notes, instructions, or other information.
- **Set a date:** choose a day from the calendar or use **Today** and **Tomorrow**. You can also remove the date.
- **Create subtasks:** break a task into smaller steps. Each subtask shows which task it belongs to.
- **Move:** move tasks between local lists or between lists in the same Google account.
- **Delete:** remove a task and its subtasks after confirming.

Click a task to open its editor and use the checkbox to change its completion
status. Board editor changes save automatically. If saving fails, your text stays
open so you can try again.

![Task editor with notes and a date](data/screenshots/editor-en_US.png)

### Get help with spelling

Spell checking works in text fields, including new tasks, titles, notes, list
names, and subtasks. Words with possible errors are underlined. Right-click to
see suggestions, ignore a word, add it to your personal dictionary, or choose
another language.

Your text changes only when you choose a suggestion. Spell checking works offline
when the dictionary is available on your system. Turn it on or off under
**Preferences → Writing → Check Spelling**.

## Use the board

**Board View** shows your Google Tasks and device lists as columns. Scroll sideways
to reach more columns or use the list selector when the window is narrow. Open
**Completed** in a column to load finished Google tasks, and use **Load more** to
retrieve additional pages. **List View** opens the original list interface.

Drag a column title to save its position. Drag a task by its handle to reorder it
in **My order** or move it to another list in the same Google account or on the
same device. Search by task title or notes across the board, and use the filter
button to narrow results. Completed Google tasks are searched as they are loaded.
The board checks Google Tasks on focus and every minute by default.
Change the interval in **Preferences → Synchronization**.

| Board shortcut | Action |
| --- | --- |
| `/` | Focus task search |
| `N` | Add a task in the focused column |
| `F2` | Edit the focused task title |
| `Space` | Complete or reopen the focused task |
| `Delete` | Delete the focused task with an undo window |
| `Ctrl+↑` / `Ctrl+↓` | Reorder the focused task |
| `Alt+←` / `Alt+→` | Move the focused task to a neighboring list in the same account |
| `Ctrl+←` / `Ctrl+→` | Reorder the focused column |

## Connect to Google Tasks

Google Tasks integration is optional. It requires GNOME Online Accounts (GOA)
to be installed and running on your host system; GOA is not included in the
Flatpak. Without GOA, you can still create and manage local lists and tasks
offline.

GTasks uses Google accounts added to GNOME **Online Accounts**. You authorize
access in your system settings; you do not need to enter your Google password
in GTasks.

1. Open **Settings → Online Accounts** in GNOME.
2. Add your Google account and complete the authorization.
3. Open GTasks or click the refresh button on the lists page.
4. Choose a list under your account in the **Google Tasks** section.

Changes to these lists are sent to your Google account and can be seen wherever
you use Google Tasks. Refreshing also brings in changes made outside GTasks.
In **Preferences**, choose whether to refresh when the app starts and how often
to check for changes while it is open.

If your account needs authorization again, check it in **Settings → Online
Accounts**, then try refreshing. This integration requires GNOME Online Accounts
and authorized access to Google Tasks.

### Use GTasks offline

| Where are your tasks? | What can you do without an internet connection? |
| --- | --- |
| **On This Device** | Create, view, edit, complete, move, and delete lists and tasks. |
| **Google Tasks** | View lists and tasks that have already been synchronized. Creating or changing items requires a connection. |

Local lists stay on your computer and are not automatically uploaded to Google.
GTasks does not move tasks between different accounts or between local lists and
Google. Changes to Google tasks are not queued for later: make those changes
while connected.

### Differences from the Google website

GTasks supports titles, notes, dates, subtasks, completion, moving, and deletion.
Some features from the Google website are not available here: stars, attachments,
editing recurring tasks, and scheduling a time. A task's date represents the
selected day, without a reminder at a specific time.

Tasks assigned through other Google services may have editing restrictions.
If deleting a task also affects it in its original service, GTasks explains
this in the confirmation.

## A layout that fits your window

The board scrolls horizontally in a wide window. On a narrow screen, use the
list selector to jump between columns. In list view, narrow windows show one
page at a time with a back button to return to your lists.

[View the narrow window screenshot](data/screenshots/compact-en_US.png).

## Make it your own

Open **Main Menu → Preferences** or press **Ctrl+,** to choose:

- Whether to refresh Google accounts when the app starts.
- The board refresh interval and the separate list-view refresh interval.
- Whether completed tasks appear alongside pending tasks.
- Whether to reopen the last selected list on startup.
- Whether spell checking is enabled.

Your preferences are saved for next time. The interface follows your system
language, with English, Thai, Brazilian Portuguese, Spanish, Simplified Chinese,
Hindi, Arabic, and French available. Dates follow your
regional format. List names and task text stay as you wrote them; you can choose
the dictionary language separately.

## Keyboard shortcuts

| Shortcut | Action |
| --- | --- |
| **Ctrl+Q** | Quit the app |
| **Ctrl+W** | Close the open dialog or window |
| **Ctrl+,** | Open preferences |
| **Ctrl+R** or **F5** | Refresh lists and tasks |
| **Ctrl+?** or **Ctrl+F1** | Show keyboard shortcuts |
| **F10** | Open the main menu on the lists page |
| **Alt+←** | Return to lists in a narrow window |
| **Esc** | Close a dialog or menu |

## Install from source

Install Flatpak and Flatpak Builder, then install the GNOME 51 runtime and SDK
from Flathub. Clone this repository and build the app for your user account.

```bash
flatpak install flathub org.gnome.Platform//51 org.gnome.Sdk//51
git clone https://github.com/janickle/gtasks_kanban.git
cd gtasks_kanban
flatpak-builder --user --install --force-clean build-dir io.github.rafatosta.gtasks.json
flatpak run io.github.rafatosta.gtasks/x86_64/master
```

The build downloads its declared dependencies. To use Google Tasks, configure
your Google account in GNOME Online Accounts as described above.

## Help and contribute

Found a problem or have a suggestion? Open an issue on the
[issue tracker](https://github.com/janickle/gtasks_kanban/issues), describing
what happened and what you expected. If you share screenshots, avoid including
personal information from your tasks or accounts.

To contribute code, translations, or packaging, see the
[technical documentation](docs/README.md) and the
[development guide](docs/08-desenvolvimento.md).

GTasks is free software, distributed under the [GPL-3.0-or-later license](LICENSE).

"""Settings window (GTK 3): opened from the panel icon, the Activity window, or `filejump-tray --settings`."""
import os
import re
import shutil
import subprocess
import threading

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

import fjbackup as fj  # noqa: E402
import fjcloud  # noqa: E402
from fjcloud import PasswordProtected  # noqa: E402

def in_background(work, done):
    """Run work() in a thread, then done(result, error) back on the GTK main loop."""
    def runner():
        try:
            result, error = work(), None
        except Exception as e:  # shown to the user, not raised
            result, error = None, e
        GLib.idle_add(lambda: done(result, error) and False)
    threading.Thread(target=runner, daemon=True).start()


def describe_pattern(p):
    """Plain-English meaning of an rclone exclude pattern."""
    anchored = p.startswith("/")
    body = p[1:] if anchored else p
    plain = not re.search(r"(?<!\\)[*?\[{]", body.removesuffix("/**").rstrip("/"))
    name = re.sub(r"\\(.)", r"\1", body.removesuffix("/**").rstrip("/"))
    if body.endswith("/**") or body.endswith("/"):
        if plain:
            return f"The folder {name}" if anchored else f"Every folder named {name}"
        return "Folders matching this pattern"
    if plain:
        return f"The file {name}" if anchored else f"Every file named {name}"
    if re.fullmatch(r"\*\.[\w.-]+", body):
        return f"Every file ending in {body[1:]}"
    return "Files matching this pattern"


def find_terminal():
    """(program, args before the command) for a terminal emulator, or None."""
    candidates = []
    if os.environ.get("TERMINAL"):
        candidates.append((os.environ["TERMINAL"], ["-e"]))
    candidates += [("x-terminal-emulator", ["-e"]), ("cosmic-term", ["-e"]), ("gnome-terminal", ["--"]),
                   ("kgx", ["-e"]), ("ptyxis", ["--"]), ("konsole", ["-e"]), ("xfce4-terminal", ["-x"]),
                   ("mate-terminal", ["-x"]), ("tilix", ["-e"]), ("kitty", []), ("alacritty", ["-e"]),
                   ("foot", []), ("wezterm", ["start", "--"]), ("xterm", ["-e"])]
    for prog, args in candidates:
        path = shutil.which(prog)
        if path:
            return path, args
    return None


class SettingsWindow(Gtk.Window):
    def __init__(self, on_saved=None):
        super().__init__(title=f"{fj.APP_NAME} Settings")
        fj.load_config()
        self.on_saved = on_saved
        self.set_default_size(760, 640)
        self.set_icon_name("filejump-backup")
        self.connect("delete-event", self._on_close_request)

        self.password_command = fj.PASSWORD_COMMAND
        self.backend = fj.cloud()
        self.ex_lines = fj.read_exclude_file()
        self.never_delete = list(fj.NEVER_DELETE)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(outer)
        self.notebook = Gtk.Notebook()
        outer.pack_start(self.notebook, True, True, 0)
        for title, build in (("General", self._general_page), ("Exclusions", self._exclusions_page),
                             ("Schedule", self._schedule_page), ("Password & account", self._password_page),
                             ("Advanced", self._advanced_page)):
            page = build()
            page.set_border_width(18)
            scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
            scroller.add(page)
            self.notebook.append_page(scroller, Gtk.Label(label=title))

        bar = Gtk.Box(spacing=8, margin=12)
        self.status = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        bar.pack_start(self.status, True, True, 0)
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda _b: self._on_close_request())
        self.save_button = Gtk.Button(label="Save")
        self.save_button.get_style_context().add_class("suggested-action")
        self.save_button.connect("clicked", self._save)
        bar.pack_end(self.save_button, False, False, 0)
        bar.pack_end(cancel, False, False, 0)
        outer.pack_start(Gtk.Separator(), False, False, 0)
        outer.pack_start(bar, False, False, 0)

        self.initial = self._collect()
        self.initial_ex = list(self.ex_lines)
        self._load_remotes()
        self._refresh_password_status()

    # ---------- layout helpers ----------

    @staticmethod
    def _heading(text, first=False):
        label = Gtk.Label(xalign=0)
        label.set_markup(f"<b>{GLib.markup_escape_text(text)}</b>")
        if not first:
            label.set_margin_top(14)
        return label

    @staticmethod
    def _help(text):
        label = Gtk.Label(label=text, xalign=0, wrap=True, max_width_chars=80)
        label.get_style_context().add_class("dim-label")
        label.set_attributes(Pango.AttrList.from_string("0 -1 scale 0.9"))
        return label

    @staticmethod
    def _grid():
        return Gtk.Grid(column_spacing=12, row_spacing=8, margin_top=6)

    @staticmethod
    def _add_row(grid, row, label, widget, help_text=None):
        lab = Gtk.Label(label=label, xalign=0)
        grid.attach(lab, 0, row, 1, 1)
        widget.set_hexpand(True)
        grid.attach(widget, 1, row, 1, 1)
        if help_text:
            h = SettingsWindow._help(help_text)
            grid.attach(h, 1, row + 1, 1, 1)
            return row + 2
        return row + 1

    @staticmethod
    def _spin(lo, hi, value, digits=0, step=1):
        sb = Gtk.SpinButton.new_with_range(lo, hi, step)
        sb.set_digits(digits)
        sb.set_value(value)
        sb.set_hexpand(False)
        return sb

    def _message(self, text, secondary="", kind=Gtk.MessageType.INFO):
        d = Gtk.MessageDialog(transient_for=self, modal=True, message_type=kind, buttons=Gtk.ButtonsType.OK, text=text)
        if secondary:
            d.format_secondary_text(secondary)
        d.run()
        d.destroy()

    def _confirm(self, text, secondary, ok_label):
        d = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                              buttons=Gtk.ButtonsType.NONE, text=text)
        d.format_secondary_text(secondary)
        d.add_buttons("Cancel", Gtk.ResponseType.CANCEL, ok_label, Gtk.ResponseType.OK)
        answer = d.run() == Gtk.ResponseType.OK
        d.destroy()
        return answer

    def _pick(self, title, folder=True):
        action = Gtk.FileChooserAction.SELECT_FOLDER if folder else Gtk.FileChooserAction.OPEN
        d = Gtk.FileChooserDialog(title=title, transient_for=self, action=action)
        d.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Select", Gtk.ResponseType.ACCEPT)
        d.set_current_folder(self._source())
        path = d.get_filename() if d.run() == Gtk.ResponseType.ACCEPT else None
        d.destroy()
        return path

    def _source(self):
        return self.source.get_filename() or fj.HOME

    def _rel_to_source(self, path):
        src = self._source().rstrip("/")
        path = os.path.abspath(path)
        return path[len(src) + 1:] if path.startswith(src + "/") else None

    # ---------- General ----------

    def _general_page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.pack_start(self._heading("What to back up", first=True), False, False, 0)
        g = self._grid()
        self.source = Gtk.FileChooserButton(title="Folder to back up", action=Gtk.FileChooserAction.SELECT_FOLDER)
        self.source.set_filename(fj.HOME)
        self._add_row(g, 0, "Folder", self.source)
        box.pack_start(g, False, False, 0)

        box.pack_start(self._heading("Where it goes"), False, False, 0)
        g = self._grid()
        self.provider = Gtk.ComboBoxText()
        for p in fjcloud.all_providers():
            self.provider.append(p.name, p.display_name)
        self.provider.set_active_id(self.backend.provider.name)
        r = self._add_row(g, 0, "Cloud service", self.provider)
        self.provider_help = self._help(self.backend.provider.setup_help)
        self.provider_help.set_selectable(True)
        g.attach(self.provider_help, 1, r, 1, 1)
        r += 1
        remote, _ = self.backend.split_location(fj.REMOTE)
        self.remote = Gtk.ComboBoxText.new_with_entry()
        self.remote.get_child().set_text(remote)
        self.remote_note = self._help("Loading your accounts…")
        r = self._add_row(g, r, "Account (rclone remote)", self.remote)
        g.attach(self.remote_note, 1, r, 1, 1)
        r += 1
        self.dest = Gtk.Entry(text=self._folder_of(fj.REMOTE, remote))
        r = self._add_row(g, r, "Backup folder", self.dest, "Your files, as of the last sync.")
        self.archive = Gtk.Entry(text=self._folder_of(fj.ARCHIVE_ROOT, remote))
        r = self._add_row(g, r, "Versions folder", self.archive,
                          "Older versions of changed files, and deleted files, in one folder per day.")
        self.cloud_only = Gtk.Entry(text=self._folder_of(fj.CLOUD_ONLY, remote))
        r = self._add_row(g, r, "Online-only folder", self.cloud_only, "Files you free up space for.")
        self.cloud_name = Gtk.Entry(text=fj.CLOUD_NAME)
        self._add_row(g, r, "Call it", self.cloud_name, "The name used in messages, e.g. “stored online in FileJump”.")
        box.pack_start(g, False, False, 0)

        box.pack_start(self._heading("Never delete from the backup"), False, False, 0)
        box.pack_start(self._help("Deleting a file in these folders never deletes it from the backup "
                                  "(e.g. photos you clear off the computer to save space)."), False, False, 0)
        self.keep_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.keep_list.get_style_context().add_class("frame")
        self.keep_list.set_margin_top(6)
        box.pack_start(self.keep_list, False, False, 0)
        add = Gtk.Button(label="Add folder…", halign=Gtk.Align.START, margin_top=6)
        add.connect("clicked", self._add_keep)
        box.pack_start(add, False, False, 0)
        self._render_keep()
        self.provider.connect("changed", self._provider_changed)
        return box

    def _folder_of(self, value, remote):
        r, folder = self.backend.split_location(value)
        return folder if r == remote else value

    def _provider_changed(self, _combo):
        old = self.backend.provider
        self.backend = fjcloud.create_backend(fj, self.provider.get_active_id())
        new = self.backend.provider
        self.provider_help.set_text(new.setup_help)
        if self.cloud_name.get_text().strip() in ("", old.default_cloud_name(), fj.CLOUD_NAME):
            self.cloud_name.set_text(new.default_cloud_name())
        self._load_remotes()
        self._refresh_password_status()

    def _render_keep(self):
        for child in self.keep_list.get_children():
            self.keep_list.remove(child)
        if not self.never_delete:
            self.keep_list.add(Gtk.ListBoxRow(child=self._help("  None: deleting a file anywhere also removes it "
                                                              "from the backup (it stays in the version history).")))
        for rel in self.never_delete:
            row = Gtk.Box(spacing=8, margin=6)
            row.pack_start(Gtk.Label(label=rel, xalign=0), True, True, 0)
            btn = Gtk.Button.new_from_icon_name("list-remove-symbolic", Gtk.IconSize.BUTTON)
            btn.set_tooltip_text("Remove")
            btn.connect("clicked", lambda _b, r=rel: (self.never_delete.remove(r), self._render_keep()))
            row.pack_end(btn, False, False, 0)
            self.keep_list.add(row)
        self.keep_list.show_all()

    def _add_keep(self, _b):
        path = self._pick("Folder whose deletions are never copied to the backup")
        if not path:
            return
        rel = self._rel_to_source(path)
        if not rel:
            self._message("Pick a folder inside the folder you back up.", self._source(), Gtk.MessageType.WARNING)
        elif "," in rel:
            self._message("That folder's name contains a comma, which this setting can't hold.",
                          kind=Gtk.MessageType.WARNING)
        elif rel not in self.never_delete:
            self.never_delete.append(rel)
            self._render_keep()

    def _load_remotes(self):
        backend, command = self.backend, self.password_command

        def done(accounts, error):
            if backend is not self.backend:
                return  # the service was changed meanwhile
            if error:
                self.remote_note.set_text(f"Couldn't list your accounts ({error}). You can type one.")
                return
            current = self.remote.get_child().get_text()
            self.remote.remove_all()
            likely = [n for n, kind in accounts if backend.provider.matches(kind)]
            for name in likely + [n for n, _ in accounts if n not in likely]:
                self.remote.append_text(name)
            self.remote.get_child().set_text(current or (likely or [n for n, _ in accounts] or [""])[0])
            hint = f" {backend.provider.display_name} ones are listed first." if likely and len(accounts) > 1 else ""
            self.remote_note.set_text("Add accounts in Password & account > Open rclone config." + hint)
        in_background(lambda: backend.accounts(password_command=command), done)

    # ---------- Exclusions ----------

    def _exclusions_page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.pack_start(self._heading("Don't back up", first=True), False, False, 0)
        box.pack_start(self._help(
            "Anything matching these is never uploaded. Files already in the backup that you exclude move to the "
            "version history at the next nightly backup. You can also right-click a file or folder in Files and "
            "choose “Don't back up”."), False, False, 0)

        self.ex_store = Gtk.ListStore(str, str, int)
        self.ex_view = Gtk.TreeView(model=self.ex_store, headers_visible=True)
        for i, title in enumerate(("Pattern", "What it excludes")):
            cell = Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.MIDDLE)
            col = Gtk.TreeViewColumn(title, cell, text=i)
            col.set_resizable(True)
            col.set_expand(True)
            self.ex_view.append_column(col)
        self.ex_view.get_selection().set_mode(Gtk.SelectionMode.MULTIPLE)
        scroller = Gtk.ScrolledWindow()
        scroller.set_min_content_height(260)
        scroller.get_style_context().add_class("frame")
        scroller.add(self.ex_view)
        box.pack_start(scroller, True, True, 0)

        buttons = Gtk.Box(spacing=6)
        for label, handler in (("Exclude a folder…", self._ex_folder), ("Exclude a file…", self._ex_file),
                               ("Add a pattern…", self._ex_pattern)):
            b = Gtk.Button(label=label)
            b.connect("clicked", handler)
            buttons.pack_start(b, False, False, 0)
        remove = Gtk.Button(label="Remove")
        remove.connect("clicked", self._ex_remove)
        buttons.pack_end(remove, False, False, 0)
        box.pack_start(buttons, False, False, 0)

        box.pack_start(self._heading("Check a file or folder"), False, False, 0)
        self.ex_test = Gtk.Entry(placeholder_text="e.g. ~/Videos/big.iso or Projects/app/node_modules")
        self.ex_test.connect("changed", lambda _e: self._ex_check())
        box.pack_start(self.ex_test, False, False, 0)
        self.ex_result = Gtk.Label(xalign=0, wrap=True)
        box.pack_start(self.ex_result, False, False, 0)
        always = "The app's own logs and state are always excluded."
        mounts = fj.other_mounts()
        if mounts:
            always += (" So are drives mounted here from elsewhere (network shares, cloud drives, RAM disks): "
                       + ", ".join(f"~/{rel}" for rel, _ in mounts) + ".")
        box.pack_start(self._help(always), False, False, 6)
        self._render_excludes()
        return box

    def _render_excludes(self):
        self.ex_store.clear()
        for i, line in enumerate(self.ex_lines):
            p = line.strip()
            if p and p[0] not in "#;":
                self.ex_store.append([p, describe_pattern(p), i])
        self._ex_check()

    def _append_exclude(self, pattern):
        if any(ln.strip() == pattern for ln in self.ex_lines):
            return
        if not any(ln.strip() == "# Excluded from the right-click menu or Settings" for ln in self.ex_lines):
            self.ex_lines += ["", "# Excluded from the right-click menu or Settings"]
        self.ex_lines.append(pattern)
        self._render_excludes()

    def _ex_folder(self, _b):
        path = self._pick("Folder not to back up")
        rel = path and self._rel_to_source(path)
        if path and not rel:
            self._message("Pick a folder inside the folder you back up.", self._source(), Gtk.MessageType.WARNING)
        elif rel:
            self._append_exclude(f"/{fj.glob_escape(rel)}/**")

    def _ex_file(self, _b):
        path = self._pick("File not to back up", folder=False)
        rel = path and self._rel_to_source(path)
        if path and not rel:
            self._message("Pick a file inside the folder you back up.", self._source(), Gtk.MessageType.WARNING)
        elif rel:
            self._append_exclude(f"/{fj.glob_escape(rel)}")

    def _ex_pattern(self, _b):
        d = Gtk.Dialog(title="Add a pattern", transient_for=self, modal=True)
        d.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Add", Gtk.ResponseType.OK)
        d.set_default_response(Gtk.ResponseType.OK)
        area = d.get_content_area()
        area.set_spacing(8)
        area.set_border_width(12)
        entry = Gtk.Entry(activates_default=True, placeholder_text="*.iso")
        meaning = self._help("")
        entry.connect("changed", lambda e: meaning.set_text(describe_pattern(e.get_text().strip())
                                                             if e.get_text().strip() else ""))
        area.pack_start(entry, False, False, 0)
        area.pack_start(meaning, False, False, 0)
        area.pack_start(self._help(
            "Examples:\n"
            "  *.iso                any file ending in .iso, anywhere\n"
            "  node_modules/**      every folder called node_modules\n"
            "  /Videos/Raw/**       the folder Videos/Raw at the top of your backup\n"
            "  /Downloads/*.zip     zip files directly in Downloads\n"
            "* matches within a name, ** matches across folders. A leading / means “from the top”."),
            False, False, 0)
        d.show_all()
        while d.run() == Gtk.ResponseType.OK:
            p = entry.get_text().strip()
            if p and "\n" not in p and p[0] not in "#;":
                self._append_exclude(p)
                break
        d.destroy()

    def _ex_remove(self, _b):
        model, paths = self.ex_view.get_selection().get_selected_rows()
        drop = {model[p][2] for p in paths}
        if drop:
            self.ex_lines = [ln for i, ln in enumerate(self.ex_lines) if i not in drop]
            self._render_excludes()

    def _ex_check(self):
        text = self.ex_test.get_text().strip() if hasattr(self, "ex_test") else ""
        if not text:
            self.ex_result.set_text("")
            return
        src = self._source().rstrip("/")
        path = os.path.abspath(os.path.expanduser(text)) if text.startswith(("/", "~")) else os.path.join(src, text)
        rel = path[len(src) + 1:] if path.startswith(src + "/") else None
        if not rel:
            self.ex_result.set_text(f"Not in the backed-up folder ({src}).")
            return
        hit = fj.Excludes(lines=self.ex_lines).which_pattern(rel.rstrip("/"), is_dir=os.path.isdir(path))
        self.ex_result.set_markup(
            f"<span foreground='#c0392b'>Not backed up</span>: excluded by <tt>{GLib.markup_escape_text(hit)}</tt>"
            if hit else "<span foreground='#27ae60'>Backed up</span>: no exclusion matches it.")

    # ---------- Schedule ----------

    def _schedule_page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.pack_start(self._heading("When", first=True), False, False, 0)
        g = self._grid()
        hh, mm = (int(x) for x in fj.NIGHTLY_TIME.split(":")) if re.fullmatch(r"\d\d:\d\d", fj.NIGHTLY_TIME) else (2, 0)
        timebox = Gtk.Box(spacing=4)
        self.hour, self.minute = self._spin(0, 23, hh), self._spin(0, 59, mm)
        for sb in (self.hour, self.minute):
            sb.connect("output", lambda s: s.set_text(f"{s.get_value_as_int():02d}") or True)
            sb.set_width_chars(3)
        timebox.pack_start(self.hour, False, False, 0)
        timebox.pack_start(Gtk.Label(label=":"), False, False, 0)
        timebox.pack_start(self.minute, False, False, 0)
        r = self._add_row(g, 0, "Nightly full backup at", timebox,
                          "Uploads changes, removes deleted files from the backup (keeping them as versions) and "
                          "refreshes the badges. If the computer is off then, it runs at the next start-up.")
        self.quick = self._spin(0, 1440, fj.QUICK_SYNC_MINUTES)
        r = self._add_row(g, r, "Upload changed files every (minutes)", self.quick, "0 = only the nightly backup.")
        self.wait = self._spin(0, 24, fj.NIGHTLY_WAIT_HOURS, digits=1, step=0.5)
        self._add_row(g, r, "If a sync is still running, wait up to (hours)", self.wait,
                      "0 = as long as it takes: it runs as soon as the sync finishes. Otherwise it skips that night.")
        box.pack_start(g, False, False, 0)

        box.pack_start(self._heading("How long to keep things"), False, False, 0)
        g = self._grid()
        self.keep_days = self._spin(1, 36500, fj.KEEP_VERSIONS_DAYS)
        r = self._add_row(g, 0, "Older versions and deleted files (days)", self.keep_days)
        self.log_days = self._spin(1, 3650, fj.KEEP_LOGS_DAYS)
        self._add_row(g, r, "Backup logs (days)", self.log_days)
        box.pack_start(g, False, False, 0)
        return box

    # ---------- Password & account ----------

    def _password_page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.pw_status = Gtk.Label(label="Checking…", xalign=0, wrap=True)
        self.pw_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        outer_box, box = box, self.pw_section
        outer_box.pack_start(self._heading("rclone config password", first=True), False, False, 0)
        outer_box.pack_start(box, False, False, 0)
        box.pack_start(self.pw_status, False, False, 0)
        box.pack_start(self._help(
            "If your rclone config is encrypted, backups need its password to run while you're away. Type it here "
            "to store it: it's checked with rclone first, then kept encrypted with a GPG key that only exists on "
            "this computer. Do this again whenever you change the password."), False, False, 0)
        g = self._grid()
        self.pw1 = Gtk.Entry(visibility=False, input_purpose=Gtk.InputPurpose.PASSWORD)
        self.pw2 = Gtk.Entry(visibility=False, input_purpose=Gtk.InputPurpose.PASSWORD, activates_default=False)
        r = self._add_row(g, 0, "Password", self.pw1)
        r = self._add_row(g, r, "Again", self.pw2)
        self.pw_button = Gtk.Button(label="Check and store", halign=Gtk.Align.START)
        self.pw_button.connect("clicked", self._store_password)
        self.pw2.connect("activate", self._store_password)
        g.attach(self.pw_button, 1, r, 1, 1)
        box.pack_start(g, False, False, 0)

        exp = Gtk.Expander(label="Use a command instead (password manager)", margin_top=6)
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=6)
        self.pw_command = Gtk.Entry(text=self.password_command, placeholder_text="e.g. pass show rclone")
        inner.pack_start(self.pw_command, False, False, 0)
        inner.pack_start(self._help("A command that prints the password. Saved with the Save button."), False, False, 0)
        exp.add(inner)
        box.pack_start(exp, False, False, 0)
        box = outer_box

        box.pack_start(self._heading("Cloud account"), False, False, 0)
        box.pack_start(self._help(
            "Your cloud login (user name, password, app token) lives in rclone's own config. Open rclone to change "
            "it, add a remote, or change the config password (then store the new one above)."), False, False, 0)
        open_rclone = Gtk.Button(label="Open rclone config in a terminal…", halign=Gtk.Align.START)
        open_rclone.connect("clicked", self._open_rclone_config)
        box.pack_start(open_rclone, False, False, 0)

        box.pack_start(self._heading("Test"), False, False, 0)
        test = Gtk.Button(label="Test the saved settings", halign=Gtk.Align.START)
        test.connect("clicked", self._run_check)
        box.pack_start(test, False, False, 0)
        self.check_out = Gtk.Label(xalign=0, wrap=True, selectable=True)
        self.check_out.set_attributes(Pango.AttrList.from_string("0 -1 family monospace"))
        box.pack_start(self.check_out, False, False, 0)
        return box

    def _refresh_password_status(self):
        command, backend = self.password_command, self.backend
        protected = isinstance(backend, PasswordProtected)
        for w in self.pw_section.get_children()[1:]:  # keep the status line, hide the rest if not needed
            w.set_no_show_all(not protected)
            w.set_visible(protected)
        if not protected:
            self.pw_status.set_text(f"{backend.provider.display_name} doesn't use a stored password here.")
            return

        def work():
            encrypted = backend.needs_password()
            return encrypted, (backend.password_works(command) if command else False)

        def done(result, error):
            if backend is not self.backend:
                return
            if error:
                self.pw_status.set_text(f"Couldn't check: {error}")
                return
            encrypted, works = result
            if not encrypted:
                text = "Your rclone config isn't encrypted, so no password is needed."
            elif works:
                text = "✓ Your rclone config is encrypted, and the stored password works."
            else:
                text = "✗ Your rclone config is encrypted, but no working password is stored. Backups can't run."
            self.pw_status.set_text(text)
        in_background(work, done)

    def _store_password(self, _w):
        pw, again = self.pw1.get_text(), self.pw2.get_text()
        if not pw:
            self._message("Type the password first.", kind=Gtk.MessageType.WARNING)
            return
        if pw != again:
            self._message("The two passwords don't match.", kind=Gtk.MessageType.WARNING)
            return
        self.pw_button.set_sensitive(False)
        self.pw_status.set_text("Checking the password with rclone…")

        backend = self.backend

        def work():
            if not backend.verify_password(pw):
                raise RuntimeError("That password doesn't unlock your rclone config, so it wasn't stored.")
            return backend.store_password(pw)

        def done(command, error):
            self.pw_button.set_sensitive(True)
            if error:
                self.pw_status.set_text(f"✗ {error}")
                return
            self.pw1.set_text("")
            self.pw2.set_text("")
            self.password_command = command
            self.pw_command.set_text(command)
            fj.save_config({("rclone", "password_command"): command})  # takes effect now, Save or not
            self.initial[("rclone", "password_command")] = command
            self._refresh_password_status()
            self._message("Password stored.", "Backups will use it from now on.")
        in_background(work, done)

    def _open_rclone_config(self, _b):
        editor = self.backend.account_editor(self.password_command) if isinstance(
            self.backend, PasswordProtected) else None
        if editor is None:
            self._message("Nothing to open", f"{self.backend.provider.display_name} accounts are set up elsewhere.")
            return
        term = find_terminal()
        if not term:
            self._message("No terminal program found.", "Run `rclone config` in a terminal yourself.",
                          Gtk.MessageType.WARNING)
            return
        argv, env = editor
        prog, args = term
        subprocess.Popen([prog, *args, *argv], env=env, start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _run_check(self, _b):
        if self._collect() != self.initial or self.ex_lines != self.initial_ex:
            self.check_out.set_text("You have unsaved changes; this tests what's saved.\n")
        else:
            self.check_out.set_text("")
        self.check_out.set_text(self.check_out.get_text() + "Testing…")

        def work():
            r = subprocess.run([os.path.join(fj.BINDIR, "filejump"), "check"], capture_output=True, text=True,
                               timeout=180, stdin=subprocess.DEVNULL)
            return (r.stdout + r.stderr).strip()

        def done(out, error):
            prefix = self.check_out.get_text().removesuffix("Testing…")
            self.check_out.set_text(prefix + (out if not error else f"Couldn't run the test: {error}"))
        in_background(work, done)

    # ---------- Advanced ----------

    def _advanced_page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.pack_start(self._heading("Speed", first=True), False, False, 0)
        g = self._grid()
        self.transfers = self._spin(1, 256, fj.TRANSFERS)
        r = self._add_row(g, 0, "Files uploaded at once", self.transfers,
                          "More is faster on a fast connection; some providers limit it.")
        self.checkers = self._spin(1, 512, fj.CHECKERS)
        self._add_row(g, r, "Files checked at once", self.checkers)
        box.pack_start(g, False, False, 0)

        box.pack_start(self._heading("Live progress"), False, False, 0)
        g = self._grid()
        self.port = self._spin(0, 65535, fj.RC_PORT)
        self._add_row(g, 0, "Local port", self.port,
                      "Used only while uploading, on this computer only. 0 turns live progress off.")
        box.pack_start(g, False, False, 0)

        box.pack_start(self._heading("Files and programs"), False, False, 0)
        g = self._grid()
        cfg = fj.load_config()  # raw values, so ~ stays ~
        self.rclone_prog = Gtk.Entry(text=cfg["rclone"]["rclone"])
        r = self._add_row(g, 0, "rclone program", self.rclone_prog)
        self.rclone_conf = Gtk.Entry(text=cfg["rclone"]["config_file"], placeholder_text="rclone's usual one")
        r = self._add_row(g, r, "rclone config file", self.rclone_conf)
        self.excludes_file = Gtk.Entry(text=cfg["backup"]["excludes_file"])
        r = self._add_row(g, r, "Exclude list file", self.excludes_file)
        self.state_dir = Gtk.Entry(text=cfg["paths"]["state_dir"])
        r = self._add_row(g, r, "State folder", self.state_dir)
        self.log_dir = Gtk.Entry(text=cfg["paths"]["log_dir"])
        self._add_row(g, r, "Log folder", self.log_dir)
        box.pack_start(g, False, False, 0)
        return box

    # ---------- save ----------

    def _collect(self):
        remote = self.remote.get_child().get_text().strip()
        join = self.backend.join_location
        return {
            ("backup", "provider"): self.provider.get_active_id() or "rclone",
            ("backup", "source"): self._source(),
            ("backup", "remote"): join(remote, self.dest.get_text()),
            ("backup", "archive"): join(remote, self.archive.get_text()),
            ("backup", "cloud_only"): join(remote, self.cloud_only.get_text()),
            ("backup", "never_delete"): ", ".join(self.never_delete),
            ("backup", "excludes_file"): self.excludes_file.get_text().strip(),
            ("backup", "keep_versions_days"): str(self.keep_days.get_value_as_int()),
            ("schedule", "nightly_time"): f"{self.hour.get_value_as_int():02d}:{self.minute.get_value_as_int():02d}",
            ("schedule", "quick_sync_minutes"): str(self.quick.get_value_as_int()),
            ("schedule", "nightly_wait_hours"): f"{self.wait.get_value():g}",
            ("rclone", "rclone"): self.rclone_prog.get_text().strip() or "rclone",
            ("rclone", "config_file"): self.rclone_conf.get_text().strip(),
            ("rclone", "password_command"): self.pw_command.get_text().strip(),
            ("rclone", "transfers"): str(self.transfers.get_value_as_int()),
            ("rclone", "checkers"): str(self.checkers.get_value_as_int()),
            ("app", "cloud_name"): self.cloud_name.get_text().strip(),
            ("app", "live_progress_port"): str(self.port.get_value_as_int()),
            ("paths", "state_dir"): self.state_dir.get_text().strip(),
            ("paths", "log_dir"): self.log_dir.get_text().strip(),
            ("paths", "keep_logs_days"): str(self.log_days.get_value_as_int()),
        }

    def _save(self, _b):
        values = self._collect()
        if not self.backend.split_location(values[("backup", "remote")])[0]:
            self.notebook.set_current_page(0)
            self._message("Choose an account to back up to.", kind=Gtk.MessageType.WARNING)
            return
        if values[("backup", "remote")] != self.initial[("backup", "remote")] and not self._confirm(
                "Change where the backup goes?",
                "The next backup uploads everything again to the new folder. Nothing in the old one is deleted.",
                "Change it"):
            return
        old_text = open(fj.CONFIG_FILE, encoding="utf-8").read() if os.path.exists(fj.CONFIG_FILE) else None
        fj.save_config(values)
        problems = fj.config_problems()
        if problems:  # put the old file back
            if old_text is None:
                os.remove(fj.CONFIG_FILE)
            else:
                with open(fj.CONFIG_FILE, "w", encoding="utf-8") as f:
                    f.write(old_text)
            fj.load_config()
            self._message("These settings can't be saved yet", "\n".join(problems), Gtk.MessageType.WARNING)
            return
        if self.ex_lines != self.initial_ex or values[("backup", "excludes_file")] != \
                self.initial[("backup", "excludes_file")]:
            fj.write_exclude_file(self.ex_lines)

        schedule_keys = [("schedule", "nightly_time"), ("schedule", "quick_sync_minutes"), ("backup", "source")]
        if any(values[k] != self.initial[k] for k in schedule_keys):
            self.status.set_text("Updating the schedule…")
            self.save_button.set_sensitive(False)

            def work():
                r = subprocess.run([os.path.join(fj.BINDIR, "filejump"), "install-units"], capture_output=True,
                                   text=True, timeout=60, stdin=subprocess.DEVNULL)
                if r.returncode != 0:
                    raise RuntimeError((r.stderr or r.stdout).strip())

            def done(_r, error):
                self.save_button.set_sensitive(True)
                if error:
                    self._message("Saved, but the schedule couldn't be updated", str(error), Gtk.MessageType.WARNING)
                self._finish_save()
            in_background(work, done)
        else:
            self._finish_save()

    def _finish_save(self):
        self.initial, self.initial_ex = self._collect(), list(self.ex_lines)
        if self.on_saved:
            self.on_saved()
        self.destroy()

    def _on_close_request(self, *_a):
        changed = self._collect() != self.initial or self.ex_lines != self.initial_ex
        if not changed or self._confirm("Discard your changes?", "They haven't been saved.", "Discard"):
            self.destroy()
        return True

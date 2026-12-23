import ipaddress
import json
import os
import queue
import socket
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from artnet_sender import __version__ as APP_VERSION
from artnet_sender.updater import (
    UpdateError,
    download_executable,
    fetch_latest_release,
    is_frozen_executable,
    is_newer_version,
    launch_windows_updater,
)


MAX_UNIVERSE = 32767
MIN_CHANNEL = 1
MAX_CHANNEL = 512
MAX_DMX_VALUE = 255
DEFAULT_FADER_NAME = "Fader"
DEFAULT_PAGE_NAME = "Page 1"


def next_fader_address(universe, channel):
    if channel < MAX_CHANNEL:
        return universe, channel + 1
    if universe < MAX_UNIVERSE:
        return universe + 1, MIN_CHANNEL
    return MAX_UNIVERSE, MAX_CHANNEL


def format_download_progress(version, downloaded, total):
    dl_mb = downloaded / (1024 * 1024)
    if total and total > 0:
        total_mb = total / (1024 * 1024)
        percent = min(100, int(downloaded * 100 / total))
        return f"Downloading v{version}... {dl_mb:.1f} / {total_mb:.1f} MB ({percent}%)"
    return f"Downloading v{version}... {dl_mb:.1f} MB"


def validate_ipv4(ip):
    cleaned = ip.strip()
    try:
        return str(ipaddress.IPv4Address(cleaned))
    except ipaddress.AddressValueError as exc:
        raise ValueError(f"Invalid IPv4 address: {cleaned or '(empty)'}") from exc


def validate_int_range(value, name, min_value, max_value):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer.")
    if not (min_value <= value <= max_value):
        raise ValueError(f"{name} must be between {min_value} and {max_value}.")
    return value


def _parse_fader_list(raw_faders, prefix="faders"):
    if not isinstance(raw_faders, list):
        raise ValueError(f"'{prefix}' must be a list.")

    faders = []
    for index, item in enumerate(raw_faders):
        if not isinstance(item, dict):
            raise ValueError(f"{prefix}[{index}] must be an object.")

        unknown_item = set(item.keys()) - {"name", "universe", "channel", "value"}
        if unknown_item:
            raise ValueError(
                f"{prefix}[{index}] has unknown key(s): {', '.join(sorted(unknown_item))}"
            )

        if "channel" not in item:
            raise ValueError(f"{prefix}[{index}]: 'channel' is required.")

        raw_name = item.get("name", DEFAULT_FADER_NAME)
        if not isinstance(raw_name, str):
            raise ValueError(f"{prefix}[{index}].name must be a string.")
        name = raw_name.strip() or DEFAULT_FADER_NAME

        universe = validate_int_range(
            item.get("universe", 0),
            f"{prefix}[{index}].universe",
            0,
            MAX_UNIVERSE,
        )
        channel = validate_int_range(
            item["channel"],
            f"{prefix}[{index}].channel",
            MIN_CHANNEL,
            MAX_CHANNEL,
        )
        value = validate_int_range(
            item.get("value", 0),
            f"{prefix}[{index}].value",
            0,
            MAX_DMX_VALUE,
        )
        faders.append((name, universe, channel, value))

    return faders


def parse_state_data(data):
    """Validate and normalize imported JSON state into (target_ip, page_specs)."""
    if not isinstance(data, dict):
        raise ValueError("JSON root must be an object.")

    unknown_root = set(data.keys()) - {"target_ip", "pages", "faders"}
    if unknown_root:
        raise ValueError(f"Unknown key(s) in root: {', '.join(sorted(unknown_root))}")

    raw_ip = data.get("target_ip", "127.0.0.1")
    if not isinstance(raw_ip, str):
        raise ValueError("target_ip must be a string.")
    target_ip = validate_ipv4(raw_ip)

    has_pages = "pages" in data
    has_faders = "faders" in data

    if has_pages and has_faders:
        raise ValueError("Specify either 'pages' or 'faders', not both.")
    if not has_pages and not has_faders:
        raise ValueError("'pages' (or 'faders') is required.")

    if has_faders:
        return target_ip, [(DEFAULT_PAGE_NAME, _parse_fader_list(data["faders"], "faders"))]

    raw_pages = data["pages"]
    if not isinstance(raw_pages, list):
        raise ValueError("'pages' must be a list.")
    if not raw_pages:
        raise ValueError("'pages' must contain at least one page.")

    pages = []
    for index, page_item in enumerate(raw_pages):
        if not isinstance(page_item, dict):
            raise ValueError(f"pages[{index}] must be an object.")

        unknown_page = set(page_item.keys()) - {"name", "faders"}
        if unknown_page:
            raise ValueError(
                f"pages[{index}] has unknown key(s): {', '.join(sorted(unknown_page))}"
            )

        default_name = f"Page {index + 1}"
        raw_page_name = page_item.get("name", default_name)
        if not isinstance(raw_page_name, str):
            raise ValueError(f"pages[{index}].name must be a string.")
        page_name = raw_page_name.strip() or default_name

        if "faders" not in page_item:
            raise ValueError(f"pages[{index}]: 'faders' is required.")

        page_faders = _parse_fader_list(page_item["faders"], f"pages[{index}].faders")
        pages.append((page_name, page_faders))

    return target_ip, pages


def load_state_file(path):
    with open(path, "r", encoding="utf-8") as file:
        data = json.load(file)
    return parse_state_data(data)


def build_state_data(target_ip, pages):
    return {
        "target_ip": validate_ipv4(target_ip),
        "pages": [
            {
                "name": page["name"],
                "faders": [dict(fader) for fader in page["faders"]],
            }
            for page in pages
        ],
    }


def save_state_file(path, target_ip, pages):
    data = build_state_data(target_ip, pages)
    with open(path, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
        file.write("\n")


# =========================
# Art-Net Sender
# =========================

class ArtNetSender:
    PORT = 6454

    def __init__(self):
        self.target_ip = "127.0.0.1"
        self.last_error = None

        self.sock = socket.socket(
            socket.AF_INET,
            socket.SOCK_DGRAM
        )

        self.universes = {}
        self.lock = threading.Lock()

        self.running = True

        self.thread = threading.Thread(
            target=self._send_loop,
            daemon=True
        )

        self.thread.start()

    def set_ip(self, ip):
        validated = validate_ipv4(ip)

        with self.lock:
            self.target_ip = validated
            self.last_error = None

        return validated

    def load_state(self, target_ip, faders):
        validated = validate_ipv4(target_ip)
        new_universes = {}

        for universe, channel, value in faders:
            if not (0 <= universe <= MAX_UNIVERSE):
                continue
            if not (MIN_CHANNEL <= channel <= MAX_CHANNEL):
                continue

            clamped = max(0, min(MAX_DMX_VALUE, value))
            if universe not in new_universes:
                new_universes[universe] = bytearray(512)
            new_universes[universe][channel - 1] = clamped

        with self.lock:
            self.target_ip = validated
            self.last_error = None
            self.universes = new_universes

        return validated

    def get_status(self):
        with self.lock:
            return self.target_ip, self.last_error

    def set_value(self, universe, channel, value):
        if not (0 <= universe <= MAX_UNIVERSE):
            return

        if not (MIN_CHANNEL <= channel <= MAX_CHANNEL):
            return

        value = max(0, min(MAX_DMX_VALUE, value))

        with self.lock:
            if universe not in self.universes:
                self.universes[universe] = bytearray(512)

            self.universes[universe][channel - 1] = value

    def make_packet(self, universe, dmx):

        packet = bytearray()

        packet.extend(b"Art-Net\x00")

        # ArtDMX opcode
        packet.extend((0x00, 0x50))

        # Protocol version 14
        packet.extend((0x00, 0x0E))

        # Sequence
        packet.append(0)

        # Physical
        packet.append(0)

        # Universe (little endian)
        packet.extend((
            universe & 0xFF,
            (universe >> 8) & 0xFF
        ))

        # Length = 512
        packet.extend((0x02, 0x00))

        packet.extend(dmx)

        return packet

    def _send_loop(self):

        while self.running:

            with self.lock:
                target_ip = self.target_ip
                universes_copy = {
                    k: bytes(v)
                    for k, v in self.universes.items()
                }

            if universes_copy:
                send_error = None

                for universe, dmx in universes_copy.items():

                    packet = self.make_packet(
                        universe,
                        dmx
                    )

                    try:
                        self.sock.sendto(
                            packet,
                            (target_ip, self.PORT)
                        )
                    except OSError as exc:
                        send_error = f"Send failed ({target_ip}:{self.PORT}): {exc}"
                        break

                with self.lock:
                    if self.target_ip == target_ip:
                        self.last_error = send_error

            # 40Hz
            time.sleep(0.025)

    def stop(self):
        if not self.running:
            return
        self.running = False
        if self.thread.is_alive() and threading.current_thread() is not self.thread:
            self.thread.join(timeout=0.5)
        try:
            self.sock.close()
        except OSError:
            pass


# =========================
# Fader Widget
# =========================

class Fader:

    def __init__(
        self,
        parent,
        sender,
        name=DEFAULT_FADER_NAME,
        universe=0,
        channel=1,
        value=0,
        on_remove=None,
    ):

        self.sender = sender
        self.on_remove = on_remove

        initial_name = name.strip() or DEFAULT_FADER_NAME
        self.active_universe = universe
        self.active_channel = channel
        self.current_value = value
        self._last_sent_value = value
        self._showing_address_error = False

        self.frame = ttk.LabelFrame(parent, padding=(2, 2))

        self.frame.pack(
            side="left",
            padx=2,
            pady=4
        )

        self.name_var = tk.StringVar(value=initial_name)
        self.universe_var = tk.StringVar(value=str(universe))
        self.channel_var = tk.StringVar(value=str(channel))
        self.value_var = tk.StringVar(value=str(value))

        self.name_entry = ttk.Entry(
            self.frame,
            width=8,
            justify="center",
            textvariable=self.name_var
        )
        self.frame.configure(labelwidget=self.name_entry)

        self.name_entry.bind(
            "<Return>",
            self.name_committed
        )

        self.name_entry.bind(
            "<FocusOut>",
            self.name_committed
        )

        ttk.Label(
            self.frame,
            text="Universe"
        ).pack()

        self.universe_spinbox = ttk.Spinbox(
            self.frame,
            from_=0,
            to=MAX_UNIVERSE,
            width=5,
            justify="center",
            textvariable=self.universe_var,
            command=self.address_changed
        )
        self.universe_spinbox.pack()

        self.universe_spinbox.bind(
            "<Return>",
            self.address_changed
        )

        self.universe_spinbox.bind(
            "<FocusOut>",
            self.address_changed
        )

        ttk.Label(
            self.frame,
            text="Channel"
        ).pack()

        self.channel_spinbox = ttk.Spinbox(
            self.frame,
            from_=MIN_CHANNEL,
            to=MAX_CHANNEL,
            width=4,
            justify="center",
            textvariable=self.channel_var,
            command=self.address_changed
        )
        self.channel_spinbox.pack()

        self.channel_spinbox.bind(
            "<Return>",
            self.address_changed
        )

        self.channel_spinbox.bind(
            "<FocusOut>",
            self.address_changed
        )

        self.scale = tk.Scale(
            self.frame,
            from_=MAX_DMX_VALUE,
            to=0,
            orient="vertical",
            length=250,
            width=12,
            sliderlength=22,
            showvalue=False,
            command=self.scale_changed
        )

        self.scale.set(value)

        self.scale.pack(
            pady=8
        )

        self.value_spinbox = ttk.Spinbox(
            self.frame,
            from_=0,
            to=MAX_DMX_VALUE,
            width=4,
            justify="center",
            textvariable=self.value_var,
            command=self.spinbox_changed
        )

        self.value_spinbox.pack()

        self.value_spinbox.bind(
            "<Return>",
            self.entry_changed
        )

        self.value_spinbox.bind(
            "<FocusOut>",
            self.entry_changed
        )

        ttk.Button(
            self.frame,
            text="×",
            command=self.remove,
            width=3
        ).pack(
            pady=(4, 2)
        )

    def name_committed(self, _=None):
        normalized = self.name_var.get().strip() or DEFAULT_FADER_NAME
        if self.name_var.get() != normalized:
            self.name_var.set(normalized)

    def _parse_address(self):

        try:
            universe = int(self.universe_var.get().strip())
            channel = int(self.channel_var.get().strip())
        except ValueError as exc:
            raise ValueError("Universe and Channel must be integers.") from exc

        if not (0 <= universe <= MAX_UNIVERSE):
            raise ValueError(f"Universe must be between 0 and {MAX_UNIVERSE}.")

        if not (MIN_CHANNEL <= channel <= MAX_CHANNEL):
            raise ValueError(f"Channel must be between {MIN_CHANNEL} and {MAX_CHANNEL}.")

        return universe, channel

    def _send_value(self, value):
        self.sender.set_value(
            self.active_universe,
            self.active_channel,
            value
        )
        self._last_sent_value = value

    def _commit_address(self, show_error=False, sync_current=True):

        try:
            universe, channel = self._parse_address()
        except ValueError as exc:
            if show_error and not self._showing_address_error:
                self._showing_address_error = True
                try:
                    self.universe_var.set(str(self.active_universe))
                    self.channel_var.set(str(self.active_channel))
                    messagebox.showerror("Invalid Address", str(exc))
                finally:
                    self._showing_address_error = False
            return False

        if show_error:
            self.universe_var.set(str(universe))
            self.channel_var.set(str(channel))

        if (universe, channel) != (self.active_universe, self.active_channel):
            if self._last_sent_value > 0:
                self.sender.set_value(
                    self.active_universe,
                    self.active_channel,
                    0
                )

            self.active_universe = universe
            self.active_channel = channel
            self._last_sent_value = 0

            if sync_current and self.current_value > 0:
                self._send_value(self.current_value)

        return True

    def address_changed(self, _=None):
        self._commit_address(show_error=True, sync_current=True)

    def scale_changed(self, value):

        value = int(float(value))

        if value == self.current_value:
            return

        self.current_value = value
        self.value_var.set(str(value))

        if self._commit_address(show_error=False, sync_current=False):
            self._send_value(value)

    def spinbox_changed(self):
        self.entry_changed()

    def entry_changed(self, _=None):

        try:
            value = int(
                self.value_var.get()
            )
        except ValueError:
            self.value_var.set(str(self.current_value))
            return

        value = max(
            0,
            min(MAX_DMX_VALUE, value)
        )

        self.value_var.set(
            str(value)
        )

        if value == self.current_value:
            self._commit_address(show_error=False, sync_current=True)
            return

        self.current_value = value
        self.scale.set(value)

        if self._commit_address(show_error=False, sync_current=False):
            self._send_value(value)

    def remove(self):
        self.frame.destroy()
        if self.on_remove is not None:
            self.on_remove(self)

    def to_dict(self):
        self.name_committed()
        self._commit_address(show_error=False, sync_current=True)
        self.entry_changed()
        return {
            "name": self.name_var.get().strip() or DEFAULT_FADER_NAME,
            "universe": self.active_universe,
            "channel": self.active_channel,
            "value": self.current_value,
        }


# =========================
# Fader Page
# =========================

class FaderPage:

    def __init__(self, notebook, sender, name=DEFAULT_PAGE_NAME):
        self.notebook = notebook
        self.sender = sender
        self.name = name.strip() or DEFAULT_PAGE_NAME
        self.faders = []

        self.container = ttk.Frame(notebook)
        self.canvas = tk.Canvas(self.container)
        scrollbar = ttk.Scrollbar(
            self.container,
            orient="horizontal",
            command=self.canvas.xview
        )
        self.canvas.configure(xscrollcommand=scrollbar.set)

        scrollbar.pack(side="bottom", fill="x")
        self.canvas.pack(side="top", fill="both", expand=True)

        self.fader_frame = ttk.Frame(self.canvas)
        self.window_id = self.canvas.create_window(
            (0, 0),
            window=self.fader_frame,
            anchor="nw"
        )
        self.fader_frame.bind("<Configure>", self.update_scrollregion)

        self.notebook.add(self.container, text=self.name)

    def update_scrollregion(self, _=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def scroll_x(self, delta):
        if not delta:
            return
        bbox = self.canvas.bbox("all")
        if not bbox:
            return
        content_width = bbox[2] - bbox[0]
        if content_width <= self.canvas.winfo_width():
            return
        units = int(-delta / 120) or (-1 if delta > 0 else 1)
        self.canvas.xview_scroll(units, "units")

    def set_name(self, name):
        self.name = name.strip() or DEFAULT_PAGE_NAME
        self.notebook.tab(self.container, text=self.name)

    def add_fader(self, name=DEFAULT_FADER_NAME, universe=0, channel=1, value=0):
        fader = Fader(
            self.fader_frame,
            self.sender,
            name=name,
            universe=universe,
            channel=channel,
            value=value,
            on_remove=self.remove_fader
        )
        self.faders.append(fader)
        self.update_scrollregion()
        return fader

    def remove_fader(self, fader):
        if fader in self.faders:
            self.faders.remove(fader)
        self.update_scrollregion()

    def destroy(self):
        for fader in list(self.faders):
            fader.frame.destroy()
        self.faders.clear()
        self.notebook.forget(self.container)
        self.container.destroy()

    def to_dict(self):
        return {
            "name": self.name,
            "faders": [fader.to_dict() for fader in self.faders],
        }


# =========================
# Main App
# =========================

class App:

    def __init__(self, root):

        self.root = root
        self.root.title(f"Simple ArtNet Sender v{APP_VERSION}")

        self.sender = ArtNetSender()
        self.pages = []
        self._status_job = None
        self._is_closing = False
        self._update_busy = False
        self._override_status = None
        self._update_queue = queue.Queue()

        self.build_ui()
        self._create_page(DEFAULT_PAGE_NAME)
        self._update_page_controls()
        self._poll_status()

    def build_ui(self):

        top = ttk.Frame(self.root)
        top.pack(
            fill="x",
            padx=8,
            pady=(8, 4)
        )

        ttk.Label(
            top,
            text="Target IP"
        ).pack(side="left")

        self.ip_var = tk.StringVar(
            value="127.0.0.1"
        )

        self.ip_entry = ttk.Entry(
            top,
            width=20,
            textvariable=self.ip_var
        )
        self.ip_entry.pack(
            side="left",
            padx=4
        )
        self.ip_entry.bind("<Return>", self.apply_ip)

        ttk.Button(
            top,
            text="Apply",
            command=self.apply_ip
        ).pack(side="left")

        ttk.Button(
            top,
            text="+ Add Fader",
            command=self.add_fader
        ).pack(
            side="left",
            padx=20
        )

        ttk.Button(
            top,
            text="Import JSON",
            command=self.import_json
        ).pack(
            side="left"
        )

        ttk.Button(
            top,
            text="Export JSON",
            command=self.export_json
        ).pack(
            side="left",
            padx=(4, 0)
        )

        self.update_btn = ttk.Button(
            top,
            text="Update",
            command=self.check_for_updates
        )
        self.update_btn.pack(side="right")

        page_bar = ttk.Frame(self.root)
        page_bar.pack(
            fill="x",
            padx=8,
            pady=(0, 4)
        )

        ttk.Label(
            page_bar,
            text="Page"
        ).pack(side="left")

        self.page_name_var = tk.StringVar()

        self.page_name_entry = ttk.Entry(
            page_bar,
            width=16,
            textvariable=self.page_name_var
        )
        self.page_name_entry.pack(
            side="left",
            padx=4
        )
        self.page_name_entry.bind("<Return>", self.rename_current_page)

        ttk.Button(
            page_bar,
            text="Rename",
            command=self.rename_current_page
        ).pack(side="left")

        ttk.Button(
            page_bar,
            text="+ Page",
            command=self.add_page
        ).pack(
            side="left",
            padx=(16, 4)
        )

        self.delete_page_btn = ttk.Button(
            page_bar,
            text="Delete Page",
            command=self.delete_current_page
        )
        self.delete_page_btn.pack(side="left")

        self.status_var = tk.StringVar()

        self.status_label = ttk.Label(
            self.root,
            textvariable=self.status_var,
            anchor="w"
        )
        self.status_label.pack(
            fill="x",
            padx=8,
            pady=(0, 4)
        )

        self._refresh_status()

        # Notebook Pages

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(
            side="top",
            fill="both",
            expand=True,
            padx=8,
            pady=(0, 8)
        )
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)
        self.root.bind("<MouseWheel>", self._on_mousewheel)
        self.root.bind("<Shift-MouseWheel>", self._on_mousewheel)

    def _current_page(self):
        if not self.pages:
            return None
        selected = self.notebook.select()
        for page in self.pages:
            if str(page.container) == selected:
                return page
        return self.pages[0]

    def _create_page(self, name):
        page = FaderPage(self.notebook, self.sender, name=name)
        self.pages.append(page)
        return page

    def _next_page_name(self):
        existing = {page.name for page in self.pages}
        number = len(self.pages) + 1
        while f"Page {number}" in existing:
            number += 1
        return f"Page {number}"

    def _update_page_controls(self):
        page = self._current_page()
        self.page_name_var.set(page.name if page is not None else "")
        state = "normal" if len(self.pages) > 1 else "disabled"
        self.delete_page_btn.configure(state=state)

    def _on_tab_changed(self, _=None):
        self._update_page_controls()

    def _on_mousewheel(self, event):
        page = self._current_page()
        if page is not None:
            page.scroll_x(event.delta)

    def _refresh_status(self):
        if self._override_status:
            self.status_var.set(self._override_status)
            self.status_label.configure(foreground="")
            return
        target_ip, last_error = self.sender.get_status()
        if last_error:
            self.status_var.set(last_error)
            self.status_label.configure(foreground="red")
        else:
            self.status_var.set(f"Target: {target_ip}:{ArtNetSender.PORT}")
            self.status_label.configure(foreground="")

    def _drain_update_queue(self):
        while not self._is_closing:
            try:
                event, payload = self._update_queue.get_nowait()
            except queue.Empty:
                break

            if event == "check_done":
                release, error = payload
                self._on_update_check_done(release, error)
            elif event == "download_progress":
                version, downloaded, total = payload
                self._override_status = format_download_progress(version, downloaded, total)
            elif event == "download_done":
                current_exe, new_exe, release, error = payload
                self._on_update_downloaded(current_exe, new_exe, release, error)

    def _poll_status(self):
        self._drain_update_queue()
        if self._is_closing:
            return
        self._refresh_status()
        self._status_job = self.root.after(100, self._poll_status)

    def apply_ip(self, _=None):

        ip = self.ip_var.get().strip()

        try:
            applied_ip = self.sender.set_ip(ip)
        except ValueError as exc:
            messagebox.showerror("Invalid IP", str(exc))
            self._refresh_status()
            return

        self.ip_var.set(applied_ip)
        self._refresh_status()

    def add_page(self):
        page = self._create_page(self._next_page_name())
        self.notebook.select(page.container)
        self._update_page_controls()

    def rename_current_page(self, _=None):
        page = self._current_page()
        if page is None:
            return
        new_name = self.page_name_var.get().strip() or page.name
        page.set_name(new_name)
        self._update_page_controls()

    def delete_current_page(self):
        if len(self.pages) <= 1:
            return
        page = self._current_page()
        if page is None:
            return
        if page.faders and not messagebox.askyesno(
            "Delete Page",
            f"Delete page '{page.name}'?"
        ):
            return
        self.pages.remove(page)
        page.destroy()
        self._update_page_controls()

    def _next_fader_address(self, target_page):
        last_fader = None
        if target_page.faders:
            last_fader = target_page.faders[-1]
        else:
            for page in reversed(self.pages):
                if page.faders:
                    last_fader = page.faders[-1]
                    break

        if last_fader is None:
            return 0, MIN_CHANNEL

        last_fader._commit_address(show_error=False, sync_current=True)
        return next_fader_address(last_fader.active_universe, last_fader.active_channel)

    def add_fader(self):
        page = self._current_page()
        if page is None:
            page = self._create_page(DEFAULT_PAGE_NAME)
        universe, channel = self._next_fader_address(page)
        page.add_fader(universe=universe, channel=channel)
        self._update_page_controls()

    def import_json(self):
        path = filedialog.askopenfilename(
            title="Import State JSON",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")]
        )
        if not path:
            return

        try:
            target_ip, page_specs = load_state_file(path)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            messagebox.showerror("Import Failed", str(exc))
            return

        for page in list(self.pages):
            page.destroy()
        self.pages.clear()

        flat_faders = [
            (universe, channel, value)
            for _, fader_specs in page_specs
            for _, universe, channel, value in fader_specs
        ]
        applied_ip = self.sender.load_state(target_ip, flat_faders)
        self.ip_var.set(applied_ip)

        for page_name, fader_specs in page_specs:
            page = self._create_page(page_name)
            for name, universe, channel, value in fader_specs:
                page.add_fader(name=name, universe=universe, channel=channel, value=value)

        if self.pages:
            self.notebook.select(self.pages[0].container)
        self._update_page_controls()
        self._refresh_status()

    def export_json(self):
        path = filedialog.asksaveasfilename(
            title="Export State JSON",
            defaultextension=".json",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")]
        )
        if not path:
            return

        target_ip, _ = self.sender.get_status()
        page_dicts = [page.to_dict() for page in self.pages]

        try:
            save_state_file(path, target_ip, page_dicts)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Export Failed", str(exc))

    def _finish_update_ui(self):
        self._update_busy = False
        self._override_status = None
        if not self._is_closing:
            self.update_btn.configure(state="normal")
            self._refresh_status()

    def check_for_updates(self):
        if self._update_busy:
            return
        self._update_busy = True
        self.update_btn.configure(state="disabled")
        self._override_status = "Checking for updates..."
        self._refresh_status()

        def worker():
            release = None
            error = None
            try:
                release = fetch_latest_release(current_version=APP_VERSION)
            except Exception as exc:
                error = exc
            self._update_queue.put(("check_done", (release, error)))

        threading.Thread(target=worker, daemon=True).start()

    def _on_update_check_done(self, release, error):
        if self._is_closing:
            return
        if error is not None:
            self._finish_update_ui()
            messagebox.showerror("Update Check Failed", str(error))
            return

        if not is_newer_version(release.version, APP_VERSION):
            self._finish_update_ui()
            messagebox.showinfo(
                "Up to Date",
                f"現在のバージョン (v{APP_VERSION}) は最新です。"
            )
            return

        if not is_frozen_executable():
            self._finish_update_ui()
            messagebox.showinfo(
                "Update Available",
                f"新しいバージョン v{release.version} が公開されています (現在: v{APP_VERSION})。\n"
                "ソース実行中のため、自動アップデートはビルド済み実行ファイルでのみ利用できます。\n\n"
                f"{release.html_url}"
            )
            return

        notes_preview = f"\n\n{release.notes[:400]}" if release.notes else ""
        confirmed = messagebox.askyesno(
            "Update Available",
            f"新しいバージョン v{release.version} が見つかりました (現在: v{APP_VERSION})。\n"
            f"ダウンロードして再起動しますか？{notes_preview}"
        )
        if not confirmed:
            self._finish_update_ui()
            return

        self._start_update_download(release)

    def _start_update_download(self, release):
        self._override_status = f"Downloading v{release.version}..."
        self._refresh_status()
        current_exe = os.path.abspath(sys.executable)
        new_exe = f"{current_exe}.update"

        def worker():
            error = None
            try:
                download_executable(
                    release.download_url,
                    new_exe,
                    expected_size=release.asset_size,
                    progress_callback=lambda done, total: self._update_queue.put(
                        ("download_progress", (release.version, done, total))
                    ),
                )
            except Exception as exc:
                error = exc
            self._update_queue.put(("download_done", (current_exe, new_exe, release, error)))

        threading.Thread(target=worker, daemon=True).start()

    def _on_update_downloaded(self, current_exe, new_exe, release, error):
        if self._is_closing:
            return
        if error is not None:
            self._finish_update_ui()
            messagebox.showerror("Update Failed", str(error))
            return

        try:
            launch_windows_updater(current_exe, new_exe)
        except UpdateError as exc:
            self._finish_update_ui()
            messagebox.showerror("Update Failed", str(exc))
            return

        messagebox.showinfo(
            "Restarting",
            f"v{release.version} へのアップデート準備が完了しました。アプリを再起動します。"
        )
        self.stop()
        self.root.destroy()

    def stop(self):
        self._is_closing = True
        if self._status_job is not None:
            self.root.after_cancel(self._status_job)
            self._status_job = None
        self.sender.stop()


# =========================
# Start
# =========================

def main():

    root = tk.Tk()

    root.geometry("900x600")

    app = App(root)

    try:
        root.mainloop()

    finally:
        app.stop()


if __name__ == "__main__":
    main()
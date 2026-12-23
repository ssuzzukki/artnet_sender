import json
import os
from pathlib import Path
import tempfile
import time
import tkinter as tk
import tomllib
import unittest
from unittest.mock import patch

import artnet_sender
import artnet_sender.main as m
import artnet_sender.updater as updater


class TestArtNetSender(unittest.TestCase):
    def setUp(self):
        self.sender = m.ArtNetSender()

    def tearDown(self):
        self.sender.stop()

    def test_make_packet_format(self):
        dmx = bytearray(512)
        dmx[0] = 255
        dmx[511] = 42
        packet = self.sender.make_packet(0x0123, dmx)

        self.assertEqual(len(packet), 18 + 512)
        self.assertEqual(packet[:8], b"Art-Net\x00")
        self.assertEqual(packet[8:10], bytes((0x00, 0x50)))
        self.assertEqual(packet[10:12], bytes((0x00, 0x0E)))
        self.assertEqual(packet[14:16], bytes((0x23, 0x01)))
        self.assertEqual(packet[16:18], bytes((0x02, 0x00)))
        self.assertEqual(packet[18], 255)
        self.assertEqual(packet[-1], 42)

    def test_set_value_bounds(self):
        self.sender.set_value(-1, 1, 100)
        self.sender.set_value(0, 0, 100)
        self.sender.set_value(0, 513, 100)
        self.assertEqual(self.sender.universes, {})

        self.sender.set_value(m.MAX_UNIVERSE, m.MAX_CHANNEL, 999)
        self.assertEqual(self.sender.universes[m.MAX_UNIVERSE][511], m.MAX_DMX_VALUE)

        self.sender.set_value(m.MAX_UNIVERSE, m.MIN_CHANNEL, -10)
        self.assertEqual(self.sender.universes[m.MAX_UNIVERSE][0], 0)

    def test_set_ip_validation_and_send_error_recovery(self):
        self.assertEqual(self.sender.get_status(), ("127.0.0.1", None))
        self.assertEqual(self.sender.set_ip(" 192.168.1.50 "), "192.168.1.50")
        self.assertEqual(self.sender.get_status(), ("192.168.1.50", None))

        for bad_ip in ("", "   ", "invalid-ip", "999.1.1.1", "::1"):
            with self.assertRaises(ValueError):
                self.sender.set_ip(bad_ip)
        self.assertEqual(self.sender.get_status()[0], "192.168.1.50")

        class FailingSock:
            def sendto(self, data, addr):
                raise OSError("mock network unreachable")

            def close(self):
                pass

        orig_sock = self.sender.sock
        self.sender.sock = FailingSock()
        try:
            self.sender.set_value(0, 1, 128)
            time.sleep(0.08)
            ip, err = self.sender.get_status()
            self.assertEqual(ip, "192.168.1.50")
            self.assertIsNotNone(err)
            self.assertIn("mock network unreachable", err)
        finally:
            self.sender.sock = orig_sock

        self.assertEqual(self.sender.set_ip("127.0.0.1"), "127.0.0.1")
        time.sleep(0.08)
        self.assertEqual(self.sender.get_status(), ("127.0.0.1", None))

    def test_stop_closes_socket_idempotently(self):
        self.sender.stop()
        self.assertFalse(self.sender.running)
        self.assertEqual(self.sender.sock.fileno(), -1)
        self.sender.stop()


class TestStateJson(unittest.TestCase):
    def test_parse_pages_and_legacy_faders(self):
        ip, pages = m.parse_state_data({
            "target_ip": "192.168.1.50",
            "pages": [
                {"faders": [{"channel": 1}]},
                {
                    "name": "  Spot  ",
                    "faders": [{"name": "  Spot 1 ", "universe": 1, "channel": 2, "value": 255}],
                },
            ],
        })
        self.assertEqual(ip, "192.168.1.50")
        self.assertEqual(
            pages,
            [
                ("Page 1", [("Fader", 0, 1, 0)]),
                ("Spot", [("Spot 1", 1, 2, 255)]),
            ],
        )

        legacy_ip, legacy_pages = m.parse_state_data({
            "faders": [{"channel": 3, "value": 120}],
        })
        self.assertEqual(legacy_ip, "127.0.0.1")
        self.assertEqual(legacy_pages, [("Page 1", [("Fader", 0, 3, 120)])])

    def test_parse_invalid_cases(self):
        bad_cases = [
            [],
            {},
            {"pages": []},
            {"pages": [{"faders": []}], "faders": []},
            {"target_ip": "bad-ip", "faders": []},
            {"faders": [{"channel": True}]},
            {"faders": [{"channel": 513}]},
            {"faders": [{"name": 123, "channel": 1}]},
            {"faders": [{"channel": 1, "extra": 1}]},
            {"pages": [{"name": 1, "faders": []}]},
            {"pages": [{"faders": [], "extra": 1}]},
        ]
        for case in bad_cases:
            with self.assertRaises(ValueError):
                m.parse_state_data(case)

    def test_save_and_load_state_file_utf8(self):
        pages = [
            {
                "name": "上手",
                "faders": [{"name": "下手スポット", "universe": 1, "channel": 12, "value": 200}],
            }
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state.json")
            m.save_state_file(path, "192.168.10.20", pages)
            with open(path, "r", encoding="utf-8") as f:
                raw = f.read()
            self.assertIn("下手スポット", raw)
            ip, loaded = m.load_state_file(path)
            self.assertEqual(ip, "192.168.10.20")
            self.assertEqual(loaded, [("上手", [("下手スポット", 1, 12, 200)])])


class TestUiAndPages(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = m.App(self.root)

    def tearDown(self):
        self.app.stop()
        self.root.destroy()

    def test_target_ip_return_event(self):
        self.app.ip_var.set(" 192.168.1.99 ")
        self.app.apply_ip(None)
        self.assertEqual(self.app.ip_var.get(), "192.168.1.99")
        self.assertEqual(self.app.sender.get_status(), ("192.168.1.99", None))

    def test_fader_name_and_address_spinboxes(self):
        self.app.add_fader()
        fader = self.app.pages[0].faders[0]

        fader.name_var.set("Wash L")
        self.assertEqual(str(fader.frame.cget("labelwidget")), str(fader.name_entry))
        self.assertEqual(fader.name_entry.get(), "Wash L")
        fader.name_var.set("   ")
        fader.name_committed()
        self.assertEqual(fader.name_var.get(), "Fader")
        self.assertEqual(fader.name_entry.get(), "Fader")

        fader.value_spinbox.event_generate("<<Increment>>")
        fader.value_spinbox.event_generate("<<Increment>>")
        self.root.update()
        self.assertEqual(
            (fader.value_var.get(), int(fader.scale.get()), self.app.sender.universes[0][0]),
            ("2", 2, 2),
        )

        fader.value_spinbox.event_generate("<<Decrement>>")
        self.root.update()
        self.assertEqual(self.app.sender.universes[0][0], 1)

        fader.channel_spinbox.event_generate("<<Increment>>")
        self.root.update()
        self.assertEqual((fader.universe_var.get(), fader.channel_var.get()), ("0", "2"))
        self.assertEqual(self.app.sender.universes[0][0], 0)
        self.assertEqual(self.app.sender.universes[0][1], 1)

        fader.universe_spinbox.event_generate("<<Increment>>")
        self.root.update()
        self.assertEqual((fader.universe_var.get(), fader.channel_var.get()), ("1", "2"))
        self.assertEqual(self.app.sender.universes[0][1], 0)
        self.assertEqual(self.app.sender.universes[1][1], 1)

    def test_pages_and_json_roundtrip(self):
        self.assertEqual(str(self.app.delete_page_btn.cget("state")), "disabled")

        self.app.add_fader()
        f1 = self.app.pages[0].faders[0]
        f1.scale_changed("100")

        self.app.add_page()
        self.assertEqual(len(self.app.pages), 2)
        self.assertEqual(str(self.app.delete_page_btn.cget("state")), "normal")
        self.app.page_name_var.set("Spot")
        self.app.rename_current_page()

        self.app.add_fader()
        f2 = self.app.pages[1].faders[0]
        f2.name_var.set("Spot 1")
        f2.channel_var.set("2")
        f2.address_changed()
        f2.scale_changed("220")

        app2 = m.App(self.root)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, "roundtrip.json")
                with patch("artnet_sender.main.filedialog.asksaveasfilename", return_value=path):
                    self.app.export_json()

                bad_path = os.path.join(tmp, "bad.json")
                with open(bad_path, "w", encoding="utf-8") as f:
                    f.write("{broken")

                app2.add_fader()
                app2.pages[0].faders[0].scale_changed("55")
                with (
                    patch("artnet_sender.main.filedialog.askopenfilename", return_value=bad_path),
                    patch("artnet_sender.main.messagebox.showerror") as mock_err,
                ):
                    app2.import_json()
                    mock_err.assert_called_once()
                    self.assertEqual(app2.sender.universes[0][0], 55)

                with patch("artnet_sender.main.filedialog.askopenfilename", return_value=path):
                    app2.import_json()

                self.assertEqual([p.name for p in app2.pages], ["Page 1", "Spot"])
                self.assertEqual(app2.sender.universes[0][0], 100)
                self.assertEqual(app2.sender.universes[0][1], 220)
                self.assertEqual(app2.pages[1].faders[0].to_dict()["name"], "Spot 1")
        finally:
            app2.stop()

        with patch("artnet_sender.main.messagebox.askyesno", return_value=True):
            self.app.delete_current_page()
        self.assertEqual(len(self.app.pages), 1)
        self.assertEqual(str(self.app.delete_page_btn.cget("state")), "disabled")

    def test_add_fader_auto_increments_address(self):
        self.assertEqual(m.next_fader_address(0, 1), (0, 2))
        self.assertEqual(m.next_fader_address(0, m.MAX_CHANNEL), (1, m.MIN_CHANNEL))
        self.assertEqual(
            m.next_fader_address(m.MAX_UNIVERSE, m.MAX_CHANNEL),
            (m.MAX_UNIVERSE, m.MAX_CHANNEL),
        )

        self.app.add_fader()
        self.app.add_fader()
        p1 = self.app.pages[0]
        self.assertEqual(
            [(f.active_universe, f.active_channel) for f in p1.faders],
            [(0, 1), (0, 2)],
        )

        self.app.add_page()
        self.app.add_fader()
        p2 = self.app.pages[1]
        self.assertEqual(
            (p2.faders[0].active_universe, p2.faders[0].active_channel),
            (0, 3),
        )

        p2.faders[0].channel_var.set(str(m.MAX_CHANNEL))
        self.app.add_fader()
        self.assertEqual(
            (p2.faders[1].active_universe, p2.faders[1].active_channel),
            (1, m.MIN_CHANNEL),
        )

    def test_invalid_channel_zero_shows_error_once_on_reentry(self):
        self.app.add_fader()
        fader = self.app.pages[0].faders[0]
        fader.channel_var.set("0")

        call_count = 0

        def fake_showerror(title, msg):
            nonlocal call_count
            call_count += 1
            self.assertEqual(fader.channel_var.get(), "1")
            fader.address_changed()

        with patch("artnet_sender.main.messagebox.showerror", side_effect=fake_showerror):
            fader.address_changed()

        self.assertEqual(call_count, 1)
        self.assertEqual(fader.channel_var.get(), "1")

    def test_mousewheel_scrolls_only_when_overflowing(self):
        page = self.app.pages[0]
        calls = []
        with (
            patch.object(page.canvas, "bbox", return_value=(0, 0, 300, 300)),
            patch.object(page.canvas, "winfo_width", return_value=800),
            patch.object(page.canvas, "xview_scroll", side_effect=lambda *a: calls.append(a)),
        ):
            page.scroll_x(-120)
            self.assertEqual(calls, [])

        with (
            patch.object(page.canvas, "bbox", return_value=(0, 0, 1200, 300)),
            patch.object(page.canvas, "winfo_width", return_value=800),
            patch.object(page.canvas, "xview_scroll", side_effect=lambda *a: calls.append(a)),
        ):
            page.scroll_x(-120)
            page.scroll_x(120)
            self.assertEqual(calls, [(1, "units"), (-1, "units")])


class TestUpdaterAndBuild(unittest.TestCase):
    def test_app_version_matches_pyproject(self):
        pyproject_path = Path(__file__).resolve().parent.parent / "pyproject.toml"
        with open(pyproject_path, "rb") as file:
            data = tomllib.load(file)
        self.assertEqual(artnet_sender.__version__, data["project"]["version"])
        self.assertEqual(m.APP_VERSION, artnet_sender.__version__)

    def test_version_parsing_and_comparison(self):
        self.assertEqual(updater.parse_version("v0.2.1"), (0, 2, 1))
        self.assertTrue(updater.is_newer_version("v0.2.0", "0.1.0"))
        self.assertFalse(updater.is_newer_version("v0.1", "0.1.0"))
        self.assertFalse(updater.is_newer_version("0.1.0", "0.2.0"))
        with self.assertRaises(updater.UpdateError):
            updater.parse_version("invalid")

    def test_parse_release_payload(self):
        info = updater.parse_release_payload({
            "tag_name": "v0.2.0",
            "html_url": "https://github.com/ssuzzukki/artnet_sender/releases/tag/v0.2.0",
            "body": "Bug fixes",
            "assets": [
                {
                    "name": "artnet_sender.exe",
                    "size": 12345,
                    "browser_download_url": "https://github.com/ssuzzukki/artnet_sender/releases/download/v0.2.0/artnet_sender.exe",
                }
            ],
        })
        self.assertEqual(info.version, "0.2.0")
        self.assertEqual(info.asset_size, 12345)

        with self.assertRaises(updater.UpdateError):
            updater.parse_release_payload({"tag_name": "v0.2.0", "assets": []})

        with self.assertRaises(updater.UpdateError):
            updater.parse_release_payload({
                "tag_name": "v0.2.0",
                "assets": [
                    {
                        "name": "artnet_sender.exe",
                        "browser_download_url": "http://example.com/artnet_sender.exe",
                    }
                ],
            })

    def test_download_executable_validates_mz_and_size(self):
        class FakeResponse:
            def __init__(self, data):
                self._data = data
                self._offset = 0

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, size=-1):
                if self._offset >= len(self._data):
                    return b""
                chunk = self._data[self._offset:self._offset + size]
                self._offset += len(chunk)
                return chunk

        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "artnet_sender.exe")
            with patch("artnet_sender.updater.urllib.request.urlopen", return_value=FakeResponse(b"MZdummy_exe")):
                updater.download_executable("https://example.com/app.exe", dest, expected_size=11)
            with open(dest, "rb") as file:
                self.assertEqual(file.read(), b"MZdummy_exe")

            bad_dest = os.path.join(tmp, "bad.exe")
            with patch("artnet_sender.updater.urllib.request.urlopen", return_value=FakeResponse(b"<html>err</html>")):
                with self.assertRaises(updater.UpdateError):
                    updater.download_executable("https://example.com/bad.exe", bad_dest)
            self.assertFalse(os.path.exists(bad_dest))
            self.assertFalse(os.path.exists(f"{bad_dest}.part"))

    def test_create_windows_updater_script_utf8_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            script_path = updater.create_windows_updater_script(script_dir=tmp, pid=4242)
            with open(script_path, "rb") as file:
                raw = file.read()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            text = raw.decode("utf-8-sig")
            self.assertIn("Move-Item -LiteralPath $Source -Destination $Target", text)
            self.assertIn("Start-Process -FilePath $Target -WorkingDirectory $targetDir", text)
            self.assertIn("PYINSTALLER_RESET_ENVIRONMENT", text)

    def test_build_clean_env_strips_pyinstaller_vars(self):
        fake_env = {
            "PATH": os.pathsep.join(["C:\\Windows", "C:\\temp\\_MEI123", "C:\\custom\\meipass"]),
            "_MEIPASS2": "C:\\temp\\_MEI123",
            "_PYI_ARCHIVE_FILE": "C:\\app\\artnet_sender.exe",
            "TCL_LIBRARY": "C:\\temp\\_MEI123\\tcl",
            "TK_LIBRARY": "C:\\temp\\_MEI123\\tk",
        }
        with (
            patch.dict(os.environ, fake_env, clear=True),
            patch.object(updater.sys, "_MEIPASS", "C:\\custom\\meipass", create=True),
        ):
            cleaned = updater._build_clean_env()
        self.assertEqual(
            cleaned,
            {
                "PATH": "C:\\Windows",
                "PYINSTALLER_RESET_ENVIRONMENT": "1",
            },
        )

    def test_ui_update_queue_handles_unexpected_error_and_progress(self):
        root = tk.Tk()
        root.withdraw()
        app = m.App(root)
        try:
            app._update_busy = True
            app.update_btn.configure(state="disabled")
            app._override_status = "Checking for updates..."
            app._update_queue.put(("download_progress", ("0.2.0", 1024 * 1024, 2 * 1024 * 1024)))
            app._drain_update_queue()
            self.assertIn("1.0 / 2.0 MB (50%)", app._override_status)

            app._update_queue.put(("check_done", (None, RuntimeError("unexpected boom"))))
            with patch("artnet_sender.main.messagebox.showerror") as mock_err:
                app._drain_update_queue()
                mock_err.assert_called_once()
                self.assertIn("unexpected boom", mock_err.call_args[0][1])
                self.assertFalse(app._update_busy)
                self.assertEqual(str(app.update_btn.cget("state")), "normal")
        finally:
            app.stop()
            root.destroy()

    def test_ui_update_check_source_and_frozen_flows(self):
        root = tk.Tk()
        root.withdraw()
        app = m.App(root)
        try:
            release = updater.ReleaseInfo(
                version="9.9.9",
                tag_name="v9.9.9",
                download_url="https://example.com/artnet_sender.exe",
                asset_name="artnet_sender.exe",
                asset_size=11,
                html_url="https://github.com/ssuzzukki/artnet_sender/releases/tag/v9.9.9",
                notes="New release",
            )

            app._update_busy = True
            with (
                patch("artnet_sender.main.is_frozen_executable", return_value=False),
                patch("artnet_sender.main.messagebox.showinfo") as mock_info,
            ):
                app._on_update_check_done(release, None)
                mock_info.assert_called_once()
                self.assertIn("v9.9.9", mock_info.call_args[0][1])
                self.assertFalse(app._update_busy)

            app._update_busy = True
            with (
                patch("artnet_sender.main.is_frozen_executable", return_value=True),
                patch("artnet_sender.main.messagebox.askyesno", return_value=True),
                patch("artnet_sender.main.launch_windows_updater") as mock_launch,
                patch("artnet_sender.main.messagebox.showinfo") as mock_restart_info,
            ):
                app._on_update_downloaded("C:/app/artnet_sender.exe", "C:/app/artnet_sender.exe.update", release, None)
                mock_launch.assert_called_once_with("C:/app/artnet_sender.exe", "C:/app/artnet_sender.exe.update")
                mock_restart_info.assert_called_once()
                self.assertTrue(app._is_closing)
        finally:
            if not app._is_closing:
                app.stop()
                root.destroy()


if __name__ == "__main__":
    unittest.main()

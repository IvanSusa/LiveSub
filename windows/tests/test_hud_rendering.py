"""Real PySide6 GUI pixel-level rendering & responsiveness tests for FloatingHUDWindow and SettingsDialog.

Verifies on Windows CI (`windows-latest`) that:
1. The translation subtitle box renders a dark translucent backdrop (NOT white/blank!).
2. White subtitle text renders visibly with high contrast over the dark backdrop.
3. Top control bar buttons remain 100% fixed in position/width when speaking dots toggle.
4. Opening SettingsDialog is fast and never spawns any subprocess/terminal window.
"""

from __future__ import annotations

import os
import subprocess
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication
    HAS_PYSIDE6 = True
except ImportError:
    HAS_PYSIDE6 = False


@unittest.skipUnless(HAS_PYSIDE6, "PySide6 not installed in this environment")
class FloatingHUDRenderingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_hud_dark_backdrop_visible_text_and_zero_dot_jitter(self) -> None:
        from livesub.core.coordinator import MeetingTranslatorCoordinator
        from livesub.core.models import SpeakerTrack
        from livesub.ui.floating_hud import FloatingHUDWindow

        coord = MeetingTranslatorCoordinator()
        try:
            coord.config.hud_opacity = 0.86
            coord.config.gemini_api_key = "test-key-for-render"
            hud = FloatingHUDWindow(
                coordinator=coord,
                on_open_settings=lambda: None,
                on_open_transcript=lambda: None,
            )
            hud.resize(900, 240)
            hud.show()
            self.app.processEvents()

            # 1. Confirm QScrollArea child containers are NOT auto-filling opaque white
            self.assertFalse(hud.scroll_area.viewport().autoFillBackground())
            self.assertFalse(hud._sub_container.autoFillBackground())

            # Inject a live bilingual subtitle so we verify both backdrop AND readable white text
            coord._accumulator.append_input(
                SpeakerTrack.REMOTE,
                "Let's ship the release tomorrow morning.",
                "en",
                "zh-Hans",
            )
            coord._accumulator.append_output(
                SpeakerTrack.REMOTE,
                "我们明天上午正式发布这个版本。",
                "zh-Hans",
            )
            coord.all_segments = coord._accumulator.all_visible_segments
            hud.refresh_from_coordinator()
            self.app.processEvents()

            # Grab rendered window bitmap
            pixmap = hud.grab()
            img = pixmap.toImage()

            # Optional screenshot dump for CI visual inspection
            dump_path = os.environ.get("LIVESUB_TEST_HUD_PNG")
            if dump_path:
                Path(dump_path).parent.mkdir(parents=True, exist_ok=True)
                img.save(dump_path)

            w, h = img.width(), img.height()
            self.assertGreaterEqual(w, 420)
            self.assertGreaterEqual(h, 140)

            # Map QScrollArea bounds into top-level HUD coordinates
            sc_top_left = hud.scroll_area.mapTo(hud, QPoint(0, 0))
            sc_y0 = sc_top_left.y()
            sc_y1 = sc_y0 + hud.scroll_area.height()

            # 2. Subtitle area background pixels MUST be dark translucent (NOT white, NOT invisible!)
            sub_bg_points = [
                (w - 24, sc_y0 + 16),
                (w - 24, sc_y1 - 24),
                (20, sc_y0 + 16),
            ]
            for px, py in sub_bg_points:
                c = img.pixelColor(px, py)
                self.assertGreaterEqual(
                    c.alpha(),
                    140,
                    f"Subtitle backdrop pixel ({px},{py}) alpha too low: rgba=({c.red()},{c.green()},{c.blue()},{c.alpha()})",
                )
                self.assertLess(
                    c.red(),
                    55,
                    f"Subtitle backdrop pixel ({px},{py}) looks bright/white instead of dark! rgba=({c.red()},{c.green()},{c.blue()},{c.alpha()})",
                )
                self.assertLess(c.green(), 55)
                self.assertLess(c.blue(), 70)

            # 3. Header bar backdrop pixel (sample empty right area of top bar) MUST also be dark
            hc = img.pixelColor(w - 12, 12)
            self.assertGreaterEqual(hc.alpha(), 140)
            self.assertLess(hc.red(), 55)

            # 4. Verify bright white subtitle text pixels exist inside the subtitle area
            bright_text_pixels = 0
            for y in range(sc_y0 + 4, sc_y1 - 4, 2):
                for x in range(16, w - 16, 3):
                    c = img.pixelColor(x, y)
                    if c.red() >= 190 and c.green() >= 190 and c.blue() >= 190 and c.alpha() >= 180:
                        bright_text_pixels += 1
            self.assertGreater(
                bright_text_pixels,
                30,
                f"Expected visible white subtitle text on dark backdrop, found only {bright_text_pixels} bright pixels",
            )

            # 5. Verify ZERO overlap between adjacent visible top-bar controls
            hdr_layout = hud._header_widget.layout()
            visible_rects = []
            for i in range(hdr_layout.count()):
                w_item = hdr_layout.itemAt(i).widget()
                if w_item is not None and w_item.isVisible():
                    visible_rects.append((w_item.objectName() or w_item.text() if hasattr(w_item, "text") else f"item{i}", w_item.geometry()))
            for idx in range(len(visible_rects) - 1):
                name_a, ra = visible_rects[idx]
                name_b, rb = visible_rects[idx + 1]
                if ra.y() == rb.y():
                    self.assertLess(
                        ra.right(),
                        rb.left(),
                        f"Top-bar controls overlap: {name_a} {ra} overlaps {name_b} {rb}",
                    )

            # 6. Verify zero horizontal jitter when speaking indicators toggle
            geom_before = (
                hud.start_btn.geometry(),
                hud.remote_toggle.geometry(),
                hud.local_toggle.geometry(),
                hud.tts_btn.geometry(),
            )
            coord.remote_speaking = True
            coord.local_speaking = True
            coord.is_local_tts_speaking = True
            hud.refresh_from_coordinator()
            self.app.processEvents()
            geom_after = (
                hud.start_btn.geometry(),
                hud.remote_toggle.geometry(),
                hud.local_toggle.geometry(),
                hud.tts_btn.geometry(),
            )
            self.assertEqual(geom_before, geom_after)

            hud.close()
        finally:
            coord.shutdown()

    def test_settings_dialog_opens_fast_without_spawning_console_subprocess(self) -> None:
        from livesub.core.coordinator import MeetingTranslatorCoordinator
        from livesub.ui.settings_dialog import SettingsDialog

        coord = MeetingTranslatorCoordinator()
        try:
            with mock.patch.object(subprocess, "check_output", side_effect=AssertionError("Must not spawn subprocess!")), \
                 mock.patch.object(subprocess, "Popen", side_effect=AssertionError("Must not spawn subprocess!")):
                t0 = time.monotonic()
                dlg = SettingsDialog(coord)
                dlg.load_from_coordinator()
                dlg.show()
                self.app.processEvents()
                elapsed = time.monotonic() - t0
                self.assertLess(elapsed, 3.0, f"SettingsDialog took too long to open: {elapsed:.2f}s")
                dlg.close()
        finally:
            coord.shutdown()


if __name__ == "__main__":
    unittest.main()

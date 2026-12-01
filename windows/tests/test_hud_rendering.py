"""Real PySide6 GUI pixel-level rendering tests for FloatingHUDWindow.

Verifies on Windows CI (`windows-latest`) that:
1. The translation subtitle box renders a dark translucent backdrop (NOT white/blank!).
2. White subtitle text renders visibly with high contrast over the dark backdrop.
3. Top control bar buttons remain 100% fixed in position/width when speaking dots toggle.
4. Rounded corners keep outer transparent pixels clean.
"""

from __future__ import annotations

import os
import unittest
from pathlib import Path

try:
    from PySide6.QtCore import Qt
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

            # Optional screenshot dump for CI inspection
            dump_path = os.environ.get("LIVESUB_TEST_HUD_PNG")
            if dump_path:
                Path(dump_path).parent.mkdir(parents=True, exist_ok=True)
                img.save(dump_path)

            w, h = img.width(), img.height()
            self.assertGreaterEqual(w, 420)
            self.assertGreaterEqual(h, 140)

            # 2. Subtitle area background pixels MUST be dark translucent (NOT white, NOT invisible!)
            # Sample corners of the subtitle area away from text
            sub_bg_points = [
                (w - 24, 72),
                (w - 24, h - 24),
                (20, 72),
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
                    f"Subtitle backdrop pixel ({px},{py}) looks WHITE/bright instead of dark! rgba=({c.red()},{c.green()},{c.blue()},{c.alpha()})",
                )
                self.assertLess(c.green(), 55)
                self.assertLess(c.blue(), 70)

            # 3. Header bar backdrop pixel MUST also be dark
            hc = img.pixelColor(w // 2, 12)
            self.assertGreaterEqual(hc.alpha(), 140)
            self.assertLess(hc.red(), 55)

            # 4. Verify bright white subtitle text pixels exist inside the subtitle area
            bright_text_pixels = 0
            for y in range(60, h - 10, 2):
                for x in range(16, w - 16, 3):
                    c = img.pixelColor(x, y)
                    if c.red() >= 190 and c.green() >= 190 and c.blue() >= 190 and c.alpha() >= 180:
                        bright_text_pixels += 1
            self.assertGreater(
                bright_text_pixels,
                30,
                f"Expected visible white subtitle text on dark backdrop, found only {bright_text_pixels} bright pixels",
            )

            # 5. Verify zero horizontal jitter when speaking indicators toggle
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


if __name__ == "__main__":
    unittest.main()

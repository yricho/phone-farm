"""Tests for the H.264 live screen source (adb screenrecord + PyAV)."""

import io
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dashboard  # noqa: E402

try:
    import av
    from PIL import Image
except Exception:  # pragma: no cover - optional dependencies
    av = None
    Image = None


def make_h264(frames=5, width=320, height=640):
    """Encode a few solid-colour frames as a raw H.264 (Annex B) byte stream."""
    buffer = io.BytesIO()
    container = av.open(buffer, mode="w", format="h264")
    stream = container.add_stream("libx264", rate=10)
    stream.width = width
    stream.height = height
    stream.pix_fmt = "yuv420p"
    for index in range(frames):
        image = Image.new("RGB", (width, height), (index * 40, 10, 10))
        frame = av.VideoFrame.from_image(image)
        frame.pts = index
        for packet in stream.encode(frame):
            container.mux(packet)
    for packet in stream.encode():
        container.mux(packet)
    container.close()
    return buffer.getvalue()


@unittest.skipIf(av is None or Image is None, "PyAV/Pillow not installed")
class ScreenrecordFrameSourceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        try:
            self.payload = make_h264()
        except Exception as exc:  # no libx264 in this PyAV build
            self.skipTest(f"cannot encode test video: {exc}")
        video = Path(self._tmp.name) / "screen.h264"
        video.write_bytes(self.payload)
        # Fake `adb` that prints the recorded stream, ignoring its arguments.
        self.adb = Path(self._tmp.name) / "fake-adb"
        self.adb.write_text(f"#!/bin/sh\ncat '{video}'\n")
        self.adb.chmod(self.adb.stat().st_mode | stat.S_IXUSR)

    def test_run_once_decodes_frames_from_the_stream(self):
        source = dashboard.ScreenrecordFrameSource("dev", adb=str(self.adb))

        self.assertTrue(source._run_once())
        self.assertIsNotNone(source._latest)
        self.assertGreater(source._latest_id, 0)
        source.close()

    def test_frames_are_encoded_as_small_jpegs(self):
        source = dashboard.ScreenrecordFrameSource("dev", adb=str(self.adb))
        source._run_once()

        jpeg = source._encode(source._latest)

        self.assertTrue(jpeg.startswith(dashboard.JPEG_SOI))
        image = Image.open(io.BytesIO(jpeg))
        self.assertLessEqual(image.width, dashboard.ScreenrecordFrameSource.WIDTH)
        self.assertEqual(image.height % 2, 0)

    def test_missing_adb_reports_no_frames(self):
        source = dashboard.ScreenrecordFrameSource(
            "dev", adb=os.path.join(self._tmp.name, "does-not-exist")
        )

        self.assertFalse(source._run_once())
        self.assertIsNone(source._latest)

    def test_capture_returns_none_before_first_frame(self):
        source = dashboard.ScreenrecordFrameSource(
            "dev", adb=os.path.join(self._tmp.name, "does-not-exist")
        )
        source._thread = object()  # keep the reader from starting in this test

        self.assertIsNone(source.capture())
        source.close()


if __name__ == "__main__":
    unittest.main()

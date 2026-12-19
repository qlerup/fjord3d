"""Live samples are bounded, numeric, and independent of the final G-code verification."""
import base64
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from slice_progress import Progress, preview_sample


def segments(sample):
    return list(struct.iter_unpack("<Bhhhh", base64.b64decode(sample["lines"])))


class LivePreviewTests(unittest.TestCase):
    def test_partial_layer_and_feature_mapping(self):
        data = b"""; CHANGE_LAYER
; Z_HEIGHT: 0.4
; FEATURE: Inner wall
G1 X115 Y160 F10000
G1 X140 E2
; FEATURE: Support interface
G1 X165 E3
; FEATURE: Sparse infill
G1 X190 E1
; FEATURE: Top surface
G1 X215 E3
; WIPE_START
G1 X225 E1
; WIPE_END
G1 X230 E-1
G1 X235
G1 X245 E1"""
        sample = preview_sample(data)
        self.assertEqual(sample["z"], 0.4)
        lines = segments(sample)
        self.assertEqual([line[0] for line in lines], [0, 2, 1, 3])
        self.assertEqual(lines[0], (0, 5750, 8000, 7000, 8000))
        self.assertEqual(len(segments(preview_sample(data + b"\n"))), 5)

    def test_relative_motion_absolute_extrusion_and_arc(self):
        data = b"""; Z_HEIGHT: 1.25
M82
G92 E100
G1 X10 Y10
; FEATURE: Outer wall
G91
G1 X1 E101
G1 X3 E99
G2 X10 Y0 I5 J0 E102
; MACHINE_END_GCODE_START
G1 X10 E105
"""
        lines = segments(preview_sample(data))
        self.assertEqual(lines[0], (0, 500, 500, 550, 500))
        self.assertGreater(len(lines), 4)
        self.assertEqual(lines[1][1:3], (700, 500))
        self.assertEqual(lines[-1][-2:], (1200, 500))

    def test_snapshot_size_and_malformed_input(self):
        start = b"; Z_HEIGHT: 1\n; FEATURE: Inner wall\nG1 X1 Y2\n"
        self.assertIsNone(preview_sample(start.replace(b": 1", b": ..")))
        self.assertIsNone(preview_sample(b"; FEATURE: Inner wall\nG1 X0 Y1\nG1 X2 E1\n"))
        sample = preview_sample(start + b"G1 X3 E1\nG1 X4 E1\n" * 4000)
        self.assertEqual(len(segments(sample)), 2048)
        self.assertLessEqual(len(sample["lines"]), 24576)

    def test_observe_growing_file(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root) / "bamboo_model/day/job/Metadata"
            directory.mkdir(parents=True)
            file = directory / ".3.0.gcode.tmp"
            observer = Progress(Path(root), -1)
            with patch.object(observer, "_read_events"):
                file.write_bytes(b"; layer num/total_layer_count: 7/90\n; Z_HEIGHT: 1.4\n"
                                 b"; FEATURE: Support\nG1 X12 Y13\nG1 X14 E1\n")
                first = observer.poll()
                self.assertEqual(first["layer"], 7)
                self.assertEqual(segments(first["preview"])[0][0], 2)
                self.assertIsNone(observer.poll())
                with file.open("ab") as stream:
                    stream.write(b"; CHANGE_LAYER\n; Z_HEIGHT: 1.6\nG1 X5 Y6\n; FEATURE: Outer wall\nG1 Y8 E1\n")
                self.assertEqual(observer.poll()["preview"]["z"], 1.6)


if __name__ == "__main__":
    unittest.main()

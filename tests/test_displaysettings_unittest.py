import tempfile
from pathlib import Path
import unittest
from carplay_proto.displaysettings import (
    load_settings,
    display_modes,
    display_physical_size,
    display_safe_insets,
    publish_display,
    view_area_insets,
)
from carplay_proto.display import DisplayPipeline


class ProjectionSettingsTests(unittest.TestCase):
    def test_missing_settings_preserve_default(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(load_settings(str(Path(directory) / 'absent')), (1920, 720, 30))

    def test_qsettings_ini_and_all_presets(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'display.ini'
            for width, height in ((1920, 720), (1600, 600), (1280, 480)):
                for fps in (30, 60):
                    path.write_text('[Display]\nwidth={}\nheight={}\nfps={}\n'.format(width, height, fps))
                    self.assertEqual(load_settings(str(path)), (width, height, fps))

    def test_invalid_values_fall_back(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'display.ini'
            for values in ('width=1920\nheight=480\nfps=60', 'width=1280\nheight=480\nfps=1000', 'fps=invalid'):
                path.write_text('[Display]\n' + values)
                self.assertEqual(load_settings(str(path)), (1920, 720, 30))

    def test_pipeline_preserves_selected_dimensions_and_fps(self):
        pipeline = DisplayPipeline(1280, 480, 60)
        self.assertEqual((pipeline.width, pipeline.height, pipeline.fps), (1280, 480, 60))

    def test_modes_follow_car_and_limit_frame_rate(self):
        display = {'widthPixels': 1280, 'heightPixels': 720, 'maxFPS': 30}
        self.assertEqual(display_modes(display), ((1280, 720), (1066, 600), (852, 480)))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.ini'
            path.write_text('[Display]\nwidth=1920\nheight=720\nresolutionIndex=1\nfps=60\n')
            self.assertEqual(load_settings(str(path), display), (1066, 600, 30))
            display['maxFPS'] = 60
            self.assertEqual(load_settings(str(path), display), (1066, 600, 60))

    def test_missing_configuration_uses_native_car_dimensions(self):
        with tempfile.TemporaryDirectory() as directory:
            display = {'widthPixels': 800, 'heightPixels': 480}
            path = Path(directory) / 'absent'
            self.assertEqual(load_settings(str(path), display), (800, 480, 30))
            publish_display(display, str(path))
            self.assertIn('width=800', path.read_text())
            self.assertIn('maxFPS=30', path.read_text())

    def test_invalid_car_dimensions_rejected(self):
        for width in (0, -1, 801, 100000):
            with self.assertRaises(ValueError):
                display_modes({'widthPixels': width, 'heightPixels': 480})

    def test_safe_area_insets_from_view_areas(self):
        display = {
            'widthPixels': 1920,
            'heightPixels': 720,
            'viewAreas': [{
                'widthPixels': 1920,
                'heightPixels': 720,
                'safeArea': {
                    'originX': 180,
                    'originY': 24,
                    'widthPixels': 1620,
                    'heightPixels': 600,
                },
            }],
        }
        self.assertEqual(display_safe_insets(display), (180, 24, 120, 96))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'display.ini'
            publish_display(display, str(path))
            text = path.read_text()
            self.assertIn('safeLeft=180', text)
            self.assertIn('safeTop=24', text)
            self.assertIn('safeRight=120', text)
            self.assertIn('safeBottom=96', text)

    def test_invalid_or_missing_safe_area_falls_back_to_zero(self):
        self.assertEqual(display_safe_insets({'widthPixels': 1920, 'heightPixels': 720}), (0, 0, 0, 0))
        too_small = {
            'widthPixels': 800,
            'heightPixels': 480,
            'viewAreas': [{'safeArea': {'originX': 300, 'originY': 100, 'widthPixels': 200, 'heightPixels': 100}}],
        }
        self.assertEqual(display_safe_insets(too_small), (0, 0, 0, 0))

    def test_initial_area_and_live_replacement_use_pixel_origins(self):
        display = {
            'widthPixels': 1920, 'heightPixels': 720, 'maxFPS': 60,
            'initialViewArea': 1,
            'viewAreas': [{}, {'originXPixels': 64, 'originYPixels': 16,
                               'safeArea': {'originXPixels': 100, 'originYPixels': 24,
                                            'widthPixels': 1600, 'heightPixels': 600}}],
        }
        self.assertEqual(display_safe_insets(display), (164, 40, 156, 80))
        for invalid in (-1, 2, True, '1', None):
            self.assertIsNone(view_area_insets(display, invalid))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'display.ini'
            publish_display(display, str(path))
            self.assertIn('safeLeft=164', path.read_text())
            publish_display(display, str(path), insets=view_area_insets(display, 0))
            self.assertIn('safeLeft=0', path.read_text())
            self.assertIn('maxFPS=60', path.read_text())

    def test_physical_dimensions_validated_and_published(self):
        display = {
            'widthPixels': 1280,
            'heightPixels': 720,
            'widthPhysical': 223,
            'heightPhysical': 126,
        }
        self.assertEqual(display_physical_size(display), (223, 126))
        self.assertEqual(display_physical_size({'widthPhysical': 0, 'heightPhysical': 126}), (0, 0))
        self.assertEqual(display_physical_size({'widthPhysical': 10, 'heightPhysical': 126}), (0, 0))
        self.assertEqual(display_physical_size({'widthPhysical': 'bad', 'heightPhysical': 126}), (0, 0))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'display.ini'
            publish_display(display, str(path))
            text = path.read_text()
            self.assertIn('widthPhysical=223', text)
            self.assertIn('heightPhysical=126', text)

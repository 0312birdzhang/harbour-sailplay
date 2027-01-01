import configparser
import os
import tempfile

RESOLUTIONS = ((1920, 720), (1600, 600), (1280, 480))


def display_modes(display):
    width, height = int(display['widthPixels']), int(display['heightPixels'])
    if not (320 <= width <= 7680 and 240 <= height <= 4320) or width % 2 or height % 2:
        raise ValueError('invalid head-unit display dimensions')
    # These are encoder scaling choices, not advertised decoder modes.
    return tuple((width * n // 6 // 2 * 2, height * n // 6 // 2 * 2) for n in (6, 5, 4))


def _area_insets(display, area):
    if not isinstance(area, dict):
        return None
    try:
        width, height = int(display['widthPixels']), int(display['heightPixels'])
        base_x = int(area.get('originXPixels', area.get('originX', 0)))
        base_y = int(area.get('originYPixels', area.get('originY', 0)))
        safe = area.get('safeArea')
        if isinstance(safe, dict):
            origin_x = base_x + int(safe.get('originXPixels', safe.get('originX', 0)))
            origin_y = base_y + int(safe.get('originYPixels', safe.get('originY', 0)))
            safe_w = int(safe.get('widthPixels', area.get('widthPixels', width)))
            safe_h = int(safe.get('heightPixels', area.get('heightPixels', height)))
        else:
            origin_x = base_x
            origin_y = base_y
            safe_w = int(area.get('widthPixels', width))
            safe_h = int(area.get('heightPixels', height))
    except (KeyError, OverflowError, TypeError, ValueError):
        return None
    left = max(0, origin_x)
    top = max(0, origin_y)
    right = max(0, width - (origin_x + safe_w))
    bottom = max(0, height - (origin_y + safe_h))
    if width - left - right < 320 or height - top - bottom < 240:
        return None
    return (left, top, right, bottom)


def view_area_insets(display, index):
    """Return insets for one declared view area, or None for an invalid selection."""
    areas = display.get('viewAreas')
    if type(index) is not int or not isinstance(areas, (list, tuple)) or not 0 <= index < len(areas):
        return None
    return _area_insets(display, areas[index])


def display_safe_insets(display):
    initial = view_area_insets(display, display.get('initialViewArea', 0))
    if initial is not None:
        return initial
    first = view_area_insets(display, 0)
    if first is not None:
        return first
    if isinstance(display.get('safeArea'), dict):
        return _area_insets(display, {'safeArea': display['safeArea']}) or (0, 0, 0, 0)
    return (0, 0, 0, 0)


def display_physical_size(display):
    """Return validated physical display dimensions (width_mm, height_mm), or (0, 0)."""
    if not isinstance(display, dict):
        return (0, 0)
    try:
        width_mm = int(round(float(display.get('widthPhysical', 0))))
        height_mm = int(round(float(display.get('heightPhysical', 0))))
    except (OverflowError, TypeError, ValueError):
        return (0, 0)
    if not (50 <= width_mm <= 2000 and 50 <= height_mm <= 2000):
        return (0, 0)
    return (width_mm, height_mm)


def publish_display(display, path='/run/sailplay-display.ini', *, insets=None):
    modes = display_modes(display)
    maximum = max(1, min(60, int(display.get('maxFPS', 30))))
    if insets is None:
        insets = display_safe_insets(display)
    width_mm, height_mm = display_physical_size(display)
    fd, temporary = tempfile.mkstemp(prefix='.sailplay-display-', dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(
                '[Display]\nwidth={}\nheight={}\nmaxFPS={}\n'
                'widthPhysical={}\nheightPhysical={}\n'
                'safeLeft={}\nsafeTop={}\nsafeRight={}\nsafeBottom={}\n'.format(
                    *modes[0], maximum, width_mm, height_mm, *insets
                )
            )
            os.fchmod(stream.fileno(), 0o644)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_settings(path='/home/defaultuser/.config/sailplay/display.ini', display=None):
    modes = display_modes(display) if display is not None else RESOLUTIONS
    maximum = max(1, min(60, int(display.get('maxFPS', 30)))) if display is not None else 60
    config = configparser.ConfigParser()
    try:
        config.read(path)
        width = config.getint('Display', 'width', fallback=modes[0][0])
        height = config.getint('Display', 'height', fallback=modes[0][1])
        fps = config.getint('Display', 'fps', fallback=30)
        if display is not None:
            index = config.getint('Display', 'resolutionIndex', fallback=0)
            width, height = modes[index] if 0 <= index < len(modes) else modes[0]
        if (width, height) not in modes or fps not in (30, 60):
            raise ValueError('unsupported projection settings')
        return width, height, min(fps, maximum)
    except (ValueError, configparser.Error):
        return *modes[0], min(30, maximum)


def load_non_touch_keys(path='/home/defaultuser/.config/sailplay/display.ini'):
    """Return True when the user enabled non-touchscreen knob/button forwarding."""
    config = configparser.ConfigParser()
    try:
        config.read(path)
        return config.getboolean('Input', 'nonTouchKeys', fallback=False)
    except (ValueError, configparser.Error):
        return False


def load_non_touch_inversion(path='/home/defaultuser/.config/sailplay/display.ini'):
    """Return (reverse_vertical, reverse_horizontal) flags for knob/D-pad input."""
    config = configparser.ConfigParser()
    try:
        config.read(path)
        return (
            config.getboolean('Input', 'reverseVertical', fallback=False),
            config.getboolean('Input', 'reverseHorizontal', fallback=False),
        )
    except (ValueError, configparser.Error):
        return (False, False)

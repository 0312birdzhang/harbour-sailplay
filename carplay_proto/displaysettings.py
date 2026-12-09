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


def display_safe_insets(display):
    width, height = int(display['widthPixels']), int(display['heightPixels'])
    area = None
    view_areas = display.get('viewAreas')
    if isinstance(view_areas, (list, tuple)) and view_areas:
        first = view_areas[0]
        if isinstance(first, dict):
            area = first
    elif isinstance(display.get('safeArea'), dict):
        area = {'safeArea': display['safeArea']}
    if area is None:
        return (0, 0, 0, 0)
    try:
        base_x = int(area.get('originX', 0))
        base_y = int(area.get('originY', 0))
        safe = area.get('safeArea')
        if isinstance(safe, dict):
            origin_x = base_x + int(safe.get('originX', 0))
            origin_y = base_y + int(safe.get('originY', 0))
            safe_w = int(safe.get('widthPixels', area.get('widthPixels', width)))
            safe_h = int(safe.get('heightPixels', area.get('heightPixels', height)))
        else:
            origin_x = base_x
            origin_y = base_y
            safe_w = int(area.get('widthPixels', width))
            safe_h = int(area.get('heightPixels', height))
    except (TypeError, ValueError):
        return (0, 0, 0, 0)
    left = max(0, origin_x)
    top = max(0, origin_y)
    right = max(0, width - (origin_x + safe_w))
    bottom = max(0, height - (origin_y + safe_h))
    if width - left - right < 320 or height - top - bottom < 240:
        return (0, 0, 0, 0)
    return (left, top, right, bottom)


def publish_display(display, path='/run/sailplay-display.ini'):
    modes = display_modes(display)
    maximum = max(1, min(60, int(display.get('maxFPS', 30))))
    safe_left, safe_top, safe_right, safe_bottom = display_safe_insets(display)
    fd, temporary = tempfile.mkstemp(prefix='.sailplay-display-', dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(
                '[Display]\nwidth={}\nheight={}\nmaxFPS={}\n'
                'safeLeft={}\nsafeTop={}\nsafeRight={}\nsafeBottom={}\n'.format(
                    *modes[0], maximum, safe_left, safe_top, safe_right, safe_bottom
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

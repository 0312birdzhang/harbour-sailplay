"""Instrument cluster secondary video stream (AirPlay type=111).

Aligned with HyperCar cluster_screen.rs & docs/NAVIGATION.md:
- Discovers altScreen / type=111 displays from /info['displays'].
- Supports initialURL ('maps:/car/instrumentcluster/map') and showUI/stopUI.
- On teardown/rebuild, sends stream-only type=111 TEARDOWN and waits for HU
  acknowledgement BEFORE closing the secondary TCP socket (prevents DiPlay
  and similar receivers from treating early TCP EOF as a full disconnect).
"""
import os
import plistlib
import socket
import threading
from .rtspclient import connect
from .videodemo import ScreenEncoder, is_idr_nal

CLUSTER_MAP_URL = 'maps:/car/instrumentcluster/map'


def find_cluster_displays(info):
    """Extract instrument-cluster secondary displays (type=111) from /info."""
    displays = info.get('displays') if isinstance(info, dict) else None
    if not isinstance(displays, list):
        return []
    result = []
    for index, disp in enumerate(displays):
        if not isinstance(disp, dict):
            continue
        uuid = disp.get('uuid')
        if not isinstance(uuid, str) or not uuid:
            continue
        # Primary display is index 0 unless explicitly marked altScreen/type=111.
        is_cluster = (
            disp.get('type') == 111
            or disp.get('primaryInputDevice') is False
            or bool(disp.get('initialURL'))
            or index > 0
        )
        if not is_cluster:
            continue
        result.append({
            'uuid': uuid,
            'width': int(disp.get('widthPixels', 800) or 800),
            'height': int(disp.get('heightPixels', 480) or 480),
            'initialURL': disp.get('initialURL'),
            'viewAreas': disp.get('viewAreas') or [],
        })
    return result


class ClusterScreenSession:
    """Lifecycle manager for an AirPlay type=111 instrument cluster video stream."""

    def __init__(self, client, address, interface, shared, display, packet_profile='ios'):
        self.client = client
        self.address = address
        self.interface = interface
        self.shared = shared
        self.display = dict(display)
        self.packet_profile = packet_profile
        self.stream_id = None
        self.video = None
        self.encoder = None
        self.config = None
        self.need_idr = True
        self.showing = display.get('initialURL') == CLUSTER_MAP_URL
        self.lock = threading.RLock()

    def setup_description(self, stream_id=None):
        sid = stream_id or (int.from_bytes(os.urandom(7), 'big') or 1)
        return {
            'type': 111,
            'streamConnectionID': sid,
            'latencyMs': 75,
            'uuid': self.display['uuid'],
        }

    def start(self):
        with self.lock:
            if self.video is not None:
                return True
            sid = int.from_bytes(os.urandom(7), 'big') or 1
            desc = self.setup_description(sid)
            status, _, body = self.client.request(
                'SETUP', '/setup',
                plistlib.dumps({'streams': [desc]}, fmt=plistlib.FMT_BINARY),
                {'Content-Type': 'application/x-apple-binary-plist'})
            if status != 200:
                raise RuntimeError('cluster type=111 SETUP rejected status={}'.format(status))
            streams = plistlib.loads(body).get('streams', [])
            stream = next(s for s in streams if int(s.get('type', 0)) == 111)
            self.video = connect(self.address, int(stream['dataPort']), self.interface).sock
            self.stream_id = sid
            self.encoder = ScreenEncoder(self.shared, sid, self.packet_profile, codec=getattr(self, 'codec', 'h264'))
            self.config = None
            self.need_idr = True
            return True

    def handle_ui_event(self, event_type, uuid):
        """Handle showUI / stopUI events targeting this cluster display UUID."""
        if uuid != self.display['uuid']:
            return False
        if event_type == 'showUI':
            self.showing = True
            self.need_idr = True
            return True
        if event_type == 'stopUI':
            self.showing = False
            self.teardown()
            return True
        return False

    def send(self, config, nals, timestamp):
        with self.lock:
            if self.video is None or not self.showing:
                return False
            if self.need_idr and not any(is_idr_nal(n, getattr(self, 'codec', 'h264')) for n in nals):
                return False
            if config != self.config:
                self.video.sendall(self.encoder.config(
                    config, self.display['width'], self.display['height'], timestamp))
                self.config = config
            self.video.sendall(self.encoder.frame(
                nals, timestamp, self.display['width'], self.display['height']))
            self.need_idr = False
            return True

    def teardown(self):
        """Teardown type=111 BEFORE closing TCP socket so receivers do not treat EOF as session end."""
        with self.lock:
            if self.video is None:
                return None
            status = None
            try:
                payload = {'streams': [{'type': 111, 'uuid': self.display['uuid']}]}
                status, _, _ = self.client.request(
                    'TEARDOWN', '/',
                    plistlib.dumps(payload, fmt=plistlib.FMT_BINARY),
                    {'Content-Type': 'application/x-apple-binary-plist'})
            except Exception:
                pass
            finally:
                try:
                    self.video.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    self.video.close()
                except OSError:
                    pass
                self.video = None
                self.stream_id = None
                self.config = None
                self.need_idr = True
            return status

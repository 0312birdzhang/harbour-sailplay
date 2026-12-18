"""iAP2 File Transfer session (v1/v2) for NowPlaying album artwork.

Aligned with HyperCar docs/INPUT-AND-VOICE.md:
- Transfer IDs cycle in 0x80..0xFF and persist across link resyncs.
- v1 SETUP: 10 bytes [transfer_id:1B][cmd=0x04:1B][total_size:8B BE]
- v2 SETUP: 12 bytes [transfer_id:1B][cmd=0x04:1B][total_size:8B BE][file_type=0x0002:2B BE]
- Waits for START (0x05), sends DATA (0x00) chunks bounded by peer max_length,
  terminates final chunk with LAST (0x40), and completes on SUCCESS (0x06).
"""
import struct

CMD_DATA = 0x00
CMD_CANCEL = 0x01
CMD_FAILURE = 0x02
CMD_SETUP = 0x04
CMD_START = 0x05
CMD_SUCCESS = 0x06
CMD_LAST_DATA = 0x40
CMD_FIRST_AND_ONLY = 0xC0

FILE_TYPE_ARTWORK = 0x0002


class FileTransferSession:
    """Bounded iAP2 file-transfer sender for album artwork (v1 or v2)."""

    def __init__(self, version=2, max_chunk_bytes=1024):
        if version not in (1, 2):
            raise ValueError('unsupported iAP2 file transfer version')
        self.version = version
        self.max_chunk_bytes = max(64, int(max_chunk_bytes))
        self._next_id = 0x80
        self.active_id = None
        self.payload = b''
        self.offset = 0
        self.state = 'idle'  # idle | setup_sent | transferring | complete | cancelled

    def _allocate_id(self):
        tid = self._next_id
        self._next_id = 0x80 if tid >= 0xFF else tid + 1
        return tid

    def begin(self, data, file_type=FILE_TYPE_ARTWORK):
        """Start a new transfer and return the SETUP datagram bytes."""
        if not isinstance(data, (bytes, bytearray)) or not data:
            raise ValueError('file transfer payload must be non-empty bytes')
        tid = self._allocate_id()
        self.active_id = tid
        self.payload = bytes(data)
        self.offset = 0
        self.state = 'setup_sent'
        if self.version >= 2:
            return struct.pack('>BBQ H', tid, CMD_SETUP, len(self.payload), file_type & 0xFFFF)
        return struct.pack('>BBQ', tid, CMD_SETUP, len(self.payload))

    def on_peer_packet(self, raw):
        """Process a peer file-transfer control packet. Returns updated state."""
        if not raw or len(raw) < 2:
            return self.state
        tid, cmd = raw[0], raw[1]
        if tid != self.active_id:
            return self.state
        if cmd == CMD_START and self.state == 'setup_sent':
            self.state = 'transferring'
        elif cmd == CMD_SUCCESS and self.state == 'transferring' and self.offset >= len(self.payload):
            self.state = 'complete'
        elif cmd in (CMD_CANCEL, CMD_FAILURE):
            self.state = 'cancelled'
            self.payload = b''
            self.offset = 0
        return self.state

    def next_chunk(self):
        """Return the next DATA/LAST datagram when transferring, or None if done/not ready."""
        if self.state != 'transferring' or self.offset >= len(self.payload):
            return None
        chunk = self.payload[self.offset:self.offset + self.max_chunk_bytes]
        is_first = self.offset == 0
        self.offset += len(chunk)
        is_last = self.offset >= len(self.payload)
        if is_first and is_last:
            cmd = CMD_FIRST_AND_ONLY
        elif is_last:
            cmd = CMD_LAST_DATA
        else:
            cmd = CMD_DATA
        return bytes([self.active_id, cmd]) + chunk

    def cancel(self):
        """Cancel active transfer and return CANCEL datagram, or None if idle."""
        if self.active_id is None or self.state in ('idle', 'complete', 'cancelled'):
            return None
        tid = self.active_id
        self.state = 'cancelled'
        self.payload = b''
        self.offset = 0
        return bytes([tid, CMD_CANCEL])

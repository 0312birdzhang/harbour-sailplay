"""iAP2 Identification contract aligned with iOS 24A446 accessoryd behavior.

Covers 0x1D00/0x1D01/0x1D02/0x1D03/0x1D05/0x1D06:
- Tracks parsed required-success fields separately from mere field presence.
- Separates MessagesSentByAccessory (id=6) and MessagesRcvdFromDevice (id=7).
- Encodes 0x1D03 IdentificationRejected using void 4-byte TLVs for field
  rejections and BE16 message-ID lists for id=6/7 without invented reason bytes.
- Supports 0x1D06 IdentificationUpdate incremental updates and 0x1D05 cancel.
"""
import struct
from .wire import Frame, ProtocolError, encode_param

MSG_START_IDENTIFICATION = 0x1D00
MSG_IDENTIFICATION_INFO = 0x1D01
MSG_IDENTIFICATION_ACCEPTED = 0x1D02
MSG_IDENTIFICATION_REJECTED = 0x1D03
MSG_CANCEL_IDENTIFICATION = 0x1D05
MSG_IDENTIFICATION_UPDATE = 0x1D06

REQUIRED_FIELD_IDS = frozenset((0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 12, 13))

STRING_FIELDS = {
    0: 'name',
    1: 'model',
    2: 'manufacturer',
    3: 'serial_number',
    4: 'firmware_version',
    5: 'hardware_version',
    12: 'current_language',
    34: 'ppid',
}

# Raw transport kind -> required transport component parameter ID (24A446 spec 12 §4)
TRANSPORT_COMPONENT_BY_KIND = {
    0: 15,  # USBDeviceTransportComponent
    2: 17,  # BluetoothTransportComponent
    3: 17,  # BluetoothTransportComponent
    4: 24,  # WirelessCarPlayTransportComponent
    6: 14,  # SerialTransportComponent
    8: 16,  # USBHostTransportComponent
}


def decode_nul_string(payload):
    """Decode an iAP2 NUL-terminated string parameter (framing requires trailing NUL)."""
    if not payload or not payload.endswith(b'\x00'):
        raise ProtocolError('unterminated iAP2 string parameter')
    raw = payload[:-1]
    # Preserve C-string semantics if an interior NUL is present.
    nul = raw.find(b'\x00')
    if nul != -1:
        raw = raw[:nul]
    return raw.decode('utf-8', errors='replace')


def decode_message_id_list(payload):
    """Decode even-length BE16 message ID sequence."""
    if len(payload) % 2:
        raise ProtocolError('odd-length iAP2 message ID list')
    count = len(payload) // 2
    if not count:
        return []
    return list(struct.unpack('>' + 'H' * count, payload))


def build_identification_rejected(rejected_field_ids=(), rejected_sent_ids=(),
                                  rejected_received_ids=()):
    """Build a 0x1D03 IdentificationRejected frame per 24A446 accessoryd.

    - Ordinary field rejections are 4-byte void TLVs (length=4, id=field_id, no body).
    - Direction 0 (param 6) and direction 1 (param 7) carry packed BE16 IDs.
    """
    parts = []
    seen = set()
    for field_id in rejected_field_ids:
        if field_id in seen:
            continue
        seen.add(field_id)
        parts.append(encode_param(field_id & 0xFFFF, b''))
    sent = [mid for mid in rejected_sent_ids if mid != 0x00FF]
    if sent or (rejected_sent_ids is not None and isinstance(rejected_sent_ids, list) and len(rejected_sent_ids) == 0 and 6 in seen):
        if sent:
            parts.append(encode_param(6, struct.pack('>' + 'H' * len(sent), *sent)))
    rcvd = [mid for mid in rejected_received_ids if mid != 0x00FF]
    if rcvd:
        parts.append(encode_param(7, struct.pack('>' + 'H' * len(rcvd), *rcvd)))
    return Frame(MSG_IDENTIFICATION_REJECTED, b''.join(parts))


class IdentificationState:
    """Tracks iAP2 identification lifecycle on a single link generation.

    States mirror accessoryd's local identification state machine:
      0 = idle (ready to send 1D00)
      1 = awaiting 1D01 after 1D00
      2 = accepting (1D02 queued)
      3 = rejected (1D03 sent, ready for resubmitted 1D01)
      6 = accepted (published)
    """

    def __init__(self, transport='bluetooth'):
        self.transport = transport
        self.state = 0
        self.fields = {}
        self.supported_languages = []
        self.sent_messages = set()      # param 6: accessory -> phone
        self.received_messages = set()  # param 7: phone -> accessory
        self.power_source_type = None
        self.max_current_ma = None
        self.transport_components = {}  # param_id -> count
        self.required_success = set()
        self.present_ids = []
        self.local_rejection_reasons = []
        self.submissions = 0

    def start(self):
        """Return 0x1D00 StartIdentification when idle."""
        if self.state != 0:
            return None
        self.state = 1
        return Frame(MSG_START_IDENTIFICATION, b'')

    def cancel(self):
        """Handle 0x1D05 CancelIdentification."""
        self.state = 0
        self.required_success.clear()
        self.local_rejection_reasons.clear()

    def is_incoming_declared(self, message_id):
        return not self.sent_messages or message_id in self.sent_messages

    def is_outgoing_declared(self, message_id):
        return not self.received_messages or message_id in self.received_messages

    def missing_required_fields(self):
        return sorted(REQUIRED_FIELD_IDS - self.required_success)

    def missing_transport_component(self):
        kind = 2 if self.transport == 'bluetooth' else (4 if self.transport == 'airplay' else None)
        if kind is None:
            return None
        needed = TRANSPORT_COMPONENT_BY_KIND.get(kind)
        if needed is not None and not self.transport_components.get(needed, 0):
            return needed
        return None

    def process_info(self, frame, strict=False):
        """Process 0x1D01 IdentificationInformation.

        Returns (accepted_bool, response_frame_or_None, diagnostics_dict).
        In non-strict mode (default for real-world head-unit compatibility),
        missing optional/unpopulated fields are logged in diagnostics while
        malformed message lists or invalid states still produce 0x1D03.
        """
        if frame.message_id != MSG_IDENTIFICATION_INFO:
            raise ProtocolError('expected 0x1D01 IdentificationInformation')
        if self.state not in (1, 3):
            # Allow late/unsolicited 1D01 if state==0 on tolerant head units,
            # but record the unexpected state transition.
            if strict:
                return False, None, {'error': 'unexpected_state', 'state': self.state}

        self.submissions += 1
        self.fields = {}
        self.supported_languages = []
        self.sent_messages = set()
        self.received_messages = set()
        self.power_source_type = None
        self.max_current_ma = None
        self.transport_components = {}
        self.required_success = set()
        self.present_ids = []
        self.local_rejection_reasons = []
        rejected_fields = []

        try:
            params = frame.parameters()
        except ValueError as error:
            self.local_rejection_reasons.append('malformed_tlv:{}'.format(type(error).__name__))
            if strict:
                self.state = 3
                return False, build_identification_rejected(rejected_field_ids=()), self.summary()
            self.state = 6
            return True, Frame(MSG_IDENTIFICATION_ACCEPTED, b''), self.summary()

        for param in params:
            pid = param.id
            payload = param.payload
            self.present_ids.append((pid, len(payload)))
            if pid in STRING_FIELDS:
                try:
                    self.fields[STRING_FIELDS[pid]] = decode_nul_string(payload)
                    if pid in REQUIRED_FIELD_IDS:
                        self.required_success.add(pid)
                except ProtocolError:
                    self.local_rejection_reasons.append('bad_string:{}'.format(pid))
                    rejected_fields.append(pid)
            elif pid == 6:
                try:
                    self.sent_messages = set(decode_message_id_list(payload))
                    self.required_success.add(6)
                except ProtocolError:
                    self.local_rejection_reasons.append('odd_msg_list:6')
                    rejected_fields.append(6)
            elif pid == 7:
                try:
                    self.received_messages = set(decode_message_id_list(payload))
                    self.required_success.add(7)
                except ProtocolError:
                    self.local_rejection_reasons.append('odd_msg_list:7')
                    rejected_fields.append(7)
            elif pid == 8:
                if len(payload) == 1:
                    self.power_source_type = payload[0]
                    self.required_success.add(8)
                else:
                    self.local_rejection_reasons.append('bad_u8:8')
                    rejected_fields.append(8)
            elif pid == 9:
                if len(payload) == 2:
                    self.max_current_ma = struct.unpack('>H', payload)[0]
                    self.required_success.add(9)
                else:
                    self.local_rejection_reasons.append('bad_u16:9')
                    rejected_fields.append(9)
            elif pid == 13:
                try:
                    lang = decode_nul_string(payload)
                    if lang in self.supported_languages:
                        self.local_rejection_reasons.append('duplicate_language:13')
                        rejected_fields.append(13)
                    else:
                        self.supported_languages.append(lang)
                        self.required_success.add(13)
                except ProtocolError:
                    self.local_rejection_reasons.append('bad_string:13')
                    rejected_fields.append(13)
            elif pid in (14, 15, 16, 17, 24, 26):
                self.transport_components[pid] = self.transport_components.get(pid, 0) + 1
            elif pid == 19:
                # Reserved ID 19 is explicitly rejected by accessoryd core.
                self.local_rejection_reasons.append('reserved_id:19')
                rejected_fields.append(19)

        if strict:
            for missing_id in self.missing_required_fields():
                self.local_rejection_reasons.append('missing_required:{}'.format(missing_id))
                rejected_fields.append(missing_id)
            missing_comp = self.missing_transport_component()
            if missing_comp is not None:
                self.local_rejection_reasons.append('missing_transport_component:{}'.format(missing_comp))
                rejected_fields.append(missing_comp)

        if rejected_fields and (strict or 6 in rejected_fields or 7 in rejected_fields):
            self.state = 3
            return False, build_identification_rejected(rejected_field_ids=rejected_fields), self.summary()

        self.state = 6
        return True, Frame(MSG_IDENTIFICATION_ACCEPTED, b''), self.summary()

    def process_update(self, frame):
        """Process 0x1D06 IdentificationUpdate (incremental field update)."""
        if frame.message_id != MSG_IDENTIFICATION_UPDATE:
            raise ProtocolError('expected 0x1D06 IdentificationUpdate')
        updated = []
        for param in frame.parameters():
            pid = param.id
            if pid in STRING_FIELDS:
                self.fields[STRING_FIELDS[pid]] = decode_nul_string(param.payload)
                updated.append(STRING_FIELDS[pid])
            elif pid == 8 and len(param.payload) == 1:
                self.power_source_type = param.payload[0]
                updated.append('power_source_type')
            elif pid == 9 and len(param.payload) == 2:
                self.max_current_ma = struct.unpack('>H', param.payload)[0]
                updated.append('max_current_ma')
            elif pid == 13:
                lang = decode_nul_string(param.payload)
                if lang not in self.supported_languages:
                    self.supported_languages.append(lang)
                updated.append('supported_languages')
        return updated

    def summary(self):
        """Privacy-safe diagnostic summary (excludes raw serial number)."""
        return {
            'state': self.state,
            'submissions': self.submissions,
            'name': self.fields.get('name'),
            'model': self.fields.get('model'),
            'manufacturer': self.fields.get('manufacturer'),
            'firmware_version': self.fields.get('firmware_version'),
            'hardware_version': self.fields.get('hardware_version'),
            'has_serial': bool(self.fields.get('serial_number')),
            'current_language': self.fields.get('current_language'),
            'supported_languages': list(self.supported_languages),
            'power_source_type': self.power_source_type,
            'max_current_ma': self.max_current_ma,
            'transport_components': dict(self.transport_components),
            'required_success_count': len(self.required_success),
            'missing_required': self.missing_required_fields(),
            'missing_transport_component': self.missing_transport_component(),
            'sent_count': len(self.sent_messages),
            'received_count': len(self.received_messages),
            'local_rejection_reasons': list(self.local_rejection_reasons),
        }

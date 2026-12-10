"""Encode iAP2 route guidance and parse receiver subscriptions."""

import struct

from .wire import Frame, ProtocolError, encode_param


START = 0x5200
ROUTE = 0x5201
MANEUVER = 0x5202
STOP = 0x5203
LANE = 0x5204


def _integer(value, width):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProtocolError("navigation integer required")
    if not 0 <= value < (1 << (8 * width)):
        raise ProtocolError("navigation integer out of range")
    return value.to_bytes(width, "big")


def _text(value, max_code_units=30):
    """Limit receiver text without splitting a Unicode scalar or UTF-8 byte."""
    if not isinstance(value, str) or "\0" in value:
        raise ProtocolError("navigation text must be a string without NUL")
    # Validate even the suffix that will not be transmitted.
    value.encode("utf-8")
    result = []
    units = 0
    for character in value:
        length = 2 if ord(character) > 0xffff else 1
        if units + length > max_code_units:
            break
        result.append(character)
        units += length
    return "".join(result).encode("utf-8") + b"\0"


def route_update(state, maneuver_state, current_road, destination,
                 remaining_seconds, remaining_display, remaining_units,
                 next_display, next_units, component=None, index=None,
                 next_meters=None, remaining_meters=None, *,
                 maneuver_count=None, lane_index=None, lane_showing=None):
    """Encode the route snapshot with optional maneuver and lane state.

    State and unit enums are raw iAP2 values, not Organic Maps enums.
    Remaining time is seconds, not an absolute ETA or floating-point value.
    """
    fields = [(1, _integer(state, 1)), (2, _integer(maneuver_state, 1)),
              (3, _text(current_road)), (4, _text(destination)),
              (6, _integer(remaining_seconds, 8)),
              (8, _text(remaining_display)), (9, _integer(remaining_units, 1)),
              (11, _text(next_display)), (12, _integer(next_units, 1))]
    if component is not None:
        fields.insert(0, (0, _integer(component, 2)))
    if next_meters is not None:
        fields.append((10, _integer(next_meters, 4)))
    if remaining_meters is not None:
        fields.append((7, _integer(remaining_meters, 4)))
    if index is not None:
        fields.append((13, _integer(index, 2)))
    elif maneuver_count == 0:
        fields.append((13, b''))
    if maneuver_count is not None:
        fields.append((14, _integer(maneuver_count, 2)))
    if lane_index is not None:
        fields.append((16, _integer(lane_index, 2)))
    if lane_showing is not None:
        fields.append((18, _integer(lane_showing, 1)))
    return Frame(ROUTE, b"".join(encode_param(key, value) for key, value in fields))


def maneuver_information(maneuver_type, after_road, driving_side, component=None, index=None):
    """Build the fields forwarded to the meter; enums are raw iAP2 values."""
    fields = [(3, _integer(maneuver_type, 1)), (4, _text(after_road)),
              (8, _integer(driving_side, 1))]
    if component is not None:
        fields.insert(0, (0, _integer(component, 2)))
    if index is not None:
        fields.insert(1 if component is not None else 0, (1, _integer(index, 2)))
    return Frame(MANEUVER, b"".join(encode_param(key, value) for key, value in fields))


def lane_information(component, index, lanes):
    """Encode one lane event with a repeated LaneInformations parameter."""
    fields = [encode_param(0, _integer(component, 2)), encode_param(1, _integer(index, 2))]
    for position, (status, angles) in enumerate(lanes):
        info = encode_param(0, _integer(position, 2)) + encode_param(1, _integer(status, 1))
        info += encode_param(2, b''.join(struct.pack('>h', angle) for angle in angles))
        if len(angles) > 1:
            # The provider recommends the lane but supplies no preferred branch.
            # Use the unknown-angle sentinel to suppress the receiver's first-angle fallback.
            info += encode_param(3, struct.pack('>h', 1000))
        fields.append(encode_param(2, info))
    return Frame(LANE, b''.join(fields))


class NavigationSubscription:
    """Track the receiver's subscription on the current iAP2 link.

    Parse before mutating so a malformed request cannot erase a valid one.
    The HSAE stop implementation serializes its component ID in host order;
    accept that byte order only when it matches the active component.
    """

    def __init__(self):
        self.component = None
        self.options = frozenset()

    def offer(self, frame):
        if frame.message_id not in (START, STOP):
            return False
        parameters = {}
        for parameter in frame.parameters():
            if parameter.id in parameters:
                raise ProtocolError("duplicate navigation subscription parameter")
            parameters[parameter.id] = parameter.payload
        component = parameters.get(0)
        if component is None or len(component) != 2:
            raise ProtocolError("navigation subscription needs a 16-bit component ID")
        identifier = struct.unpack(">H", component)[0]
        if frame.message_id == START:
            for key in (1, 2, 3):
                if key in parameters and parameters[key]:
                    raise ProtocolError("navigation subscription option must be empty")
            self.component = identifier
            self.options = frozenset(key for key in parameters if key in (1, 2, 3))
        elif self.component in (identifier, struct.unpack("<H", component)[0]):
            self.component = None
            self.options = frozenset()
        else:
            return False
        return True

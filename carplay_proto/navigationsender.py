"""Subscription-gated provider-neutral guidance on the existing iAP2 link queue."""
import logging
from .navigation import LANE, MANEUVER, ROUTE, lane_information, maneuver_information, route_update
from .navigationadapter import meters, organicmaps_snapshot

# Navigation1 maneuver names use the receiver vocabulary verified with DiPlay.
MANEUVERS = {'unknown': 0, 'continue': 3, 'slight-right': 14, 'turn-right': 2,
             'sharp-right': 48, 'slight-left': 13, 'turn-left': 1, 'sharp-left': 47,
             'uturn': 4, 'roundabout-enter': 6, 'roundabout-exit': 7,
             'roundabout-continue': 6, 'arrive': 10, 'exit-left': 13, 'exit-right': 14}
EXTENDED_MANEUVERS = {'exit-left': 22, 'exit-right': 23, 'slight-left': 49, 'slight-right': 50}
LANE_ANGLES = {'left': -90, 'slight-left': -45, 'straight': 0,
               'slight-right': 45, 'right': 90, 'uturn': 180}
MAX_LANES = 8


def display(value):
    # HSAE maps iAP2 unit 0 to kilometers and unit 2 to meters.
    return (format(value / 1000, '.1f'), 0) if value >= 1000 else (str(value), 2)


def lane_geometry(lanes):
    if not isinstance(lanes, (list, tuple)) or len(lanes) > MAX_LANES:
        return ()
    result = []
    for lane in lanes:
        directions = lane.get('directions') if isinstance(lane, dict) else None
        if not isinstance(directions, (list, tuple)):
            return ()
        angles = tuple(dict.fromkeys(LANE_ANGLES[direction] for direction in directions
                                     if isinstance(direction, str) and direction in LANE_ANGLES))
        if not angles:
            return ()
        result.append((int(lane.get('active') is True), angles))
    return tuple(result)


class NavigationSender:
    def __init__(self):
        self.reset()

    def reset(self):
        self.component = None
        self.active = None
        self.last = None
        self.lanes = ()
        self.lane_index = -1

    def frames(self, snapshot, subscription, received_messages):
        component = subscription.component
        if component is None or not {ROUTE, MANEUVER} <= received_messages:
            self.reset()
            return []
        if component != self.component:
            self.reset()
            self.component = component
        if snapshot and 'turn' in snapshot['navigation']:
            snapshot = organicmaps_snapshot(snapshot)
        nav = snapshot['navigation'] if snapshot else {}
        # A receiver advertising 0x5204 accepts extended route and lane state.
        extended = LANE in received_messages
        if nav.get('state') != 'active' or nav.get('mode', 'driving') != 'driving':
            if self.active is False or (self.active is None and not extended):
                return []
            self.active = False
            self.last = None
            self.lanes = ()
            # HSAE forwards the legacy state 2 through its end-guidance path.
            # MIB2Q clears its guidance cache on state 0 (NoRouteSet).
            logging.info('navigation tx clear component=%s reason=%s', component, nav.get('state', 'expired'))
            return [route_update(0 if extended else 2, 0, '', '', 0, '0', 2, '0', 2,
                                 component=component, next_meters=0, remaining_meters=0,
                                 maneuver_count=0 if extended else None,
                                 lane_showing=0 if extended else None)]
        signature = (snapshot['providerId'], snapshot['instanceId'], snapshot['sequence'])
        if signature == self.last:
            return []
        next_m = round(min(0xffffffff, nav['nextDistanceMeters']))
        remaining_m = round(min(0xffffffff, nav['remainingDistanceMeters']))
        next_text, next_unit = display(next_m)
        remaining_text, remaining_unit = display(remaining_m)
        maneuver = nav['maneuver']
        turn = MANEUVERS[maneuver]
        if extended:
            turn = EXTENDED_MANEUVERS.get(maneuver, turn)
        if maneuver == 'roundabout-exit' and 1 <= nav['exitNumber'] <= 19:
            turn = 27 + nav['exitNumber']
        side = 1 if nav['drivingSide'] == 'left' else 0
        result = [maneuver_information(turn, nav['nextRoad'], side, component, 0)]
        lanes = lane_geometry(nav.get('lanes')) if extended else ()
        if lanes and (lanes != self.lanes or self.last is None or signature[:2] != self.last[:2]):
            self.lane_index = (self.lane_index + 1) & 0xffff
            result.append(lane_information(component, self.lane_index, lanes))
        result.append(route_update(1, 1, nav['currentRoad'], nav['destination'],
                                   min(nav['remainingSeconds'], 0xffffffffffffffff),
                                   remaining_text, remaining_unit, next_text, next_unit,
                                   component, 0, next_m, remaining_m,
                                   maneuver_count=1 if extended else None,
                                   lane_index=self.lane_index if lanes else None,
                                   lane_showing=int(bool(lanes)) if extended else None))
        self.lanes = lanes
        self.last = signature
        self.active = True
        logging.info('navigation tx component=%s sequence=%s turn=%s next_m=%s '
                     'next_display=%s next_unit=%s remaining_m=%s remaining_display=%s '
                     'remaining_unit=%s frames=%s', component, snapshot['sequence'],
                     turn, next_m, next_text, next_unit, remaining_m, remaining_text, remaining_unit,
                     ','.join(format(frame.message_id, '04x') for frame in result))
        return result

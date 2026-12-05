"""Async network handoff & endpoint fusion aligned with CarVeX spec 21 & 83.

Provides generation-guarded, single-consumer endpoint fusion across:
- 0x5703 AccessoryWiFiConfigurationInformation (Wi-Fi credentials)
- 0x4301 CarPlayStartSession (addresses + AirPlay port, may arrive late)
- Bonjour / mDNS discovery candidates (host + port)

Once committed for a generation, late/stale updates cannot mutate the active
endpoint plan, and duplicate addresses/ports are deduplicated deterministically.
"""
import ipaddress
import threading


class EndpointCandidate:
    __slots__ = ('address', 'port', 'source')

    def __init__(self, address, port, source):
        self.address = address
        self.port = int(port)
        self.source = source

    def key(self):
        return (self.address, self.port)

    def __repr__(self):
        return 'EndpointCandidate({!r}, {}, source={!r})'.format(
            self.address, self.port, self.source)


class EndpointFusion:
    """Single-consumer, generation-guarded fusion of Wi-Fi and AirPlay endpoints."""

    def __init__(self):
        self._lock = threading.Lock()
        self._generation = 0
        self._committed = False
        self._wifi = None
        self._candidates = []
        self._seen = set()

    @property
    def generation(self):
        with self._lock:
            return self._generation

    @property
    def committed(self):
        with self._lock:
            return self._committed

    def reset(self):
        """Advance generation and clear state for a fresh connection attempt."""
        with self._lock:
            self._generation += 1
            self._committed = False
            self._wifi = None
            self._candidates = []
            self._seen = set()
            return self._generation

    def offer_wifi(self, wifi_config, generation=None):
        """Record 0x5703 Wi-Fi credentials if generation matches and not frozen."""
        with self._lock:
            if generation is not None and generation != self._generation:
                return False
            if self._committed:
                return False
            self._wifi = wifi_config
            return True

    def offer_start_session(self, start_session, generation=None):
        """Merge 0x4301 CarPlayStartSession (including late arrivals before commit)."""
        with self._lock:
            if generation is not None and generation != self._generation:
                return False
            if self._committed:
                return False
            if start_session.wifi is not None:
                self._wifi = start_session.wifi
            for addr in start_session.addresses:
                self._add_candidate_locked(addr, start_session.port, 'iap2-4301')
            return True

    def offer_bonjour(self, address, port, generation=None):
        """Merge a Bonjour/mDNS resolved AirPlay endpoint."""
        with self._lock:
            if generation is not None and generation != self._generation:
                return False
            if self._committed:
                return False
            return self._add_candidate_locked(address, port, 'bonjour')

    def offer_gateway_fallback(self, address, port=7000, generation=None):
        """Merge gateway fallback (e.g. Honda Civic units that omit 0x4301)."""
        with self._lock:
            if generation is not None and generation != self._generation:
                return False
            if self._committed:
                return False
            return self._add_candidate_locked(address, port, 'gateway-fallback')

    def _add_candidate_locked(self, address, port, source):
        try:
            normalized = str(ipaddress.ip_address(address.split('%')[0]))
        except ValueError:
            return False
        port = int(port)
        if not 1 <= port <= 65535:
            return False
        key = (normalized, port)
        if key in self._seen:
            return False
        self._seen.add(key)
        self._candidates.append(EndpointCandidate(normalized, port, source))
        return True

    def commit(self, generation=None):
        """Freeze this generation and return (wifi, ordered_candidates).

        Ordering preserves source priority (iap2-4301 > bonjour > gateway-fallback)
        and prefers IPv4 before link-local IPv6 within the same source.
        """
        with self._lock:
            if generation is not None and generation != self._generation:
                raise RuntimeError('stale endpoint fusion generation')
            self._committed = True
            source_rank = {'iap2-4301': 0, 'bonjour': 1, 'gateway-fallback': 2}
            ordered = sorted(
                self._candidates,
                key=lambda c: (source_rank.get(c.source, 9), 1 if ':' in c.address else 0),
            )
            return self._wifi, list(ordered)

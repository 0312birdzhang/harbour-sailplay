"""Structured stage-by-stage connection diagnostics (CarVeX spec 40).

Tracks the canonical wireless CarPlay progression:
  BLUETOOTH -> DETECT -> SYN_SYNACK_ACK -> IDENTIFICATION -> AUTH
  -> WIFI_HANDOFF -> ENDPOINT_DISCOVERY -> AIRPLAY_CONTROL
  -> RTSP_SETUP -> MEDIA_ACTIVE

Records the first diverging stage, last transmitted message, next expected
message and elapsed time per attempt_id so logs localize root failures
rather than only the final socket exception.
"""
import time
import uuid

STAGES = (
    'BLUETOOTH',
    'DETECT',
    'SYN_SYNACK_ACK',
    'IDENTIFICATION',
    'AUTH',
    'WIFI_HANDOFF',
    'ENDPOINT_DISCOVERY',
    'AIRPLAY_CONTROL',
    'RTSP_SETUP',
    'MEDIA_ACTIVE',
)


class StageTracker:
    def __init__(self, attempt_id=None, clock=time.monotonic):
        self.attempt_id = attempt_id or uuid.uuid4().hex[:12]
        self.clock = clock
        self.started_at = clock()
        self.stage = 'BLUETOOTH'
        self.last_tx = None
        self.next_expected = None
        self.first_failure = None
        self.history = []

    def enter(self, stage, last_tx=None, next_expected=None):
        if stage not in STAGES:
            raise ValueError('unknown diagnostic stage: {}'.format(stage))
        now = self.clock()
        self.stage = stage
        if last_tx is not None:
            self.last_tx = last_tx
        if next_expected is not None:
            self.next_expected = next_expected
        self.history.append((stage, round((now - self.started_at) * 1000.0, 1)))

    def fail(self, reason, stage=None):
        if self.first_failure is None:
            now = self.clock()
            self.first_failure = {
                'attempt_id': self.attempt_id,
                'stage': stage or self.stage,
                'reason': reason,
                'last_tx': self.last_tx,
                'next_expected': self.next_expected,
                'elapsed_ms': round((now - self.started_at) * 1000.0, 1),
            }
        return self.first_failure

    def format_summary(self):
        elapsed_ms = round((self.clock() - self.started_at) * 1000.0, 1)
        if self.first_failure:
            f = self.first_failure
            return (
                'attempt={} firstFailureStage={} reason={} lastTx={} '
                'nextExpected={} elapsedMs={:.1f}'
            ).format(f['attempt_id'], f['stage'], f['reason'],
                     f['last_tx'], f['next_expected'], f['elapsed_ms'])
        return 'attempt={} stage={} lastTx={} nextExpected={} elapsedMs={:.1f}'.format(
            self.attempt_id, self.stage, self.last_tx, self.next_expected, elapsed_ms)

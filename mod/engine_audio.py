"""Engine audio thrust drive & one-shot state machine (pure logic, no game memory).

Maps Sultan's commanded body acceleration (right, up, forward) and boost state onto:
- Pl_Ship_Thrust RTPC (0..100, with active HIRC modulation curves spanning 0..25),
  saturating unboosted full thrust cleanly at 25.0, pushing higher under boost,
  and smoothing down to 0.0 idle on coast;
- Edge one-shot events (Pl_Ship_Thrust_OneShots, Pl_Ship_Thrust_Reverse_OneShots,
  Pl_Ship_Boost_Start, Pl_Ship_Boost_Stop) with hysteresis and cooldowns to avoid
  stick-jitter chatter.
"""
import math

import ship_alarms

ACTIVE_CURVE_MAX = 25.0
BOOST_FLOOR_RTPC = 35.0
RTPC_MAX = 100.0

DEFAULT_RISE_RATE = 150.0   # RTPC units / s (0..25 in ~0.17 s)
DEFAULT_FALL_RATE = 35.0    # RTPC units / s (25..0 spool-down in ~0.71 s)
ONSET_HIGH = 0.15           # normalized forward/retro threshold to trigger onset
ONSET_LOW = 0.05            # hysteresis reset threshold
DEFAULT_ONSET_COOLDOWN = 0.60
DEFAULT_BOOST_COOLDOWN = 0.25

EVENT_NAMES = (
    'Pl_Ship_Thrust_OneShots',
    'Pl_Ship_Thrust_Reverse_OneShots',
    'Pl_Ship_Boost_Start',
    'Pl_Ship_Boost_Stop',
)
EVENT_IDS = {name: ship_alarms.wwise_id(name) for name in EVENT_NAMES}


def _finite_vec3(vec):
    if vec is None or len(vec) != 3:
        return None
    x, y, z = vec
    if not (isinstance(x, (int, float)) and isinstance(y, (int, float)) and isinstance(z, (int, float))):
        return None
    if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
        return None
    return float(x), float(y), float(z)


def compute_target_rtpc(command_accel_body, forward_authority, boost_active):
    """Map commanded body acceleration to Pl_Ship_Thrust RTPC target (0..100).

    Active HIRC curves span 0..25; unboosted full thrust saturates at 25.0 and
    active boost pushes into 35..100.
    """
    vec = _finite_vec3(command_accel_body)
    if vec is None or not isinstance(forward_authority, (int, float)) or not math.isfinite(forward_authority):
        return 0.0
    if forward_authority <= 0.0:
        return 0.0
    mag = math.hypot(*vec)
    norm = mag / float(forward_authority)
    scaled = norm * ACTIVE_CURVE_MAX
    if boost_active:
        if mag <= 1e-6:
            return 0.0
        return min(RTPC_MAX, max(BOOST_FLOOR_RTPC, scaled))
    return min(ACTIVE_CURVE_MAX, scaled)


class EngineAudioController:
    """Stateful RTPC smoother and edge one-shot tracker for Sultan thrust audio."""

    def __init__(self, values=None, *, rise_rate=DEFAULT_RISE_RATE, fall_rate=DEFAULT_FALL_RATE,
                 onset_high=ONSET_HIGH, onset_low=ONSET_LOW,
                 onset_cooldown=DEFAULT_ONSET_COOLDOWN, boost_cooldown=DEFAULT_BOOST_COOLDOWN):
        self.values = dict(values) if values else {}
        self.rise_rate = float(rise_rate)
        self.fall_rate = float(fall_rate)
        self.onset_high = float(onset_high)
        self.onset_low = float(onset_low)
        self.onset_cooldown = float(onset_cooldown)
        self.boost_cooldown = float(boost_cooldown)
        self.reset()

    def reset(self):
        self.rtpc = 0.0
        self.target = 0.0
        self.elapsed = 0.0
        self._forward_on = False
        self._reverse_on = False
        self._boost_on = False
        self._last_forward_at = -1e9
        self._last_reverse_at = -1e9
        self._last_boost_at = -1e9
        self.events_emitted = 0
        self.last_event = None

    def _advance_rtpc(self, target, dt):
        self.target = target
        if dt <= 0.0:
            return self.rtpc
        delta = target - self.rtpc
        if delta > 0.0:
            self.rtpc = min(target, self.rtpc + self.rise_rate * dt)
        elif delta < 0.0:
            self.rtpc = max(target, self.rtpc - self.fall_rate * dt)
        self.rtpc = min(RTPC_MAX, max(0.0, self.rtpc))
        return self.rtpc

    def _track_edges(self, vec, forward_authority, boost_active):
        events = []
        fwd_norm = 0.0
        rev_norm = 0.0
        if vec is not None and isinstance(forward_authority, (int, float)) and math.isfinite(forward_authority) and forward_authority > 0.0:
            forward = vec[2] / float(forward_authority)
            if forward > 0.0:
                fwd_norm = forward
            elif forward < 0.0:
                rev_norm = -forward

        if self._forward_on:
            if fwd_norm <= self.onset_low:
                self._forward_on = False
        elif fwd_norm >= self.onset_high:
            self._forward_on = True
            if self.elapsed - self._last_forward_at >= self.onset_cooldown:
                self._last_forward_at = self.elapsed
                events.append('Pl_Ship_Thrust_OneShots')

        if self._reverse_on:
            if rev_norm <= self.onset_low:
                self._reverse_on = False
        elif rev_norm >= self.onset_high:
            self._reverse_on = True
            if self.elapsed - self._last_reverse_at >= self.onset_cooldown:
                self._last_reverse_at = self.elapsed
                events.append('Pl_Ship_Thrust_Reverse_OneShots')

        boost_now = bool(boost_active)
        if boost_now and not self._boost_on:
            self._boost_on = True
            if self.elapsed - self._last_boost_at >= self.boost_cooldown:
                self._last_boost_at = self.elapsed
                events.append('Pl_Ship_Boost_Start')
        elif not boost_now and self._boost_on:
            self._boost_on = False
            events.append('Pl_Ship_Boost_Stop')

        if events:
            self.events_emitted += len(events)
            self.last_event = events[-1]
        return events

    def step(self, command_accel_body, forward_authority, boost_active, dt, enabled):
        """Advance audio drive and edge detectors by dt seconds.

        Returns {'rtpc': float, 'events': [str, ...]}.
        """
        if not isinstance(dt, (int, float)) or not math.isfinite(dt) or dt < 0.0:
            dt = 0.0
        else:
            dt = float(dt)

        if not enabled:
            self.reset()
            return {'rtpc': 0.0, 'events': []}

        self.elapsed += dt
        vec = _finite_vec3(command_accel_body)
        target = compute_target_rtpc(vec, forward_authority, bool(boost_active))
        rtpc = self._advance_rtpc(target, dt)
        events = self._track_edges(vec, forward_authority, boost_active)
        return {'rtpc': rtpc, 'events': events}

    def status(self):
        return {
            'rtpc': round(self.rtpc, 3),
            'target': round(self.target, 3),
            'boost': self._boost_on,
            'forward_engaged': self._forward_on,
            'reverse_engaged': self._reverse_on,
            'events_emitted': self.events_emitted,
            'last_event': self.last_event,
        }

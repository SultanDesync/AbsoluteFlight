"""Gyurmak's Wind Turbulence (ported from gyurmak/TURBULENCE-X v3.9), NMS 187408 / Steam 27085133.

Atmospheric and storm disturbance model layered onto Sultan Atmosphere Flight:
- Independent smooth anti-drift signals for roll, pitch and yaw.
- Faster, irregular gust layer scaled by live weather storm state and air density.
- Read-only, build-pinned storm-state reader (`cGcSky.meStormState` at `app + 0x57A5D4`).

Note: upstream `gyurmak/TURBULENCE-X` does not yet carry a license file; confirm license and
attribution with Gyurmak before public release.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import random
import struct

from planetary_hud import process_read

APP_GLOBAL = 0x6F76958
SKY_OFFSET = 0x57A050
STORM_STATE_IN_SKY = 0x584
STORM_STATE_OFFSET = SKY_OFFSET + STORM_STATE_IN_SKY  # 0x57A5D4

# Build 187408 / Steam 27085133: cGcPlanet::UpdateWeather + cGcSky::SetStormState.
PINS = {
    0x16ACD89: bytes.fromhex('4539b2d4a55700498d8a50a05700740f418bd6e86f36c9ff'),
    0x16ACDA1: bytes.fromhex('4c8b15b09b8c05'),
    0x134098B: bytes.fromhex('89b584050000'),
}

STORM_LEVELS = {0: 0.0, 1: 0.18, 2: 0.62, 3: 1.0, 4: 0.22}
STORM_NAMES = {0: 'CALM', 1: 'WARNING', 2: 'BUILDING', 3: 'STORM', 4: 'CLEARING'}


def _clamp(value: float, low: float, high: float) -> float:
    return min(high, max(low, value))


def _finite_number(value: object, default: float, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return default
    return _clamp(float(value), low, high)


def _pointer(value: int) -> bool:
    return 0x10000 <= value < 0x7FFFFFFFFFFF


class StormReader:
    """Build-pinned read-only reader for cGcSky.meStormState (0..4)."""

    def __init__(self, base: int, read=process_read) -> None:
        self.base = int(base)
        self.read = read
        self.verified: bool | None = None
        self.reason = 'not verified'

    def verify(self) -> bool:
        try:
            for rva, expected in PINS.items():
                got = self.read(self.base + rva, len(expected))
                if got != expected:
                    self.verified = False
                    self.reason = f'pin mismatch at {rva:#x}'
                    return False
        except OSError as error:
            self.verified = False
            self.reason = f'pin read failed: {error}'
            return False
        self.verified = True
        self.reason = 'verified'
        return True

    def read_state(self) -> int:
        if self.verified is not True:
            return 0
        try:
            app = struct.unpack('<Q', self.read(self.base + APP_GLOBAL, 8))[0]
            if not _pointer(app):
                return 0
            state = struct.unpack('<i', self.read(app + STORM_STATE_OFFSET, 4))[0]
            return state if state in STORM_LEVELS else 0
        except OSError:
            return 0


@dataclass(frozen=True)
class TurbulenceConfig:
    enabled: bool = False
    storms_only: bool = False
    test_storm: bool = False
    strength: float = 1.0
    roll_amplitude: float = 0.16
    pitch_amplitude: float = 0.08
    yaw_amplitude: float = 0.05
    storm_multiplier_gain: float = 1.20
    storm_roll_gain: float = 1.55
    storm_pitch_gain: float = 1.65
    storm_yaw_gain: float = 1.80
    storm_ramp_seconds: float = 22.0
    output_limit: float = 0.95

    @classmethod
    def from_values(cls, values: dict) -> 'TurbulenceConfig':
        return cls(
            enabled=values.get('turbulence-enabled', False) is True,
            storms_only=values.get('turbulence-storms-only', False) is True,
            test_storm=values.get('turbulence-test-storm', False) is True,
            strength=_finite_number(values.get('turbulence-strength'), cls.strength, 0.0, 2.0),
            roll_amplitude=_finite_number(values.get('turbulence-roll'), cls.roll_amplitude, 0.0, 0.30),
            pitch_amplitude=_finite_number(values.get('turbulence-pitch'), cls.pitch_amplitude, 0.0, 0.20),
            yaw_amplitude=_finite_number(values.get('turbulence-yaw'), cls.yaw_amplitude, 0.0, 0.15),
            storm_multiplier_gain=_finite_number(
                values.get('turbulence-storm-multiplier'), cls.storm_multiplier_gain, 0.0, 3.0
            ),
            storm_roll_gain=_finite_number(
                values.get('turbulence-storm-roll-gust'), cls.storm_roll_gain, 0.0, 3.0
            ),
            storm_pitch_gain=_finite_number(
                values.get('turbulence-storm-pitch-gust'), cls.storm_pitch_gain, 0.0, 3.0
            ),
            storm_yaw_gain=_finite_number(
                values.get('turbulence-storm-yaw-gust'), cls.storm_yaw_gain, 0.0, 3.0
            ),
            storm_ramp_seconds=_finite_number(
                values.get('turbulence-storm-ramp'), cls.storm_ramp_seconds, 1.5, 45.0
            ),
        )


@dataclass(frozen=True)
class TurbulenceFrame:
    roll: float = 0.0
    pitch: float = 0.0
    yaw: float = 0.0
    density: float = 0.0
    altitude: float | None = None
    storm_state: int = 0
    storm_level: float = 0.0
    total_strength: float = 0.0
    active: bool = False


class _SmoothSignal:
    """v3.9 smoothstep interpolated random signal with slow anti-drift bias."""

    def __init__(self, rng: random.Random, now: float) -> None:
        self.rng = rng
        self.value = self.start = self.target = 0.0
        self.began = now
        self.duration = 0.08
        self.next = now + self.duration
        self.bias = 0.0
        self.last_update = now

    def sample(self, amplitude: float, now: float) -> float:
        if now >= self.next:
            self.start = self.value
            self.target = self.rng.uniform(-1.0, 1.0)
            self.began = now
            self.duration = self.rng.uniform(0.06, 0.14)
            self.next = now + self.duration
        t = _clamp((now - self.began) / self.duration, 0.0, 1.0)
        t = t * t * (3.0 - 2.0 * t)
        self.value = self.start + (self.target - self.start) * t
        dt = _clamp(now - self.last_update, 0.0, 0.1)
        self.last_update = now
        alpha = 1.0 - math.exp(-dt / 1.4) if dt > 0.0 else 0.0
        self.bias += alpha * (self.value - self.bias)
        stabilized = _clamp(self.value - 0.85 * self.bias, -0.65, 0.65)
        return amplitude * stabilized


class _StormGust:
    """v3.9 fast, irregular storm-gust signal."""

    def __init__(self, rng: random.Random, now: float) -> None:
        self.rng = rng
        self.value = self.start = self.target = 0.0
        self.began = now
        self.duration = 0.04
        self.next = now + self.duration

    def sample(self, amplitude: float, now: float) -> float:
        if now >= self.next:
            self.start = self.value
            target = self.rng.uniform(-1.0, 1.0)
            if self.rng.random() < 0.18:
                target *= self.rng.uniform(1.20, 1.55)
            self.target = _clamp(target, -1.0, 1.0)
            self.began = now
            self.duration = self.rng.uniform(0.025, 0.065)
            self.next = now + self.duration
        t = _clamp((now - self.began) / self.duration, 0.0, 1.0)
        self.value = self.start + (self.target - self.start) * t
        return amplitude * self.value


class TurbulenceEngine:
    """Stateful atmospheric turbulence generator (no process/game memory access)."""

    def __init__(self, config: TurbulenceConfig | None = None, *, seed: int | None = None) -> None:
        self.config = config or TurbulenceConfig()
        self.rng = random.Random(seed)
        self.last_now: float | None = None
        self.storm_state = 0
        self.storm_level = 0.0
        self.storm_start = 0.0
        self.storm_target = 0.0
        self.storm_began = 0.0
        self.storm_duration = self.config.storm_ramp_seconds
        self.signals: dict[str, _SmoothSignal] = {}
        self.gusts: dict[str, _StormGust] = {}
        self.last_frame = TurbulenceFrame()

    def reset(self) -> None:
        self.last_now = None
        self.storm_state = 0
        self.storm_level = 0.0
        self.storm_start = 0.0
        self.storm_target = 0.0
        self.storm_began = 0.0
        self.storm_duration = self.config.storm_ramp_seconds
        self.signals.clear()
        self.gusts.clear()
        self.last_frame = TurbulenceFrame()

    def _ensure_signals(self, now: float) -> None:
        if not self.signals:
            self.signals = {axis: _SmoothSignal(self.rng, now) for axis in ('roll', 'pitch', 'yaw')}
            self.gusts = {axis: _StormGust(self.rng, now) for axis in ('roll', 'pitch', 'yaw')}

    def _update_storm(self, state: int, now: float, ramp_seconds: float) -> None:
        if state != self.storm_state:
            self.storm_start = self.storm_level
            self.storm_target = STORM_LEVELS[state]
            self.storm_began = now
            self.storm_duration = (
                min(60.0, max(3.0, ramp_seconds * 1.25)) if state in (0, 4) else ramp_seconds
            )
            self.storm_state = state
        duration = max(0.75, self.storm_duration)
        t = _clamp((now - self.storm_began) / duration, 0.0, 1.0)
        t = t * t * (3.0 - 2.0 * t)
        self.storm_level = self.storm_start + (self.storm_target - self.storm_start) * t

    def update(
        self,
        *,
        now: float,
        density: float | None,
        altitude: float | None = None,
        storm_state: int = 0,
        active: bool = True,
        config: TurbulenceConfig | None = None,
    ) -> TurbulenceFrame:
        if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(now):
            raise ValueError('now must be finite')
        cfg = config or self.config
        if self.last_now is not None and now < self.last_now:
            self.reset()
        valid_state = (
            storm_state
            if (not isinstance(storm_state, bool) and isinstance(storm_state, int) and storm_state in STORM_LEVELS)
            else 0
        )
        inactive_density = (
            density is None
            or isinstance(density, bool)
            or not isinstance(density, (int, float))
            or not math.isfinite(density)
            or density <= 0.0
        )
        if not active or not cfg.enabled or inactive_density:
            if self.last_frame.active or self.storm_level > 0.0:
                self.reset()
            self.last_now = now
            self.last_frame = TurbulenceFrame(
                altitude=altitude, density=0.0, storm_state=valid_state, active=False
            )
            return self.last_frame

        self.last_now = now
        air_strength = _clamp(float(density), 0.0, 1.0)
        self._ensure_signals(now)
        self._update_storm(valid_state, now, cfg.storm_ramp_seconds)

        if cfg.storms_only:
            base_scale = cfg.strength * air_strength * cfg.storm_multiplier_gain * self.storm_level
        else:
            base_scale = cfg.strength * air_strength * (1.0 + cfg.storm_multiplier_gain * self.storm_level)
        gust_scale = cfg.strength * air_strength * self.storm_level

        values = {}
        for axis, base_amp, gust_gain in (
            ('roll', cfg.roll_amplitude, cfg.storm_roll_gain),
            ('pitch', cfg.pitch_amplitude, cfg.storm_pitch_gain),
            ('yaw', cfg.yaw_amplitude, cfg.storm_yaw_gain),
        ):
            base = self.signals[axis].sample(base_amp * base_scale, now)
            gust = self.gusts[axis].sample(base_amp * gust_gain * gust_scale, now)
            values[axis] = _clamp(base + gust, -cfg.output_limit, cfg.output_limit)

        self.last_frame = TurbulenceFrame(
            roll=values['roll'],
            pitch=values['pitch'],
            yaw=values['yaw'],
            density=air_strength,
            altitude=altitude,
            storm_state=valid_state,
            storm_level=self.storm_level,
            total_strength=base_scale,
            active=True,
        )
        return self.last_frame


class WindTurbulence:
    """In-process host controller combining StormReader, TurbulenceEngine and mailbox injection."""

    PLANETARY_STALE_MS = 250
    STORM_POLL_MS = 100

    def __init__(self, base: int, read=process_read, *, seed: int | None = None, log=None) -> None:
        self.storm_reader = StormReader(base, read=read)
        self.engine = TurbulenceEngine(seed=seed)
        self.last_frame = TurbulenceFrame()
        self.state = 'off'
        self._log = log
        self.last_tick_ms: int | None = None
        self._test_storm = False
        self._storm_state = 0
        self._storm_poll_ms: int | None = None

    def verify(self) -> bool:
        return self.storm_reader.verify()

    def reset(self) -> None:
        self.engine.reset()
        self.last_frame = TurbulenceFrame()
        self.state = 'off'
        self.last_tick_ms = None
        self._test_storm = False
        self._storm_state = 0
        self._storm_poll_ms = None

    def _poll_storm(self, now_ms: int) -> int:
        if self.storm_reader.verified is not True:
            self._storm_state = 0
            return 0
        if self._storm_poll_ms is None or now_ms < self._storm_poll_ms or now_ms - self._storm_poll_ms >= self.STORM_POLL_MS:
            previous = self._storm_state
            current = self.storm_reader.read_state()
            self._storm_state = current
            self._storm_poll_ms = now_ms
            if current != previous and self._log is not None:
                self._log(
                    f'wind turbulence: weather {STORM_NAMES.get(previous, "CALM")} -> {STORM_NAMES.get(current, "CALM")}'
                )
        return self._storm_state

    def step(
        self,
        runtime: object,
        values: dict,
        *,
        now_ms: int,
        now_seconds: float,
        active: bool,
    ) -> TurbulenceFrame:
        cfg = TurbulenceConfig.from_values(values)
        if not cfg.enabled:
            if self.state != 'off' or self.last_frame.active:
                self.engine.reset()
            self.last_frame = TurbulenceFrame()
            self.state = 'off'
            self.last_tick_ms = None
            self._test_storm = False
            return self.last_frame

        self._test_storm = cfg.test_storm
        storm_state = 3 if cfg.test_storm else self._poll_storm(now_ms)
        consumer = getattr(runtime, 'flight_consumer', None)
        latest = getattr(consumer, 'latest', None) or {}
        planetary = latest.get('planetary') if latest.get('admitted') else None

        fresh = False
        altitude = None
        density = 0.0
        if active and isinstance(planetary, dict):
            tick = planetary.get('tick')
            raw_density = planetary.get('density')
            raw_altitude = planetary.get('altitude')
            if (
                not isinstance(tick, bool)
                and isinstance(tick, int)
                and 0 <= now_ms - tick < self.PLANETARY_STALE_MS
                and not isinstance(raw_density, bool)
                and isinstance(raw_density, (int, float))
                and math.isfinite(raw_density)
                and raw_density > 0.0
            ):
                fresh = True
                density = float(raw_density)
                if not isinstance(raw_altitude, bool) and isinstance(raw_altitude, (int, float)) and math.isfinite(raw_altitude):
                    altitude = float(raw_altitude)

        if not fresh:
            self.last_frame = self.engine.update(
                now=now_seconds,
                density=0.0,
                altitude=altitude,
                storm_state=storm_state,
                active=False,
                config=cfg,
            )
            self.state = 'waiting for atmosphere'
            self.last_tick_ms = None
            return self.last_frame

        self.last_frame = self.engine.update(
            now=now_seconds,
            density=density,
            altitude=altitude,
            storm_state=storm_state,
            active=True,
            config=cfg,
        )
        self.state = 'active'
        self.last_tick_ms = now_ms
        return self.last_frame

    def air_sway(self, now_ms: int, max_age_ms: int = 250) -> tuple[float, float]:
        """Pitch and yaw disturbance for additive_rotation.air_state (bypasses native stick deadzone)."""
        f = self.last_frame
        if (
            self.state != 'active'
            or not f.active
            or self.last_tick_ms is None
            or isinstance(now_ms, bool)
            or not isinstance(now_ms, int)
            or not 0 <= now_ms - self.last_tick_ms < max_age_ms
        ):
            return 0.0, 0.0
        if not (math.isfinite(f.pitch) and math.isfinite(f.yaw)):
            return 0.0, 0.0
        return f.pitch, f.yaw

    def apply_mailbox(
        self,
        values,
        armed_channels: dict,
        frame: TurbulenceFrame | None = None,
    ) -> tuple[float, ...]:
        """Inject roll disturbance into the mailbox when roll is armed.

        Pitch and yaw disturbances are routed through `additive_rotation.air_state`
        (`air_sway`) so they are not swallowed by NMS's native stick deadzone.
        """
        frame = self.last_frame if frame is None else frame
        if len(values) != 6:
            raise ValueError('Absolute Flight mailbox must contain six values')
        out = [float(v) for v in values]
        if not all(math.isfinite(v) for v in out):
            raise ValueError('mailbox values must be finite')
        if not frame.active:
            return tuple(out)
        if armed_channels.get('roll'):
            out[2] = _clamp(out[2] + frame.roll, -1.0, 1.0)
        return tuple(out)

    def status(self) -> dict:
        f = self.last_frame
        storm_state = 3 if self._test_storm else (f.storm_state if f.active else self._storm_state)
        return {
            'state': self.state,
            'storm_verified': bool(self.storm_reader.verified),
            'storm_reason': self.storm_reader.reason,
            'storm_state': storm_state,
            'storm_name': 'STORM (TEST)' if self._test_storm else STORM_NAMES.get(storm_state, 'CALM'),
            'test_storm': self._test_storm,
            'storm_level': round(f.storm_level, 4),
            'density': round(f.density, 4),
            'total_strength': round(f.total_strength, 4),
            'axes': {
                'roll': round(f.roll, 5),
                'pitch': round(f.pitch, 5),
                'yaw': round(f.yaw, 5),
            },
        }

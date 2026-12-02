"""Native Pl_Ship_Thrust RTPC cave and flight-thread PostEvent bridge, NMS 187408.

Replaces the 5-byte CALL 0x2EB81F0 (cTkAudioManager::SetRTPCValue) at 0x178DB12
with a CALL to an executable cave. The cave gates on:
- enabled == 1
- R9 != 0 and R9 == target_ship_audio_obj ([ship + 0x6268], excludes NPC/AI ships)
- GetTickCount64() < deadline_ms (100 ms lease)
- coherent seqlocked rtpc_value read

On pass, it replaces XMM2 with the leased float RTPC value and tail-jumps to
0x2EB3CA0, keeping cTkAudioManager's cache and epsilon dedup intact. Any failed
gate or expired lease passes native XMM2 through untouched.
"""
import ctypes as C
import math
import struct

import native_alarms
from native_roll_patch import Code, K

SITE_RVA = 0x178DB12
ORIGINAL = bytes.fromhex('e8d9a67201')
SETTER_RVA = 0x2EB81F0
POST_EVENT_EXPORT = native_alarms.POST_EVENT_EXPORT
POST_EVENT_RVA = native_alarms.POST_EVENT_RVA
SHIP_OBJECT = native_alarms.SHIP_OBJECT  # 0x6268: [ship+0x6268] AkGameObjectID
PostEvent = native_alarms.PostEvent

PINS = {
    0x178DAB2: 'f30f108ec8620000488d55d0488b0d938e7e05410f28d04c8b8e686200004881',
    0x2EB81F0: '48895c241048896c24184889742420574883ec50498bd90f29742440488bea48',
    0x321EB40: '488bc44889580848896810488970184c89702041574883ec704533d2498bf141',
}

BLOCK = 0x400
DATA_SIZE = 128
COMMAND_MS = 100

# Data block layout (offsets from data = cave + BLOCK).
OFF_ENABLED = 0x00     # u32: 1 armed, 0 passthrough
OFF_SEQ = 0x04         # u32: seqlock (odd while writing, even coherent)
OFF_DEADLINE = 0x08    # u64: GetTickCount64() deadline (ms)
OFF_TARGET_OBJ = 0x10  # u64: [player_ship + 0x6268]
OFF_RTPC = 0x18        # f32: Pl_Ship_Thrust RTPC (0..100)
OFF_VISITS = 0x20      # u64: total cave entries
OFF_APPLIED = 0x28     # u64: total substitutions
OFF_NATIVE = 0x30      # f32: last native XMM2
OFF_EFFECTIVE = 0x34   # f32: last effective XMM2 passed to SetRTPCValue
OFF_LAST_TICK = 0x38   # u64: last GetTickCount64() observed
OFF_LAST_R9 = 0x40     # u64: last R9 (gameObjID) observed


def verify(read, base, *, site=True):
    """Verify exact-build 187408 bytes for Pl_Ship_Thrust, SetRTPCValue, PostEvent, and SHIP_OBJECT."""
    base = int(base)
    for rva, expected_hex in PINS.items():
        expected = bytes.fromhex(expected_hex)
        if read(base + rva, len(expected)) != expected:
            return False
    # Pin [rsi + 0x6268] instruction at 0x178DAC9 (offset +0x17 inside 0x178DAB2 pin: 4c 8b 8e <disp32>)
    load_obj = read(base + 0x178DAC9, 7)
    if load_obj[:3] != b'\x4c\x8b\x8e' or struct.unpack_from('<I', load_obj, 3)[0] != SHIP_OBJECT:
        return False
    if site and read(base + SITE_RVA, len(ORIGINAL)) != ORIGINAL:
        return False
    return True


def code_bytes(cave, base, data, tick):
    """Build the x64 cave at 0x1789F42 tail-jumping to cTkAudioManager::SetRTPCValue."""
    c = Code(cave)
    # Call entry: RSP % 16 == 8. 8 pushes keep RSP % 16 == 8; sub rsp, 0x88 aligns RSP % 16 == 0.
    c.emit(bytes.fromhex('9c 50 51 52 41 50 41 51 41 52 41 53 48 81 ec 88 00 00 00'))
    for r in range(6):
        c.emit(bytes([0xf3, 0x0f, 0x7f, 0x44 + 8 * r, 0x24, 0x20 + 16 * r]))

    c.relative(bytes.fromhex('48 ff 05'), data + OFF_VISITS)
    c.relative(bytes.fromhex('f3 0f 11 15'), data + OFF_NATIVE)
    c.relative(bytes.fromhex('f3 0f 11 15'), data + OFF_EFFECTIVE)
    c.relative(bytes.fromhex('4c 89 0d'), data + OFF_LAST_R9)

    # Gate 1: enabled == 1
    c.relative(bytes.fromhex('83 3d'), data + OFF_ENABLED, b'\x01')
    c.relative(bytes.fromhex('0f 85'), 'out')
    # Gate 2: R9 != 0
    c.emit(bytes.fromhex('4d 85 c9'))
    c.relative(bytes.fromhex('0f 84'), 'out')
    # Gate 3: R9 == target_ship_audio_obj (player ship only, never NPC/AI ships)
    c.relative(bytes.fromhex('4c 3b 0d'), data + OFF_TARGET_OBJ)
    c.relative(bytes.fromhex('0f 85'), 'out')

    # Gate 4: GetTickCount64() < deadline_ms with seqlocked read
    c.emit(b'\x48\xb8' + struct.pack('<Q', int(tick)) + b'\xff\xd0')
    c.relative(bytes.fromhex('48 89 05'), data + OFF_LAST_TICK)
    c.relative(bytes.fromhex('44 8b 15'), data + OFF_SEQ)
    c.emit(bytes.fromhex('41 f6 c2 01'))
    c.relative(bytes.fromhex('0f 85'), 'out')
    c.relative(bytes.fromhex('48 3b 05'), data + OFF_DEADLINE)
    c.relative(bytes.fromhex('0f 83'), 'out')
    c.relative(bytes.fromhex('44 8b 1d'), data + OFF_RTPC)
    c.relative(bytes.fromhex('44 3b 15'), data + OFF_SEQ)
    c.relative(bytes.fromhex('0f 85'), 'out')

    # Replace saved XMM2 ([rsp + 0x40]) and record applied state
    c.emit(bytes.fromhex('44 89 5c 24 40'))
    c.relative(bytes.fromhex('44 89 1d'), data + OFF_EFFECTIVE)
    c.relative(bytes.fromhex('48 ff 05'), data + OFF_APPLIED)

    c.label('out')
    for r in range(6):
        c.emit(bytes([0xf3, 0x0f, 0x6f, 0x44 + 8 * r, 0x24, 0x20 + 16 * r]))
    c.emit(bytes.fromhex('48 8d a4 24 88 00 00 00 41 5b 41 5a 41 59 41 58 5a 59 58 9d'))
    c.emit(bytes.fromhex('ff 25 00 00 00 00') + struct.pack('<Q', int(base) + SETTER_RVA))

    raw = c.finish()
    if len(raw) >= BLOCK:
        raise ValueError('Engine audio cave overlaps its data block')
    return raw


class NativeEngineAudio:
    """Owns the Pl_Ship_Thrust cave and data block; single-writer seqlocked publisher."""

    def __init__(self, base, cave, tick, *, pm=None, pid=0, memmove=C.memmove,
                 string_at=C.string_at, read=None, resolve=None, post_event=None):
        self.base = int(base)
        self.cave = int(cave)
        self.data = self.cave + BLOCK
        self.tick = int(tick)
        self.pm = pm
        self.pid = int(pid)
        self.memmove = memmove
        self.string_at = string_at
        self.read = read or string_at
        if not verify(self.read, self.base):
            raise RuntimeError('Engine audio exact-build code mismatch; no patch applied')
        if post_event is not None:
            self.post_event_fn = post_event
        else:
            address = (resolve or (lambda name: native_alarms.K.GetProcAddress(self.base, name)))(POST_EVENT_EXPORT)
            if address != self.base + POST_EVENT_RVA:
                raise RuntimeError('PostEvent export moved')
            self.post_event_fn = PostEvent(address)

        self.site = self.base + SITE_RVA
        self.original = ORIGINAL
        self.patch = b'\xe8' + struct.pack('<i', self.cave - self.site - 5)
        self.code = code_bytes(self.cave, self.base, self.data, self.tick)
        self.sequence = 0
        self.installed = False
        self.stopped = False
        self._code_written = False

    def _write(self, offset, raw):
        self.memmove(self.data + offset, raw, len(raw))

    def write_code(self):
        self.memmove(self.cave, self.code, len(self.code))
        if self.string_at(self.cave, len(self.code)) != self.code:
            raise RuntimeError('Engine audio cave readback mismatch')
        self._write(0, bytes(DATA_SIZE))
        K.FlushInstructionCache(K.GetCurrentProcess(), self.cave, len(self.code))
        self._code_written = True

    def install(self, write_code, pm=None, pid=None):
        if self.stopped:
            raise RuntimeError('Stopped engine audio cave cannot be installed again')
        if self.installed:
            return True
        if not verify(self.read, self.base):
            raise RuntimeError('Engine audio code changed before installation')
        if not self._code_written:
            self.write_code()
        target_pm = self.pm if pm is None else pm
        target_pid = self.pid if pid is None else pid
        write_code(target_pm, target_pid, self.site, self.original, self.patch)
        if self.read(self.site, len(self.patch)) != self.patch:
            raise RuntimeError('Engine audio installation readback failed')
        self.installed = True
        return True

    def publish(self, now_tick, value, ship_audio_obj, enabled=True, *, ttl_ms=COMMAND_MS):
        if self.stopped or not self.data:
            return None
        val = float(value)
        if not math.isfinite(val) or not 0.0 <= val <= 100.0:
            raise ValueError('Engine audio RTPC must be finite in 0..100')
        if not isinstance(ttl_ms, int) or not 1 <= ttl_ms <= COMMAND_MS:
            raise ValueError('Engine audio lease must be 1..100 ms')
        obj = int(ship_audio_obj or 0)
        if not enabled or obj <= 0:
            self.disable()
            return None
        self.sequence += 2
        self._write(OFF_SEQ, struct.pack('<I', self.sequence - 1))
        self._write(OFF_DEADLINE, struct.pack('<Q', int(now_tick) + ttl_ms))
        self._write(OFF_TARGET_OBJ, struct.pack('<Q', obj))
        self._write(OFF_RTPC, struct.pack('<f', val))
        self._write(OFF_SEQ, struct.pack('<I', self.sequence))
        self._write(OFF_ENABLED, struct.pack('<I', 1))
        return True

    def disable(self):
        if self.data:
            self._write(OFF_ENABLED, bytes(4))

    def ship_audio_object(self, ship):
        if not ship:
            return 0
        return struct.unpack('<Q', self.read(int(ship) + SHIP_OBJECT, 8))[0]

    def post_event(self, event_id, ship_audio_obj):
        """Post a Wwise event on the ship's 3D audio object (flight thread only)."""
        obj = int(ship_audio_obj or 0)
        if not obj or self.post_event_fn is None:
            return 0
        return self.post_event_fn(int(event_id) & 0xFFFFFFFF, obj, 0, None, None, 0, None, 0)

    def restore(self, write_code, pm=None, pid=None):
        self.stopped = True
        self.disable()
        if not self.installed:
            return True
        target_pm = self.pm if pm is None else pm
        target_pid = self.pid if pid is None else pid
        current = self.read(self.site, len(self.original))
        if current == self.patch:
            write_code(target_pm, target_pid, self.site, self.patch, self.original)
        elif current != self.original:
            raise RuntimeError('Engine audio restore refused: foreign site bytes')
        if self.read(self.site, len(self.original)) != self.original:
            raise RuntimeError('Engine audio original-byte restoration failed')
        self.installed = False
        return True

    def retire(self, retire_fn, size=0x1000):
        if self.installed or not self.cave:
            return False
        cave = self.cave
        self.cave = 0
        self.data = 0
        retire_fn(cave, size)
        return True

    def snapshot(self):
        if not self.data:
            return {'installed': self.installed, 'enabled': False, 'visits': 0, 'applied': 0}
        raw = self.read(self.data, 72)
        return {
            'installed': self.installed,
            'enabled': bool(struct.unpack_from('<I', raw, OFF_ENABLED)[0]),
            'visits': struct.unpack_from('<Q', raw, OFF_VISITS)[0],
            'applied': struct.unpack_from('<Q', raw, OFF_APPLIED)[0],
            'native_rtpc': round(struct.unpack_from('<f', raw, OFF_NATIVE)[0], 3),
            'effective_rtpc': round(struct.unpack_from('<f', raw, OFF_EFFECTIVE)[0], 3),
        }

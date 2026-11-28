"""Native tunnel vignette and greyout lanes for the G-load mechanic (T77 seam), build 183877 / Steam 26295378.

Ported from codex's T77 probe (research/re-log/2026-10-16_codex_native-vignette.md; scratch job
research-jobs/t77/native_probe.py, 36/36 local x64 harness checks and a user-accepted live proof).
Each lane replaces one direct CALL to the native uniform setter 0x1878300 inside the HUD
screen-effect publisher 0x9A0C90 with a CALL to a cave. The cave checks every gate in native code
and then tail-jumps to the original setter with the original return address and stack arguments.
It substitutes the outgoing float argument(s) only while a fresh command is present:

- vignette (site 0x9A270D, gVignetteVec4.xy): smoothstep start/end radii; native is about (.45, .85),
  and (-.02, -.01) masks the whole scene black (later HUD layers still draw on top);
- greyout (site 0x9A1E38, gCriticalHitPointsVec4.y): whole-screen desaturation 0..1.
183791 remap (static): each site found by its uniform name; every game offset the cave embeds is a
named constant below, checked against aligned 183791 code (publisher fields +0x26000, app members
and ship-component fields moved).

Gates in the cave (any failure passes the native arguments through unchanged): enabled; app
pointer, publisher identity (RDI), attachment handle and ship unchanged; frontend == 0; not the
alternate destination; ship active; planetary, follow and landing state zero; power selection 0..3 (T119); now before the
release pilot deadline; a coherent seqlocked command younger than its 100 ms deadline. One change
from the probe: the combat gate is optional (allow_combat), because G-strain matters most in combat;
combat coverage is the first thing to check live.

Storage is never freed: a native thread already inside the cave can always return through it.
"""
import ctypes as C
import math
import struct

from native_roll_patch import Code

SETTER = 0x187F750
APP_GLOBAL = 0x6F71768
OWNER_OFFSET = 0x733220  # application + this == publisher identity (RDI): HUD manager app+0x733180, +0xA0
ATTACHMENT_OFFSET = 0x72CFE8  # application: attachment handle (qword)
FRONTEND_OFFSET = 0x89BF68  # application: frontend state (dword), 0 in game
COMBAT_OFFSET = 0x57AB0D  # application: combat flag (byte)
ALTERNATE_OFFSET = 0xFEC9C  # publisher: alternate upload destination (byte)
SHIP_ACTIVE_OFFSET = 0x60C8  # ship component: active (byte, 1)
SHIP_ZERO_OFFSETS = (0x6730, 0x675C, 0x6430, 0x7318)  # ship component: planetary (byte), power, follow, landing
SHIP_POWER_OFFSET = 0x675C  # ship component: power selection (dword); production admits 0..3 (T119)
VR_MODE_GLOBAL = 0x6EF5660  # nonzero: VR display; the seam is qualified for flat play only
SITES = {'vignette': 0x9A5B1C, 'greyout': 0x9A5216}
FLASH_SITES = {'flash_pub': 0x9A52C1, 'flash_upd': 0x930849}
# Exact-build code pins for 186923 (validated by tools/game_update.py verify).
PINS = {
    0x9308CB: bytes.fromhex('837f20007518488d8f902d1100e803770b00488d8fa0000000e867370700'),
    0x9A51F0: bytes.fromhex('f30f104598488d15a4001704f30f109f741d1100410f28d08b0ff30f11742428f30f11442420e835a5ed00'),
    0x9A5277: bytes.fromhex('488b05eac45c06f30f104d98f30f10800c3273000f2fc70f10980032730076070f28cb0fc6cbff8b0f488d15a1071b040f28c3f30f114c24280fc6c3aa0f28d30fc6db55f30f11442420e88aa4ed00'),
    0x9A5849: bytes.fromhex('488b05102a060548897308f30f100504ad9804f30f100de0ac9804f30f11459cf30f114d9480784c00f3440f117c24707430488b05e6be5c06f30f5cc8f30f1080e0640200f3410f59cef30f5cc1f30f11459cf30f5888e0640200f30f114d94eb40e8806182ff837810057535488b05abbe5c06f30f1080bce930000f2fc77621488d442470498bd54c8d4d9448894424204c8d459ce87c130000f3440f107c2470'),
    0x9A5AED: bytes.fromhex('8b0f488d15d2f71604f30f11742428bbb01d1100488bf70f101c1f0f28c30f28d30fc6c3aa0fc6db55f30f11442420e82f9ced00'),
    0x9307E0: bytes.fromhex('4883ec38f30f10898c0000000f57c00f2fc80f281517bfa8057610488b05660f64060f109000327300eb0c33c0660fc4d006660fc4d0078b89a000000085c9742d0f28c2488d151d5222040f28ca0fc6c2ff0f28da0fc6caaaf30f114424280fc6da55f30f114c2420e802eff4004883c438c3'),
    0x187F750: bytes.fromhex('48895c24084889742410574883ec504c8b0d0246680533ff0f297424400f28f3'),
    0x187F829: bytes.fromhex('f30f108c24880000000f28dff30f109424800000000f14d10f14de0f16da0f1118808ec0'),
}
BLOCK = 0x400
DATA_SIZE = 128
COMMAND_MS = 100
NEVER = 0xFFFFFFFFFFFFFFFF
NATIVE_VIGNETTE = (.45, .85)
BLACK_VIGNETTE = (-.02, -.01)
VR_TUNNEL_START = (.45, .85)
VR_TUNNEL_END = (.15, .45)
VR_BLACKOUT_FLASH = (0., 0., 0., 1.)
VR_REDOUT_RGB = (.20, .005, .005)  # linear RGB -> tonemapped sRGB deep crimson (0.525, 0.084, 0.084)
VR_REDOUT_LOCK = (.20, .005, .005, 1.)
VR_REDOUT_WASH = .22  # onset alpha of full-view crimson wash before fade-to-lock
VR_CRITICAL_RED = .6  # gCriticalHitPointsVec4.x red-channel tint scale on redout


def verify(read, base):
    """Everything this module pins (tools/game_update.py verify calls this against the exe on disk)."""
    return all(read(base+rva, len(want)) == want for rva, want in PINS.items())


def vr_tunnel_radii(tunnel, native=None):
    """VR per-eye tunnel radii narrowing from VR_TUNNEL_START to VR_TUNNEL_END, composed with native comfort radii."""
    t = min(1., max(0., float(tunnel)))
    start = VR_TUNNEL_START[0]*(1.-t) + VR_TUNNEL_END[0]*t
    end = VR_TUNNEL_START[1]*(1.-t) + VR_TUNNEL_END[1]*t
    if native is not None and len(native) >= 2:
        ns, ne = float(native[0]), float(native[1])
        if math.isfinite(ns) and math.isfinite(ne) and -1. <= ns < ne <= 1. and ne - ns >= .009:
            start = min(start, ns)
            end = max(start + .01, min(end, ne))
    return (start, end)


def original_call(rva):
    return b'\xe8' + struct.pack('<i', SETTER - rva - 5)


def code_bytes(cave, base, data, tick, lane, allow_combat=True, allow_power=True):
    """The T77 probe cave, byte for byte, except the optional combat and power gates."""
    c = Code(cave)
    # Entry is an ordinary x64 callee, RSP%16=8. Eight pushes keep that
    # remainder; 0x88 then aligns RSP before calling GetTickCount64.
    c.emit(bytes.fromhex('9c 50 51 52 41 50 41 51 41 52 41 53 48 81 ec 88 00 00 00'))
    for r in range(6):
        c.emit(bytes([0xf3, 0x0f, 0x7f, 0x44+8*r, 0x24, 0x20+16*r]))
    c.relative(bytes.fromhex('48 ff 05'), data+80)  # visits
    c.relative(bytes.fromhex('f3 0f 11 15'), data+88)  # native x (xmm2)
    c.relative(bytes.fromhex('f3 0f 11 1d'), data+92)  # native y (xmm3)

    def reject(prefix, address, suffix=b'', condition=bytes.fromhex('0f 85')):
        c.relative(prefix, address, suffix); c.relative(condition, 'out')
    reject(bytes.fromhex('83 3d'), data, b'\x01')
    c.emit(b'\x48\xb8' + struct.pack('<Q', base+APP_GLOBAL) + b'\x48\x8b\x00')
    reject(bytes.fromhex('48 3b 05'), data+24)
    c.emit(bytes.fromhex('83 b8') + struct.pack('<I', FRONTEND_OFFSET) + b'\x00')  # frontend == 0
    c.relative(bytes.fromhex('0f 85'), 'out')
    if not allow_combat:
        c.emit(bytes.fromhex('80 b8') + struct.pack('<I', COMBAT_OFFSET) + b'\x00')  # combat == 0
        c.relative(bytes.fromhex('0f 85'), 'out')
    reject(bytes.fromhex('48 3b 3d'), data+32)  # RDI publisher identity
    c.emit(bytes.fromhex('80 bf') + struct.pack('<I', ALTERNATE_OFFSET) + b'\x00')  # exclude alternate destination
    c.relative(bytes.fromhex('0f 85'), 'out')
    c.emit(bytes.fromhex('4c 8b 90') + struct.pack('<I', ATTACHMENT_OFFSET))
    reject(bytes.fromhex('4c 3b 15'), data+48)  # same attachment handle
    c.relative(bytes.fromhex('4c 8b 15'), data+40)
    c.emit(bytes.fromhex('41 80 ba') + struct.pack('<I', SHIP_ACTIVE_OFFSET) + b'\x01')  # ship active
    c.relative(bytes.fromhex('0f 85'), 'out')
    for offset in SHIP_ZERO_OFFSETS:
        if offset == SHIP_POWER_OFFSET and allow_power:
            continue  # T119/T132: any power selection, known or not
        # planetary, follow and landing (and power in the probe) require native zero.
        if offset == SHIP_ZERO_OFFSETS[0]: c.emit(b'\x41\x80\xba' + struct.pack('<I', offset) + b'\x00')
        else: c.emit(b'\x41\x83\xba' + struct.pack('<I', offset) + b'\x00')
        c.relative(bytes.fromhex('0f 85'), 'out')
    c.emit(b'\x48\xb8' + struct.pack('<Q', tick) + b'\xff\xd0')
    c.relative(bytes.fromhex('48 89 05'), data+104)
    reject(bytes.fromhex('48 3b 05'), data+16, condition=bytes.fromhex('0f 83'))  # hard stop
    c.relative(bytes.fromhex('4c 8b 15'), data+56)
    c.emit(bytes.fromhex('49 3b 02'))  # now < release pilot deadline
    c.relative(bytes.fromhex('0f 83'), 'out')
    # Coherent command snapshot, including deadline and both floats.
    c.relative(bytes.fromhex('44 8b 15'), data+4)
    c.emit(bytes.fromhex('41 f6 c2 01'))
    c.relative(bytes.fromhex('0f 85'), 'out')
    reject(bytes.fromhex('48 3b 05'), data+8, condition=bytes.fromhex('0f 83'))
    c.relative(bytes.fromhex('4c 8b 1d'), data+64)
    reject(bytes.fromhex('44 3b 15'), data+4)
    if lane == 'vignette':
        c.emit(bytes.fromhex('44 89 5c 24 40 49 c1 eb 20 44 89 5c 24 50'))
    elif lane == 'greyout':
        c.emit(bytes.fromhex('44 89 5c 24 50'))
    elif lane == 'critical':
        c.emit(bytes.fromhex('44 89 5c 24 40 49 c1 eb 20 44 89 5c 24 50'))
    else: raise ValueError(lane)
    c.relative(bytes.fromhex('48 ff 05'), data+72)  # applied
    c.label('out')
    for r in range(6):
        c.emit(bytes([0xf3, 0x0f, 0x6f, 0x44+8*r, 0x24, 0x20+16*r]))
    c.emit(bytes.fromhex('48 8d a4 24 88 00 00 00 41 5b 41 5a 41 59 41 58 5a 59 58 9d'))
    # RIP+0 indirect jump preserves all original argument/volatile registers,
    # even when the near allocator places us >2GiB from the original setter.
    c.emit(bytes.fromhex('ff 25 00 00 00 00') + struct.pack('<Q', base+SETTER))
    raw = c.finish()
    if len(raw) >= BLOCK: raise ValueError('cave overlaps its data block')
    return raw


def flash_code_bytes(cave, base, data, tick, lane, allow_combat=True, allow_power=True):
    """4-float RGBA flash overlay cave for gFrontendFlashColourVec4 (flash_pub / flash_upd).

    When enabled and fresh with strength s > 0, composes (C_rgb, s) over native (F_rgb, a):
      a2 = a + s*(1-a), RGB2 = (F*a*(1-s) + C*s) / a2
    Stack slots after 8 pushes + sub rsp, 0x88: xmm2 (.x/R) at [rsp+0x40], xmm3 (.y/G) at [rsp+0x50],
    arg5 (.z/B) at [rsp+0xF0], arg6 (.w/A) at [rsp+0xF8].
    """
    if lane not in FLASH_SITES:
        raise ValueError(lane)
    c = Code(cave)
    c.emit(bytes.fromhex('9c 50 51 52 41 50 41 51 41 52 41 53 48 81 ec 88 00 00 00'))
    for r in range(6):
        c.emit(bytes([0xf3, 0x0f, 0x7f, 0x44+8*r, 0x24, 0x20+16*r]))
    c.relative(bytes.fromhex('48 ff 05'), data+80)  # visits
    c.relative(bytes.fromhex('f3 0f 11 15'), data+88)  # native R (xmm2)
    c.relative(bytes.fromhex('f3 0f 11 1d'), data+92)  # native G (xmm3)
    c.emit(bytes.fromhex('8b 84 24 f0 00 00 00'))  # eax = native B
    c.relative(bytes.fromhex('89 05'), data+96)
    c.emit(bytes.fromhex('8b 84 24 f8 00 00 00'))  # eax = native A
    c.relative(bytes.fromhex('89 05'), data+100)

    def reject(prefix, address, suffix=b'', condition=bytes.fromhex('0f 85')):
        c.relative(prefix, address, suffix); c.relative(condition, 'out')

    reject(bytes.fromhex('83 3d'), data, b'\x01')
    c.emit(b'\x48\xb8' + struct.pack('<Q', base+APP_GLOBAL) + b'\x48\x8b\x00')
    c.emit(bytes.fromhex('48 85 c0')); c.relative(bytes.fromhex('0f 84'), 'out')  # app != 0
    reject(bytes.fromhex('48 3b 05'), data+24)
    c.emit(bytes.fromhex('83 b8') + struct.pack('<I', FRONTEND_OFFSET) + b'\x00')  # frontend == 0
    c.relative(bytes.fromhex('0f 85'), 'out')
    if not allow_combat:
        c.emit(bytes.fromhex('80 b8') + struct.pack('<I', COMBAT_OFFSET) + b'\x00')
        c.relative(bytes.fromhex('0f 85'), 'out')
    if lane == 'flash_pub':
        reject(bytes.fromhex('48 3b 3d'), data+32)  # RDI == app + OWNER_OFFSET
        c.emit(bytes.fromhex('80 bf') + struct.pack('<I', ALTERNATE_OFFSET) + b'\x00')
        c.relative(bytes.fromhex('0f 85'), 'out')
    else:
        # flash_upd (0x930849): no RDI/ALTERNATE_OFFSET; check ECX != 0 and ECX == [app + OWNER_OFFSET]
        c.emit(bytes.fromhex('85 c9')); c.relative(bytes.fromhex('0f 84'), 'out')
        c.relative(bytes.fromhex('4c 8b 15'), data+32)  # r10 = app + OWNER_OFFSET
        c.emit(bytes.fromhex('41 3b 0a')); c.relative(bytes.fromhex('0f 85'), 'out')  # cmp ecx, [r10]
    c.emit(bytes.fromhex('4c 8b 90') + struct.pack('<I', ATTACHMENT_OFFSET))
    reject(bytes.fromhex('4c 3b 15'), data+48)  # same attachment handle
    c.relative(bytes.fromhex('4c 8b 15'), data+40)  # ship
    c.emit(bytes.fromhex('4d 85 d2')); c.relative(bytes.fromhex('0f 84'), 'out')
    c.emit(bytes.fromhex('41 80 ba') + struct.pack('<I', SHIP_ACTIVE_OFFSET) + b'\x01')
    c.relative(bytes.fromhex('0f 85'), 'out')
    for offset in SHIP_ZERO_OFFSETS:
        if offset == SHIP_POWER_OFFSET and allow_power:
            continue
        if offset == SHIP_ZERO_OFFSETS[0]: c.emit(b'\x41\x80\xba' + struct.pack('<I', offset) + b'\x00')
        else: c.emit(b'\x41\x83\xba' + struct.pack('<I', offset) + b'\x00')
        c.relative(bytes.fromhex('0f 85'), 'out')
    c.emit(b'\x48\xb8' + struct.pack('<Q', tick) + b'\xff\xd0')
    c.relative(bytes.fromhex('48 89 05'), data+104)
    reject(bytes.fromhex('48 3b 05'), data+16, condition=bytes.fromhex('0f 83'))  # hard stop
    c.relative(bytes.fromhex('4c 8b 15'), data+56)
    c.emit(bytes.fromhex('49 3b 02')); c.relative(bytes.fromhex('0f 83'), 'out')  # pilot deadline
    # Coherent seqlocked 4-float snapshot from data+112.
    c.relative(bytes.fromhex('44 8b 15'), data+4)
    c.emit(bytes.fromhex('41 f6 c2 01')); c.relative(bytes.fromhex('0f 85'), 'out')
    reject(bytes.fromhex('48 3b 05'), data+8, condition=bytes.fromhex('0f 83'))  # command deadline
    c.relative(bytes.fromhex('0f 10 05'), data+112)  # xmm0 = (C_r, C_g, C_b, s)
    reject(bytes.fromhex('44 3b 15'), data+4)
    # Strength s == 0 -> passthrough.
    c.emit(bytes.fromhex('66 0f 70 c8 ff'))  # pshufd xmm1, xmm0, 0xff -> (s, s, s, s)
    c.emit(bytes.fromhex('0f 57 d2'))        # xorps xmm2, xmm2
    c.emit(bytes.fromhex('0f 2e ca'))        # ucomiss xmm1, xmm2
    c.relative(bytes.fromhex('0f 86'), 'out')  # jbe out (passthrough when s <= 0 or NaN)
    # Pack native (F_r, F_g, F_b, a) into xmm3; xmm5[0] = a.
    c.emit(bytes.fromhex('f3 0f 10 5c 24 40'))
    c.emit(bytes.fromhex('f3 0f 10 64 24 50'))
    c.emit(bytes.fromhex('0f 14 dc'))
    c.emit(bytes.fromhex('f3 0f 10 a4 24 f0 00 00 00'))
    c.emit(bytes.fromhex('f3 0f 10 ac 24 f8 00 00 00'))
    c.emit(bytes.fromhex('0f 14 e5'))
    c.emit(bytes.fromhex('0f 16 dc'))
    # xmm2 = (1,1,1,1); clamp a in [0,1], s <= 1.
    c.emit(bytes.fromhex('b8 00 00 80 3f 66 0f 6e d0 0f c6 d2 00'))
    c.emit(bytes.fromhex('0f 57 e4 f3 0f 5f ec f3 0f 5d ea 0f c6 ed 00 0f 5d ca'))
    # xmm4 = 1 - s; xmm2 = a2 = a + s*(1-a).
    c.emit(bytes.fromhex('0f 28 e2 0f 5c e1 0f 5c d5 0f 59 d1 0f 58 d5'))
    # xmm3 = RGB2 = (F*a*(1-s) + C*s) / a2.
    c.emit(bytes.fromhex('0f 59 dd 0f 59 dc 0f 59 c1 0f 58 d8 0f 5e da'))
    # Write RGB2 and a2 back to stack argument slots.
    c.emit(bytes.fromhex('f3 0f 11 5c 24 40'))
    c.emit(bytes.fromhex('0f 28 c3 0f c6 c0 55 f3 0f 11 44 24 50'))
    c.emit(bytes.fromhex('0f c6 db aa f3 0f 11 9c 24 f0 00 00 00'))
    c.emit(bytes.fromhex('f3 0f 11 94 24 f8 00 00 00'))
    c.relative(bytes.fromhex('48 ff 05'), data+72)  # applied
    c.label('out')
    for r in range(6):
        c.emit(bytes([0xf3, 0x0f, 0x6f, 0x44+8*r, 0x24, 0x20+16*r]))
    c.emit(bytes.fromhex('48 8d a4 24 88 00 00 00 41 5b 41 5a 41 59 41 58 5a 59 58 9d'))
    c.emit(bytes.fromhex('ff 25 00 00 00 00') + struct.pack('<Q', base+SETTER))
    raw = c.finish()
    if len(raw) >= BLOCK: raise ValueError('cave overlaps its data block')
    return raw


class Lane:
    """One cave plus its data block, in this process. publish() is the single writer."""
    def __init__(self, lane, base, cave, tick, pilot_address, allow_combat=True,
                 memmove=C.memmove, string_at=C.string_at):
        self.lane = lane; self.base = int(base); self.cave = int(cave); self.data = self.cave+BLOCK
        self.rva = SITES['greyout' if lane == 'critical' else lane]; self.site = self.base+self.rva
        self.original = original_call(self.rva)
        self.patch = b'\xe8' + struct.pack('<i', self.cave-self.site-5)
        self.code = code_bytes(self.cave, self.base, self.data, tick, lane, allow_combat)
        self.memmove = memmove; self.string_at = string_at
        self.sequence = 0; self.identity = None; self.installed = False
        self._write(0, bytes(DATA_SIZE))
        self._write(16, struct.pack('<Q', NEVER))  # no hard stop: the 100 ms command lease is the stop
        self._write(56, struct.pack('<Q', int(pilot_address)))

    def _write(self, offset, raw):
        self.memmove(self.data+offset, raw, len(raw))

    def write_code(self):
        """Cave bytes into the (RWX) allocation, before the call site is switched."""
        self.memmove(self.cave, self.code, len(self.code))
        if self.string_at(self.cave, len(self.code)) != self.code: raise RuntimeError('cave readback mismatch')

    def set_identity(self, app, ship, attachment):
        """Expected app, publisher, ship and attachment; the cave passes native through on any mismatch."""
        identity = (int(app), int(app)+OWNER_OFFSET if app else 0, int(ship), int(attachment))
        if identity != self.identity:
            self.identity = identity
            self._write(24, struct.pack('<QQQQ', identity[0], identity[1], identity[2], identity[3]))

    def publish(self, now_tick, args, enabled):
        """Seqlocked command: two floats valid for COMMAND_MS. enabled False passes native through."""
        a, b = (float(x) for x in args)
        if not (math.isfinite(a) and math.isfinite(b)): raise ValueError('non-finite lane command')
        if self.lane == 'greyout':
            if not 0. <= a <= 1.: raise ValueError('greyout must be 0..1')
        elif self.lane == 'critical':
            if not (0. <= a <= 1. and 0. <= b <= 1.): raise ValueError('critical tint and greyout must be 0..1')
        elif not (-1. <= a < b <= 1. and b-a >= .009): raise ValueError('vignette radii must be ordered')
        self.sequence += 2
        self._write(4, struct.pack('<I', self.sequence-1))
        self._write(8, struct.pack('<Q', int(now_tick)+COMMAND_MS))
        self._write(64, struct.pack('<ff', a, b))
        self._write(4, struct.pack('<I', self.sequence))
        self._write(0, struct.pack('<I', int(bool(enabled))))

    def disable(self):
        self._write(0, bytes(4))

    def snapshot(self):
        raw = self.string_at(self.data, 112)
        applied, visits = struct.unpack_from('<QQ', raw, 72)
        return {'applied': applied, 'visits': visits, 'native': struct.unpack_from('<ff', raw, 88)}


class FlashLane(Lane):
    """Four-float (R, G, B, strength) seqlocked flash overlay lane for gFrontendFlashColourVec4."""
    def __init__(self, lane, base, cave, tick, pilot_address, allow_combat=True,
                 memmove=C.memmove, string_at=C.string_at):
        self.lane = lane; self.base = int(base); self.cave = int(cave); self.data = self.cave+BLOCK
        self.rva = FLASH_SITES[lane]; self.site = self.base+self.rva
        self.original = original_call(self.rva)
        self.patch = b'\xe8' + struct.pack('<i', self.cave-self.site-5)
        self.code = flash_code_bytes(self.cave, self.base, self.data, tick, lane, allow_combat)
        self.memmove = memmove; self.string_at = string_at
        self.sequence = 0; self.identity = None; self.installed = False
        self._write(0, bytes(DATA_SIZE))
        self._write(16, struct.pack('<Q', NEVER))
        self._write(56, struct.pack('<Q', int(pilot_address)))

    def publish(self, now_tick, args, enabled):
        """Seqlocked command: (r, g, b, strength) valid for COMMAND_MS. enabled False passes native through."""
        r, g, b, s = (float(x) for x in args)
        if not all(math.isfinite(x) for x in (r, g, b, s)): raise ValueError('non-finite flash lane command')
        if not (0. <= r <= 1. and 0. <= g <= 1. and 0. <= b <= 1. and 0. <= s <= 1.):
            raise ValueError('flash RGBA must be 0..1')
        self.sequence += 2
        self._write(4, struct.pack('<I', self.sequence-1))
        self._write(8, struct.pack('<Q', int(now_tick)+COMMAND_MS))
        self._write(112, struct.pack('<ffff', r, g, b, s))
        self._write(4, struct.pack('<I', self.sequence))
        self._write(0, struct.pack('<I', int(bool(enabled))))

    def snapshot(self):
        raw = self.string_at(self.data, 112)
        applied, visits = struct.unpack_from('<QQ', raw, 72)
        return {'applied': applied, 'visits': visits, 'native': struct.unpack_from('<ffff', raw, 88)}

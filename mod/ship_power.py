"""T121: pick the ship's power mode from a button (user 2026-11-13: "a cycle back/forward switch or direct to each setting").

Build 186923 / Steam 26924890 (re-verified from 185034): the game's Cycle Power handler
(0x1793E09..0x1793F48, in cGcSpaceshipComponent::UpdateControlled) does three things on a press of action 0x2C:
- ship+0x675C = (value + 1) % 4. Names from its own table: 0 BALANCED, 1 GUNS, 2 ENGINE, 3 SHIELD.
- ship+0x6760 = the game time float at module+0x7244DA4; the HUD shows the power indicator while
  now - that time is under a constant.
- builds the localized UI_POWER_SETTING_CHANGED[_ALT] + UI_POWER_SETTING_* text and calls 0x9D71C0 on
  [module+0x6F71768] + 0x86E470 (the HUD notice queue) with duration 1.5s, colour 0x63BC710, tag 0x41EB3474,
  and icon handle from [app+0x60] + (icon_id*3 + 0x105A)*8 (no Wwise sound event is posted there).
Every consumer reads ship+0x675C directly; PowerNotifier posts the native text notice from the flight thread.
"""
import ctypes as C
import struct

POWER_OFFSET = 0x675C  # ship: power selection (dword)
POWER_TIME_OFFSET = 0x6760  # ship: game time of the last change (float)
GAME_TIME = 0x7244DA4  # module: the game time the handler stamps (float)
MODES = ('balanced', 'weapons', 'engines', 'shields')
# Button action -> what it asks for: a step round the game's own order, or one mode.
ACTIONS = {'mod.power-next': 'next', 'mod.power-previous': 'previous',
           **{'mod.power-'+name: index for index, name in enumerate(MODES)}}

APP_GLOBAL = 0x6F71768  # cGcApplication::Data
NOTICE_QUEUE_OFFSET = 0x86E470  # app: HUD text notice receiver
APP_ICONS_OFFSET = 0x60  # app: HUD icon resource handle array
ICON_BASE_INDEX = 0x105A  # icon table: base slot index for power icons
NAME_TABLE = 0x4BCC8E0  # .rdata: 4 x 32-byte UI_POWER_SETTING_* entries
NAME_STRIDE = 0x20
CHANGED_KEY = 0x4BCAA18  # .rdata: UI_POWER_SETTING_CHANGED
CHANGED_ALT_KEY = 0x4BCAA38  # .rdata: UI_POWER_SETTING_CHANGED_ALT
ICON_IDS_RVA = 0x4B589C0  # .rdata: 4 x int32 icon indices (162, 120, 152, 142)
NOTICE_COLOUR_RVA = 0x63BC710  # .data: 4 x float notice colour
NOTICE_DURATION_RVA = 0x4BFB8FC  # .rdata: float 1.5s notice duration
NOTICE_TAG = 0x41EB3474  # cycle power notice arg5 tag

LOC_TABLE_GET_RVA = 0x1CE900
LOC_LOOKUP_ID_RVA = 0x2C493B0
LOC_LOOKUP_OPT_RVA = 0x2C49580
NOTICE_FN_RVA = 0x9D71C0

EXPECTED_NAMES = (
    b'UI_POWER_SETTING_BALANCED'.ljust(NAME_STRIDE, b'\0')
    + b'UI_POWER_SETTING_GUNS'.ljust(NAME_STRIDE, b'\0')
    + b'UI_POWER_SETTING_ENGINE'.ljust(NAME_STRIDE, b'\0')
    + b'UI_POWER_SETTING_SHIELD'.ljust(NAME_STRIDE, b'\0')
)
EXPECTED_ICON_IDS = struct.pack('<4i', 162, 120, 152, 142)
EXPECTED_DURATION = 1.5

PINS = {  # rva -> bytes at that rva (exe on disk, build 186923)
    0x1793E09: ('8b865c67000033dbffc083f8040f4cd8899e5c670000f30f10057d0fab05f30f118660670000c685c02c000000'
                'c6858815000000e8beaaa3fe488d0d978a43034863fb488bd748c1e2054803d1488bc8e852554b01'),
    0x1793E86: 'e875aaa3fe488d0d866b430385db488d159d6b4303480f44d14533c0488bc8e8d6564b01',
    0x1793EDA: ('488b1587d87d054c8d3d18c186fe496384bfc089b5044c8d0d1988c204c6442450000f28d6c644244800c644244000'
                'f3440f11642438488d0c40488b4260488d895a100000c6442430004c8d04c8488d8a70e486004c89442428488d95c02c'
                '0000c74424207434eb41e8783224ff'),
    NOTICE_FN_RVA: '488bc448895808488970104889781855488da8c8fdffff4881ec30030000448b81a4020000498bf10f2970e80f28f248',
    LOC_TABLE_GET_RVA: '4883ec2865488b042558000000b9481d0000488b008b040139054a21d3060f8fe6000000488d05d598d2064883c428c3',
    LOC_LOOKUP_ID_RVA: '4889742410574883ec20488b05a7a69800488bfa488bf1483942187538488b058ca6980048394210752b488b0577a698',
    LOC_LOOKUP_OPT_RVA: '48896c24104889742418574883ec400f57c0498be8488bf2488bf90f114424200f114424304885d27446440fb60a4533',
}

LocTableFn = C.CFUNCTYPE(C.c_void_p)
LocLookupIdFn = C.CFUNCTYPE(C.c_char_p, C.c_void_p, C.c_void_p)
LocLookupOptFn = C.CFUNCTYPE(C.c_char_p, C.c_void_p, C.c_void_p, C.c_void_p)
NoticeFn = C.CFUNCTYPE(None, C.c_void_p, C.c_char_p, C.c_float, C.c_void_p, C.c_uint32,
                       C.c_void_p, C.c_uint8, C.c_float, C.c_uint8, C.c_uint8, C.c_uint8)


def _q(read, address):
    data = read(address, 8)
    return struct.unpack('<Q', data)[0] if len(data) == 8 else 0


def _i32(read, address):
    data = read(address, 4)
    return struct.unpack('<i', data)[0] if len(data) == 4 else 0


def _f32(read, address):
    data = read(address, 4)
    return struct.unpack('<f', data)[0] if len(data) == 4 else 0.


def verify(read, base):
    """True when every pinned Cycle Power instruction and .rdata table matches build 186923."""
    try:
        for rva, expected in PINS.items():
            if read(base + rva, len(expected) // 2).hex() != expected:
                return False
        if read(base + NAME_TABLE, len(EXPECTED_NAMES)) != EXPECTED_NAMES:
            return False
        if read(base + CHANGED_KEY, 25) != b'UI_POWER_SETTING_CHANGED\0':
            return False
        if read(base + CHANGED_ALT_KEY, 29) != b'UI_POWER_SETTING_CHANGED_ALT\0':
            return False
        if read(base + ICON_IDS_RVA, 16) != EXPECTED_ICON_IDS:
            return False
        if _f32(read, base + NOTICE_DURATION_RVA) != EXPECTED_DURATION:
            return False
    except Exception:
        return False
    return True


class PowerNotifier:
    """Flight-thread helper that posts the native UI_POWER_SETTING_* HUD text notice."""

    def __init__(self, base, read=None, functions=None):
        self.base = int(base)
        self.read = C.string_at if read is None else read
        self.verified = bool(self.base and verify(self.read, self.base))
        if not self.verified:
            self._loc_table = self._lookup_id = self._lookup_opt = self._post_notice = None
        elif functions is not None:
            self._loc_table, self._lookup_id, self._lookup_opt, self._post_notice = functions
        else:
            self._loc_table = LocTableFn(self.base + LOC_TABLE_GET_RVA)
            self._lookup_id = LocLookupIdFn(self.base + LOC_LOOKUP_ID_RVA)
            self._lookup_opt = LocLookupOptFn(self.base + LOC_LOOKUP_OPT_RVA)
            self._post_notice = NoticeFn(self.base + NOTICE_FN_RVA)

    def _format_text(self, selected):
        table = self._loc_table()
        if not table:
            return None
        name_raw = self._lookup_id(table, self.base + NAME_TABLE + selected * NAME_STRIDE)
        key_rva = CHANGED_KEY if selected == 0 else CHANGED_ALT_KEY
        fmt_raw = self._lookup_opt(table, self.base + key_rva, None)
        if not name_raw or not fmt_raw:
            return None
        name = name_raw.decode('utf-8', 'replace')
        fmt = fmt_raw.decode('utf-8', 'replace')
        return fmt.replace('%SETTING%', name, 1).encode('utf-8')

    def notify(self, selected):
        """Post the native HUD notice for power mode 0..3. Must run on the flight thread."""
        if not self.verified or type(selected) is not int or not 0 <= selected <= 3:
            return False
        app = _q(self.read, self.base + APP_GLOBAL)
        if not app:
            return False
        icons = _q(self.read, app + APP_ICONS_OFFSET)
        if not icons:
            return False
        text = self._format_text(selected)
        if not text:
            return False
        icon_id = _i32(self.read, self.base + ICON_IDS_RVA + selected * 4)
        icon_ptr = icons + (icon_id * 3 + ICON_BASE_INDEX) * 8
        duration = _f32(self.read, self.base + NOTICE_DURATION_RVA)
        self._post_notice(
            app + NOTICE_QUEUE_OFFSET,
            text,
            duration,
            self.base + NOTICE_COLOUR_RVA,
            NOTICE_TAG,
            icon_ptr,
            0,
            0.0,
            0,
            0,
            0,
        )
        return True


def wanted(current, request):
    """The power selection a request leads to, or None when it changes nothing or the state is unknown."""
    if type(current) is not int or not 0 <= current <= 3:
        return None
    if request == 'next': target = (current+1) % 4
    elif request == 'previous': target = (current-1) % 4
    elif type(request) is int and 0 <= request <= 3: target = request
    else: return None
    return None if target == current else target


def select(ship, base, request):
    """Write the selection and its timestamp on the piloted ship; returns the new selection or None."""
    if not ship or not base:
        return None
    field = C.c_uint32.from_address(ship+POWER_OFFSET)
    target = wanted(field.value, request)
    if target is None:
        return None
    C.c_float.from_address(ship+POWER_TIME_OFFSET).value = C.c_float.from_address(base+GAME_TIME).value
    field.value = target
    return target

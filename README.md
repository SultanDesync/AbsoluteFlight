# Absolute Flight for No Man's Sky (0.4.1-gog.1)

Your HOTAS, read 1:1 and fed straight into the ship's flight model. No vJoy, no Steam Input mapping,
no controller emulation. Optional Sultan flight model with atmosphere flight, manual landing,
ditching and crash damage.

**GOG preview for Windows**
This port is based on Absolute Flight 0.4.1-beta. One Windows GOG flight test
covered the main menu, the pause menu and all six axes with the Sultan flight model.
VR, Proton and Exocraft still need testing on GOG. Future game updates may require
a separate GOG build.
Use a backed-up save and keep multiplayer off during the first test. The GOG and Steam
versions share bindings and tunings in `%LOCALAPPDATA%\AbsoluteHOTAS`.

**Made with AI:** the code was written by AI coding agents under my direction. I designed it, directed
the research and flew every feature. See [HOW-IT-WAS-MADE.md](HOW-IT-WAS-MADE.md) for who did what, and
what that means for you.

**Discord:** https://discord.gg/jjk8nEMzFK is where testing happens: bug reports, feedback, shared tunings,
new builds and tester chat. See "Reporting a problem" below.

## What you need

- No Man's Sky on **GOG, build 187408** (Galaxy build 60265751958738515). On any other build the mod
  stays off and the game plays as normal. If the pause menu's Options list looks wrong after a game update,
  delete `GAMEDATA\MODS\AbsoluteFlight\UI` until a new release catches up.
- Windows 10 or 11, 64-bit.
- Nothing else: Python and everything the mod needs come inside the zip. There's no launcher and nothing to run.

For other versions, see [PLATFORMS.md](PLATFORMS.md).

## Install

1. Open your GOG installation of No Man's Sky. Choose the
   folder with `Binaries` and `GAMEDATA` in it.
2. If another mod already uses `Binaries\winmm.dll`, stop here and keep that file.
3. Open the zip and drag both of its folders, **Binaries** and **GAMEDATA**, into the game folder. If
   Windows asks, choose to merge the folders.

That adds two files, `Binaries\winmm.dll` and `Binaries\AbsoluteFlight-Proton.asi` (the Linux patch; it does
nothing on Windows), and one folder, `GAMEDATA\MODS\AbsoluteFlight`. No game file is changed. The folder's `UI\SWITCHERPAGENEW.MBIN` adds the Absolute Flight button to the pause menu's Options
list; if another mod changes that same file, only one of them wins.

- Avoid duplicate HOTAS bindings in external controller software.
  If the game also reads the HOTAS, the mod sees a conflict and hands those axes back to the game.

## Play

1. Start No Man's Sky from GOG Galaxy or directly from `Binaries\NMS.exe`. The mod loads with the game.
2. Open the Absolute Flight menu. In game: pause, then **Options > Absolute Flight**. From the main menu,
   before loading a save: **Options > Controls > Absolute Flight Setup** (at the bottom of the Controls page).
3. Bind your stick axes and throttle under **Flight Axes**: select a binding, then move the axis.
4. Optional: bind ship, combat and quick-menu buttons under **Buttons** (they press the game's own actions),
   and exocraft steering, throttle, camera and buttons under **Exocraft**.

If **Absolute Flight Setup** isn't at the bottom of the main menu's Controls page, the mod didn't load: see
"Reporting a problem". If only the pause menu's **Absolute Flight** button is missing, check that
`GAMEDATA\MODS\AbsoluteFlight\UI\SWITCHERPAGENEW.MBIN` is there and that no other mod replaces it.

The game's own mod list shows ABSOLUTEFLIGHT. Turning mods off there doesn't turn Absolute Flight off; to
play without it, rename `Binaries\winmm.dll` (for example to `winmm.dll.off`) and rename it back later.

## Update

1. Delete `GAMEDATA\MODS\AbsoluteFlight` in the game folder.
2. Install the new zip the same way. Your settings, bindings and tunings carry over: they live in
   `%LOCALAPPDATA%\AbsoluteHOTAS`, not in the game folder.

**Coming from a Play.bat build (alpha.21 or earlier):** install as above, then delete the folder you unzipped
that build into. Your settings carry over. Don't run the old Play.bat with the new install in place: it would
load the mod twice.

## What's been flown on Steam

Sultan's flight model has its own style for each ship class. Fighter, Explorer, Shuttle and Exotic have
been flown and tuned. **Hauler, Living ship, Solar and Sentinel interceptor are untested**: their styles
are first drafts, so your feedback there is the first anyone has flown them. Fly any class back to its shipped
style with **Reset class** on the Flight Tuning page.

**Corvette flight modeling is a work in progress.** It flies a first baseline while its style is still being
decided, so expect it to change between builds. Its autopilot hands control back to the game while engaged.
Manual landing doesn't work on the Corvette yet (its hull rests too high above the ground for touchdown to
trigger): land it the game's way, with **Atmosphere Flight > Manual landing** off.

## Tuning and sharing a flight model

Each ship class has named tunings. In **Absolute Flight Setup > Flight Tuning**, the **Tuning** row lists
**Sultan's** (built in, always there to go back to) and any tuning files for the class you're flying.

- Change values on Flight Tuning or Atmosphere Flight; the tuning shows **(edited)** until you save.
- **Save tuning** writes your changes back to the selected tuning's file. **Save as new tuning** writes a
  new `<Class>_Custom.json` and selects it.
- Tuning files live in `%LOCALAPPDATA%\AbsoluteHOTAS\flight-tunings`, named `<Class>_<Name>.json`, for
  example `Exotic_MyCustom.json`. Rename a file to rename the tuning.
- To share a tuning, post the file in **#tunings** on the Discord. To try someone else's, put their file
  in that folder and pick it on the Tuning row.

Class names for files: Hauler, Fighter, Explorer, Shuttle, Exotic, Living, Solar, Interceptor, Corvette.

## Known issues and coming soon

- **Take-off from your throttle is coming soon.** For now, take off with the game's own take-off control:
  bind a stick or throttle button to that key on the **Buttons** page (add a custom key) and hold it while
  landed. Check **Options > Controls** in game for which key that is.
- **Manual landing is experimental.** With Sultan atmosphere flight, lowering the landing gear switches to
  a hover mode and the mod presses the game's Land for you near the ground. Expect rough touchdowns. Turn it
  off under **Atmosphere Flight > Manual landing** to land the game's way.
- **The game's own boost still works** and takes over from Sultan's flight model while you use it. For
  Sultan's boost, bind **Sultan boost** on the Buttons page (and turn boost on in the class's Flight Tuning).
- **Flight actions only work while you fly.** Sultan boost, parking brake, landing gear, trim and eject
  do nothing on foot, landed, or in menus. Keyboard and mouse bindings work everywhere.
- **Bindings pause in the Absolute Flight menu** and while a binding is being recorded.
- **Corvette flight modeling is a work in progress**, and four ship classes are untested (see "What's been flown").

## Feature requests

Absolute Flight's features are locked for now while I make this version solid, so I'm not adding new features
to it. Requests like gamepad input for the flight model won't go on the to-do list for now.
If you want to build a feature like that in a mod of your own alongside Absolute Flight, ask me on the Discord
and I'll help where I can. I can't promise the two mods will keep working together after every update.

## Reporting a problem and giving feedback

Join the Discord at https://discord.gg/jjk8nEMzFK. Once you have the Tester role:

- **Bugs** go in **#bug-reports**, one post per problem:
  1. In game: pause, **Options > Absolute Flight > Save support bundle**.
  2. Attach the newest zip from `%LOCALAPPDATA%\AbsoluteHOTAS\support` (paste that into Explorer's
     address bar) with a few lines on what you were doing.
- **Flight feel, ideas and menu thoughts** go in **#feedback**. Say which ship class and where (space,
  atmosphere, landing).
- **The mod didn't load** (no Absolute Flight in Options, or no Absolute Flight Setup on Controls): post in **#bug-reports** with
  `proxy.log`, `python-boot.log` and the newest `pymhf-*.log` from `%LOCALAPPDATA%\AbsoluteHOTAS\logs`.
  If that folder has no `proxy.log`, the game never loaded `Binaries\winmm.dll`: check it's in the right folder.
- **Questions and general chat** go in **#af-chat**. New builds are posted in **#builds**.

Your settings and logs live in `%LOCALAPPDATA%\AbsoluteHOTAS`. The mod sends nothing anywhere; a
support bundle only leaves your PC when you post it.

## Uninstall

1. In the game folder, delete `Binaries\winmm.dll`, `Binaries\AbsoluteFlight-Proton.asi` and
   `GAMEDATA\MODS\AbsoluteFlight`.
2. Keep `%LOCALAPPDATA%\AbsoluteHOTAS` if you use the Steam version or want to keep your settings.

Deleting `winmm.dll` alone already turns the mod off. Absolute Flight never changes the game's own files.

---

Absolute Flight is MIT licensed (see [LICENSE](LICENSE)). The Python runtime, packages and Rust crates it
ships keep their own licences: see [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

Absolute Flight is an unofficial fan mod, not made, endorsed or supported by Hello Games. No Man's Sky
is a trademark of Hello Games.

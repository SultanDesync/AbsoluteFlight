"""HOTAS settings schema, validation and live-apply store with atomic JSON persistence.

One schema drives the native rows, the instruments, validation and the flight consumer. IDs
reuse the AbsoluteHOTAS source control IDs where the meaning carries over (research/14), so
a later profile importer (research/15) maps them directly; NEW marks NMS-only settings.
Fractions are stored 0..1 and shown as percent. Edits apply immediately, as native NMS
options do; save() runs when the menu is left, revert() restores the saved file.
"""
from dataclasses import dataclass,field,replace
import json
import math
import os
from pathlib import Path
import re
import hotas_buttons
from ai_pilots import KNOBS as AI_KNOBS
from ai_evasion_model import AIM_KNOBS
from ai_combat import COMBAT_KNOBS

SCHEMA_VERSION=5
SCHEMA_VERSIONS=(2,3,4,SCHEMA_VERSION)
# The shipped class style, baked into the build: the first named flight tuning, never a file (flight_tunings).
SULTAN_TUNING="Sultan's"
# Schema 4 (2026-10-20) negated the lateral strafe command so Invert off follows the stick. Older files saved
# Invert on to fix a backwards default and saved off by default, so both load as off.
LATERAL_SIGN_SCHEMA=4
# Schema 5 (2026-11-25) lowered the default atmosphere ceiling (12000 -> 3500) and thick air top (1000 -> 500).
# Older files with those exact old defaults migrate to the new defaults; custom user values stay intact.
AIR_CEILING_SCHEMA=5
# Canonical input-bus token: hardware instance GUID or the reserved D21 agent source.
AXIS_TOKEN=re.compile(r'^(\{[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\}|(?i:virtual:agent-0))@axis:0x(3[0-7])$')
AXIS_USAGE_NAMES=('X','Y','Z','Rx','Ry','Rz','Slider 1','Slider 2')
AXIS_CHANNELS=(('pitch','Pitch'),('yaw','Yaw'),('roll','Roll'),('strafe-lateral','Lateral strafe'),('strafe-vertical','Vertical strafe'))
MIN_GAP=.05
# Flight-model profiles (D19 addendum). Sultan's Flight Tuning is the Newtonian model with the
# parking brake (docs/FLIGHT-MODEL-BRIEF.md, T55); it stays out of the menu until that build exists.
SULTAN_FLIGHT_AVAILABLE=True
FLIGHT_MODELS=(('vanilla','Vanilla'),('vanilla-strafe','Vanilla + strafe'))+((('sultan',"Sultan's Flight Tuning"),) if SULTAN_FLIGHT_AVAILABLE else ())
STRAFE_MODELS=('vanilla-strafe','sultan')
SULTAN_ONLY=(('flight-model','sultan'),)
AIR_ONLY=SULTAN_ONLY+(('atmosphere-model','sultan'),)
# Manual landing is off for release (manual_landing.ENABLED, user 2026-10-25): its rows show only when it is built in.
LANDING_ON=(('manual-landing-built',True),)
VANILLA_ONLY=(('flight-model',('vanilla','vanilla-strafe')),)
SHIP_CLASSES={1:'Hauler',2:'Fighter',3:'Explorer',4:'Shuttle',6:'Exotic',7:'Living ship',8:'Solar',9:'Sentinel interceptor',10:'Corvette'}
ZONE_MIN_GAP=.005


@dataclass(frozen=True)
class Control:
    id:str
    kind:str  # bool | float | choice | axis-binding
    label:str
    help:str
    default:object=None
    low:float=0.
    high:float=1.
    step:float=.01
    unit:str='percent'  # percent | multiplier | per-second | speed | degrees
    choices:tuple=()  # ((value,label),...)
    visible:tuple=()  # ((control_id,value or tuple of allowed values),...), all must match
    new:bool=False  # not a source AbsoluteHOTAS control


def _axis_controls(channel,title):
    dz=.05 if channel.startswith('strafe') else 0.
    out=[Control(f'bind-{channel}-axis','axis-binding','Binding',f'Physical axis that drives {title.lower()}. Select to rebind, then move the axis.'),
         Control(f'{channel}-inverted','bool','Invert',f'Reverse the direction of {title.lower()}.',False)]
    if channel!='strafe-vertical':
        help_text='Output multiplier after the deadzone.'+(' Shared by vertical strafe.' if channel=='strafe-lateral' else '')
        out.append(Control(f'{channel}-sensitivity','float','Sensitivity',help_text,1.,.1,3.,.05,'multiplier'))
    out+=[Control(f'{channel}-deadzone','float','Deadzone','Centre travel that produces no output.',dz,0.,.5),
          Control(f'{channel}-saturation','float','Saturation','Deflection that reaches full output.',1.,.05,1.)]
    return out


HOTAS_ONLY=(('throttle-style','hotas'),)
HOSAS_ONLY=(('throttle-style','hosas'),)
NATIVE_HOTAS=HOTAS_ONLY+VANILLA_ONLY
NATIVE_HOSAS=HOSAS_ONLY+VANILLA_ONLY
# T123: a lever zone that is switched off hides its boundary; the range joins the zone above.
LEVER_ZONE_ON={'reverse-end':(('lever-reverse-mode',('full','proportional')),),'parking-end':(('lever-parking-enabled',True),)}
CONTROLS=(
    Control('flight-controls-enabled','bool','HOTAS flight control','Master switch. Off returns every flight axis to native NMS input.',True),
    # T125 (user 2026-11-13: 'we should look into adding experimental vr support'). mod/vr_mode.py, docs/VR-SUPPORT.md.
    Control('vr-experimental','bool','Experimental VR',"Only matters in a VR headset, and it is experimental. On: your HOTAS flies the ship in place of the game's in-world stick and throttle, and the mod flies without needing the game's desktop window in front. Off: in VR the mod leaves flight to the game. Either way the mod's own HUD, head tracking, lag pip, stick cursor and G effects stay off in VR. No effect in flat play.",False,new=True),
    Control('vr-flat-input','bool','Flat-screen input in flight',"Experimental VR only. On: while you pilot, the game treats its input as on a flat screen instead of waiting for the VR hand controllers, so bound buttons can fire, launch and work the quick menu without picking the controllers up. It switches back whenever a menu opens or you leave the seat, because the VR menus are worked with the hands. Turn it off if flying in VR was fine and something got worse.",True,visible=(('vr-experimental',True),),new=True),
    Control('vr-desk-input','bool','Keyboard and mouse buttons in VR',"Experimental VR only. On: with the game's desktop window in front, Esc on your keyboard opens the pause menu (and backs out of it), holding W takes off when landed, and in a game menu the left and right mouse buttons are select and back. The game itself takes no keyboard or mouse in VR, so the mod presses the game's own actions for you. Moving the mouse does not move the VR pointer yet.",True,visible=(('vr-experimental',True),),new=True),
    Control('vr-quick-menu-hud','bool','Quick menu in front of you in VR',"Experimental VR only, and not confirmed in a headset yet. On: when you open the quick menu with your HOTAS button, the game places it in the cockpit in front of you, as it does for players without hand controllers, instead of on your left hand. Opened with a VR controller, it stays on the hand. Off: always on the hand.",True,visible=(('vr-experimental',True),),new=True),
    Control('vr-menu-mouse','bool','Mouse moves the VR menu pointer',"Experimental VR only, and not confirmed in a headset yet. On: with the game's desktop window in front, moving your mouse moves the pointer in a game menu (the pause menu and its pages). The mouse cursor is kept in the middle of the game window while a menu is open.",True,visible=(('vr-experimental',True),),new=True),
    Control('vr-menu-pointer','bool','Stick moves the VR menu pointer',"Experimental VR only, and not confirmed in a headset yet. On: while a game menu is open (the pause menu and its pages), pitch and yaw move the menu's pointer through the game's own controller pointer, and the Fire button selects. Select and Back on the Buttons page, and the left and right mouse buttons, work as well. If the pointer moves the wrong way up, turn on Invert cursor vertical on the Buttons page.",True,visible=(('vr-experimental',True),),new=True),
    Control('flight-model','choice','Flight model','Vanilla: the native NMS flight model on your HOTAS axes. Vanilla + strafe: the same, with lateral and vertical strafe on their own axes.'+(" Sultan's Flight Tuning: Newtonian flight; the ship keeps its momentum until you thrust, with a parking brake to stop." if SULTAN_FLIGHT_AVAILABLE else ''),'vanilla-strafe',choices=FLIGHT_MODELS,new=True),
    # T128 (user 2026-11-13: 'might as well throw in a coupled flight mode ... some people like that'; 'Throttle sets speed').
    Control('sultan-coupled','bool','Coupled flight',"A flight assist for Sultan's Flight Tuning, off by default. On: the ship spends its own thrust to follow the nose. The throttle sets a speed for every throttle style (its position is a share of top speed, neutral is stop), and letting go of strafe brakes the sideways and vertical drift. It has only the thrust you have, so a fast ship still slides through a turn. Space only: near a planet the air model flies as usual. Off: the ship keeps its momentum until you thrust.",False,visible=SULTAN_ONLY,new=True),
    Control('sultan-power-modes','bool','Ship power changes thrust',"The game's ship power modes change Sultan's acceleration: engines power raises it on every axis, weapons and shields power lower it. The amounts are the game's own engine factors (normally +33% and -15%). In atmosphere that moves the top speed too, because thrust against drag sets it. The speed cap stays the same. Off: power modes leave Sultan's thrust alone.",True,visible=SULTAN_ONLY,new=True),
    Control('sultan-engine-audio','bool','Thrust engine audio',"Drive the ship's engine thrust sound and thrust/boost one-shots from Sultan's commanded acceleration instead of the native throttle, which stays silent while Sultan flies. Off leaves the game's engine audio alone.",False,visible=SULTAN_ONLY,new=True),
    Control('atmosphere-model','choice','Atmosphere flight',"Native: near a planet the game flies the ship, as before. Sultan: Sultan flight carries on down to the landing, with planet gravity, air that thickens toward the ground, drag and, for sleek hulls, lift. Each class flies its own air style: the Fighter carves like a jet, the Exotic, Living, Solar and Interceptor slide and lift in any direction, the Explorer sits between, and the Hauler and Shuttle are bricks on weak lift thrusters and strong mains. Corvette keeps native flight. Landing, takeoff and pulse stay native.",'sultan',choices=(('native','Native'),('sultan','Sultan')),visible=SULTAN_ONLY,new=True),
    Control('turn-rate-scale','float','Turn rate','Pitch and yaw rate at full deflection, after the game input curve. Applies on the next flight entry.',.85,.5,1.,.05,new=True),
    Control('strafe-authority','float','Strafe strength','Maximum native strafe correction at full deflection.',60.,10.,60.,5.,'speed',visible=(('flight-model','vanilla-strafe'),),new=True),
    # User 2026-11-16: "forward thrust launches ship ... we can only signal on a delta"; "maybe a setting to decide what they want to launch with?"
    Control('launch-control','choice','Launch with',"What takes off when you're landed, besides a Launch button. Throttle: push the throttle forward. A lever left forward never launches by itself: pull it back, then push it forward. Strafe up: push the vertical strafe axis (or hold Strafe up) up. Either: both work. Button only: only a Launch button (or W) takes off.",'either',choices=(('either','Either'),('throttle','Throttle'),('strafe-up','Strafe up'),('off','Button only')),new=True),
    Control('pip-visible','bool','Show aiming pip','Show the selected aiming pip. Lag mode initially supports manual aiming in Sultan space flight.',True,new=True),
    Control('pip-mode','choice','Aiming pip','Lead: put the reticle on the pip. Lag: put the pip on the target. Lag mode initially supports manual aiming in Sultan space flight.','lead',choices=(('lead','Lead'),('lag','Lag')),new=True),
    Control('aim-slowdown-enabled','bool','Aim slowdown','Gently reduce pitch and yaw input near the firing solution, without steering for you. Initially supports manual aiming in Sultan space flight.',False,new=True),
    Control('aim-slowdown-strength','float','Maximum input reduction','Largest reduction in pitch and yaw input at the centre of the aiming bubble. The reduction fades smoothly towards its edge.',.20,0.,.50,.01,visible=(('aim-slowdown-enabled',True),),new=True),
    Control('aim-slowdown-radius','float','Slowdown radius','Angular distance from the firing solution where pitch and yaw input begin to soften. Degrees keep the bubble consistent across field of view and resolution.',1.5,.25,5.,.25,'degrees',visible=(('aim-slowdown-enabled',True),),new=True),
    Control('aim-slowdown-escape','float','Full-stick escape starts','Stick deflection where the slowdown starts fading. Full deflection always restores full pitch and yaw authority.',.75,.25,1.,.05,visible=(('aim-slowdown-enabled',True),),new=True),
    Control('ai-pilots','choice','Enemy pilots','How pirates and police fly in space combat. Readable: they keep momentum and slide through turns like a Newtonian ship, turn slower, bank before they turn and commit to their moves, so you can read them and take position. Vanilla: the native NMS pilots. Match flight model: readable with Sultan flight, vanilla otherwise. Applies to every space dogfight, not only yours.','match',choices=(('match','Match flight model'),('readable','Readable'),('vanilla','Vanilla')),new=True),
    Control('ai-readability','float','Pilot readability','Blend from vanilla towards your pilot tuning below. 0% is vanilla; 100% uses the full tuning. Match flight model uses it only with Sultan flight.',1.,0.,1.,.05,visible=(('ai-pilots',('match','readable')),),new=True),
    Control('ai-lateral-grip','float','Lateral grip','How quickly pilots remove sideways drift. Lower lets them slide wider through turns; higher helps them hold your tail. The accepted feel is 0.8 /s.',*AI_KNOBS['ai-lateral-grip'],.1,'per-second',visible=(('ai-pilots',('match','readable')),),new=True),
    Control('ai-turn-rate','float','Pilot turn rate','Scale minimum and maximum turn rates together for easy and hard space pilots. Lower gives you more time to read a turn; 1x keeps the accepted rates.',*AI_KNOBS['ai-turn-rate'],.05,'multiplier',visible=(('ai-pilots',('match','readable')),),new=True),
    Control('ai-thrust-fade','float','Thrust fade starts','Share of top speed where pilot thrust starts fading. Lower makes speed build more gradually; higher keeps acceleration strong until nearer top speed.',*AI_KNOBS['ai-thrust-fade'],.05,visible=(('ai-pilots',('match','readable')),),new=True),
    Control('ai-attack-delay','float','Attack delay','Seconds between lining up an attack and being ready to fire. Higher gives you more time to react.',*AI_KNOBS['ai-attack-delay'],.05,'seconds',visible=(('ai-pilots',('match','readable')),),new=True),
    Control('ai-evasive-commitment','float','Evasive commitment','Seconds pilots commit to an urgent evasive break. Higher makes their movement easier to follow.',*AI_KNOBS['ai-evasive-commitment'],.25,'seconds',visible=(('ai-pilots',('match','readable')),),new=True),
    Control('ai-boost-alignment','float','Boost alignment','Largest angle from the attack heading where pilots may boost. Lower keeps boosting closer to straight runs; higher allows boost through wider turns.',*AI_KNOBS['ai-boost-alignment'],1.,'degrees',visible=(('ai-pilots',('match','readable')),),new=True),
    Control('ai-aim-tuning-enabled','bool','Maneuvers disrupt enemy aim','Tune enemy projectile gun precision and let measured acceleration disrupt shots aimed at you in Sultan space flight. S-turns and a barrel roll that changes your flight path count; spinning during steady drift does not. Beams use separate controls.',True,visible=SULTAN_ONLY+(('ai-pilots',('match','readable')),),new=True),
    Control('ai-aim-precision','float','Base aim precision','100% keeps the native gun spread; 50% doubles it. This controls shot spread rather than a fixed percentage of hits. Applies to projectile guns aimed at your ship.',*AIM_KNOBS['ai-aim-precision'],.05,visible=SULTAN_ONLY+(('ai-pilots',('match','readable')),('ai-aim-tuning-enabled',True)),new=True),
    Control('ai-evasion-loss','float','Maneuver accuracy loss','Extra gun spread at full disruption. 2x adds twice the base spread, for three times total spread. Measured acceleration on all three axes contributes; stronger combined maneuvers disrupt more.',*AIM_KNOBS['ai-evasion-loss'],.25,'multiplier',visible=SULTAN_ONLY+(('ai-pilots',('match','readable')),('ai-aim-tuning-enabled',True)),new=True),
    Control('ai-evasion-acceleration','float','Acceleration for full disruption','Measured acceleration that reaches maximum aim disruption. Lower makes gentle evasive maneuvers more effective. Actual velocity changes count, so held thrust at the speed cap does not keep disrupting aim.',*AIM_KNOBS['ai-evasion-acceleration'],1.,'acceleration',visible=SULTAN_ONLY+(('ai-pilots',('match','readable')),('ai-aim-tuning-enabled',True)),new=True),
    Control('ai-aim-recovery','float','Aim recovery time','Seconds for about two thirds of the extra spread to recover after your acceleration stops. About three times this interval removes most disruption.',*AIM_KNOBS['ai-aim-recovery'],.05,'seconds',visible=SULTAN_ONLY+(('ai-pilots',('match','readable')),('ai-aim-tuning-enabled',True)),new=True),
    Control('ai-low-health-beams','bool','Low-health beams','Allow space pilots to switch to beams when their own hull health falls below the threshold. Off prevents new low-health beam requests whenever readable tuning is active; an already active beam may finish its native one-second tail.',True,visible=(('ai-pilots',('match','readable')),),new=True),
    Control('ai-beam-switch-health','float','Beam switch health','Enemy hull health at or below which low-health beams may be requested. Native is 50%. Pilot readability blends this threshold; the switch above turns the behavior off outright.',*COMBAT_KNOBS['ai-beam-switch-health'],.05,visible=(('ai-pilots',('match','readable')),('ai-low-health-beams',True)),new=True),
    Control('ai-shield-recharge','bool','NPC shield recharge','Allow the five ordinary NPC shield profiles to recharge, including when depleted. Shared by enemies, squadron allies, traders, some planetary ships and swarm drones. Freighter and generator shields are unchanged. Off prevents recharge while readable tuning is active.',True,visible=(('ai-pilots',('match','readable')),),new=True),
    Control('ai-shield-delay-scale','float','NPC shield recharge delay','Multiplier on each shield profile delay after a hit. Higher gives you more time before shields restart. 1x keeps native delays: 3 to 12 seconds. These profiles are also used by some allied and planetary NPCs.',*COMBAT_KNOBS['ai-shield-delay-scale'],.25,'multiplier',visible=(('ai-pilots',('match','readable')),('ai-shield-recharge',True)),new=True),
    Control('ai-shield-refill-scale','float','NPC shield refill time','Multiplier on native shield refill duration. Higher refills more slowly; 1x keeps native durations of 1 to 10 seconds. Native per-frame rounding can stop very slow refill on low-health profiles. Shared NPC profiles also affect allies.',*COMBAT_KNOBS['ai-shield-refill-scale'],.25,'multiplier',visible=(('ai-pilots',('match','readable')),('ai-shield-recharge',True)),new=True),
    Control('hud-speed-readout','bool','Total speed readout','Show total speed beside the reticle, with forward speed, lever target and sideways drift. The cockpit number shows forward speed only.',True,visible=SULTAN_ONLY,new=True),
    Control('hud-velocity-marker','bool','Velocity marker','Show where the ship is actually moving (prograde), where it is moving away from (retrograde), and an edge arrow when neither is on screen.',True,visible=SULTAN_ONLY,new=True),
    Control('g-effects-enabled','bool','G-force effects','Sustained G drains your vision to monochrome, darkens the edges, then fades you to black, as with G-safe off in Star Citizen. Short spikes are fine; pulse hard manoeuvres. Sultan flight, flat first-person cockpit.',True,visible=SULTAN_ONLY,new=True),
    Control('vr-g-effects','bool','G-effects in VR',"Experimental VR only. Renders G-load monochrome, tunnel narrowing, positive-G blackout and negative-G crimson redout across both eyes in VR, and lets blackout or redout take flight controls when Blackout takes control is on. Off by default.",False,visible=SULTAN_ONLY+(('vr-experimental',True),('g-effects-enabled',True)),new=True),
    Control('g-blackout-controls','bool','Blackout takes control','You keep full control until you black out; then your stick inputs drop out and the ship coasts until you recover.',True,visible=SULTAN_ONLY+(('g-effects-enabled',True),),new=True),
    Control('g-tolerance-up','float','Tolerance: up (+G)','Sustained G you can hold accelerating up through the canopy, as when pulling a hard loop. Beyond it strain builds towards blackout.',11.,1.,40.,.5,'g',visible=SULTAN_ONLY+(('g-effects-enabled',True),),new=True),
    Control('g-tolerance-down','float','Tolerance: down (-G)','Sustained G accelerating down, as when pushing the nose over hard (redout side). Usually the lowest.',6.,1.,40.,.5,'g',visible=SULTAN_ONLY+(('g-effects-enabled',True),),new=True),
    Control('g-tolerance-lateral','float','Tolerance: sideways','Sustained G strafing or skidding sideways.',8.,1.,40.,.5,'g',visible=SULTAN_ONLY+(('g-effects-enabled',True),),new=True),
    Control('g-tolerance-forward','float','Tolerance: forward/back','Sustained G thrusting or braking along the nose. Usually the highest.',15.,1.,60.,.5,'g',visible=SULTAN_ONLY+(('g-effects-enabled',True),),new=True),
    Control('g-onset','float','Strain onset','Seconds at twice your tolerance from clear vision to blackout. Higher overload gets there faster.',4.,.5,20.,.25,'seconds',visible=SULTAN_ONLY+(('g-effects-enabled',True),),new=True),
    Control('g-recovery','float','Recovery','Seconds to recover fully once under tolerance, after a half-second delay.',4.,.5,20.,.25,'seconds',visible=SULTAN_ONLY+(('g-effects-enabled',True),),new=True),
    Control('g-unit-scale','float','Metres per game unit','Converts game acceleration to G. Unknown for NMS; 1 assumes a unit is a metre. Raise it to make every manoeuvre count as more G.',1.,.1,5.,.05,'multiplier',visible=SULTAN_ONLY+(('g-effects-enabled',True),),new=True),
    Control('hud-g-meter','bool','G meter','Show G below the reticle: total G, a ring sized to your tolerance with a dot where the force pushes your body, a fore/aft bar and strain while it builds. Uses the G-FORCE tolerances.',True,visible=SULTAN_ONLY,new=True),
    Control('hud-target-relative','bool','Target relative','With a target locked: range, closing speed (positive while closing) and relative speed under the speed readout, and a violet diamond where you drift relative to the target.',True,visible=SULTAN_ONLY,new=True),
    Control('hud-boost-gauge','bool','Boost heat gauge','Show Sultan boost heat beside the reticle: the hot zone where boost is strongest, the relight mark and overheat. Only for ship classes with Sultan boost enabled.',True,visible=SULTAN_ONLY,new=True),
    Control('hud-planetary','bool','Planetary layer',"Near a planet: altitude, vertical speed and atmosphere right of the reticle. Fades in on approach; also shown when the game takes over at low height. The game's own pitch ladder stays.",True,visible=SULTAN_ONLY,new=True),
    Control('hud-altitude','bool','Altitude',"Height above the planet's sea level, in game units. Not height above the ground: hills and valleys are not included.",True,visible=SULTAN_ONLY+(('hud-planetary',True),),new=True),
    Control('hud-vertical-speed','bool','Vertical speed','Climb (+) or sink (-) rate away from the planet centre, with an up or down arrow.',True,visible=SULTAN_ONLY+(('hud-planetary',True),),new=True),
    Control('hud-atmosphere','bool','Atmosphere','ATM on a planet with air, VAC on an airless one.',True,visible=SULTAN_ONLY+(('hud-planetary',True),),new=True),
    Control('hud-trim','bool','Lift trim','The lift trim you have set, as TRIM +62% under ATM/VAC. Shown only while a trim is set.',True,visible=SULTAN_ONLY+(('hud-planetary',True),),new=True),
    Control('hud-landing','bool','Landing guide',"With the gear down near the ground (Manual landing): a level bubble with your drift over the ground, a ground-height tape with the touchdown band, your sink rate and what the landing is waiting for.",True,visible=SULTAN_ONLY+LANDING_ON,new=True),
    Control('hud-mode-tag','bool','Flight mode tag','Who flies the ship, above the speed readout: SULTAN, or NATIVE with the reason (low height, landing) when the game takes over. Shown near planets and whenever the game flies.',True,visible=SULTAN_ONLY,new=True),
    Control('hud-brake-warning','bool','Parking brake warning','A red warning above the reticle while the parking brake is on. PARKING BRAKE LATCHED, on a plate between red bars, while the latch is set: thrust does nothing until you press the button again. A plain red PARKING BRAKE while you hold the button or the lever sits in its parking zone.',True,visible=SULTAN_ONLY,new=True),
    Control('vr-hud','bool','HUD in VR (experimental)',"Experimental VR only. Draws this HUD on the game's own in-world HUD panel in a headset. Nobody has seen it in a headset yet: if it is in the wrong place, covers something or flickers, turn it off and tell us. The velocity marker and target readout may not line up in VR; they have their own switches below. G effects are never drawn in VR.",True,visible=SULTAN_ONLY+(('vr-experimental',True),),new=True),
    Control('vr-hud-test','bool','VR HUD test card',"For VR testers. Draws a test card over the whole of the frame the mod's VR HUD is drawn into: a red border, amber centre lines and nine labelled points (TL to BR). Fly for a moment, take a screenshot or a photo through the lens, and turn it off. It tells us where that frame shows in the headset. It also draws a labelled card into every other interface frame the game draws (a code number and GUI +number), so the picture names the one its ship-forward elements use.",False,visible=SULTAN_ONLY+(('vr-experimental',True),('vr-hud',True)),new=True),
    Control('vr-crosshair','bool','VR crosshair',"Experimental VR only, and not confirmed in a headset yet. On: a crosshair floats on the game's own crosshair layer in front of you, where your guns aim, without a hand on the in-world stick (the game shows its own crosshair only while a VR controller holds that stick). Works with every flight model. Off by default.",False,visible=(('vr-experimental',True),),new=True),
    Control('hud-scale','float','HUD size','Size of the speed readout and velocity markers.',1.,.5,2.,.05,'multiplier',visible=SULTAN_ONLY,new=True),
    Control('hud-font','choice','HUD font','Game font used for the speed readout. Compare shows a sample line in each game font.','GAMEFONT',choices=(('GAMEFONT','Game font 1'),('GAMEFONT2','Game font 2'),('GAMEFONT3','Game font 3'),('GAMEFONT4','Game font 4'),('compare','Compare all')),visible=SULTAN_ONLY+(('hud-speed-readout',True),),new=True),
    *[c for channel,title in AXIS_CHANNELS for c in _axis_controls(channel,title)],
    Control('throttle-style','choice','Throttle style','HOTAS: a lever that stays where you leave it. HOSAS: a self-centring stick.','hosas',choices=(('hotas','HOTAS'),('hosas','HOSAS')),new=True),
    Control('bind-throttle-axis','axis-binding','Binding','Physical axis that drives throttle. Select to rebind, then move the axis.'),
    Control('throttle-inverted','bool','Invert','Reverse the throttle axis direction.',False),
    Control('throttle-idle-plateau','float','Idle zone','Lever travel at the bottom that stays at idle.',.05,0.,.3,visible=NATIVE_HOTAS),
    Control('throttle-saturation','float','Full-thrust saturation','Share of travel above idle that reaches full thrust.',1.,.05,1.,visible=NATIVE_HOTAS),
    Control('cruise-detent-enabled','bool','Cruise detent','Hold a steady speed while the lever sits in its detent.',False,visible=NATIVE_HOTAS,new=True),
    Control('throttle-detent-center','float','Detent position','Lever position of the cruise detent.',.6,.1,.95,visible=NATIVE_HOTAS+(('cruise-detent-enabled',True),)),
    Control('throttle-detent-width','float','Detent width','Travel either side of the detent that holds cruise speed.',.02,.005,.1,.005,visible=NATIVE_HOTAS+(('cruise-detent-enabled',True),)),
    Control('hosas-stick-mode','choice','Stick behaviour','Direct: centre is stop, push for thrust, pull to brake. Rate: push to change speed; it holds when you let go.','direct',choices=(('direct','Direct'),('rate','Rate')),visible=NATIVE_HOSAS,new=True),
    Control('throttle-deadzone','float','Centre deadzone','Stick travel around centre that does nothing.',.05,0.,.5,visible=HOSAS_ONLY),
    Control('hosas-saturation','float','Saturation','Deflection that reaches full signed thrust under Sultan; full thrust or brake in native Direct mode.',.95,.05,1.,visible=HOSAS_ONLY,new=True),
    Control('hosas-reverse','choice','Pull back',"Game's Brake: pulling back presses the game's own Brake, which slows the ship and can reverse it a little. "
            'Reverse thrust: pulling back flies the ship backwards, up to the reverse speed limit at full pull; centring the stick brings it to a stop.',
            'brake',choices=(('brake',"Game's Brake"),('thrust','Reverse thrust')),visible=NATIVE_HOSAS+(('hosas-stick-mode','direct'),),new=True),
    Control('hosas-brake-authority','float','Brake strength','Pulling back past the deadzone presses the game\'s own Brake (on or off, not analog). 0 turns the brake off.',1.,0.,1.,visible=NATIVE_HOSAS+(('hosas-stick-mode','direct'),('hosas-reverse','brake')),new=True),
    Control('hosas-reverse-speed','float','Reverse speed limit','Backward speed at full pull. The game has no reverse limit of its own.',50.,10.,150.,5.,'speed',visible=NATIVE_HOSAS+(('hosas-stick-mode','direct'),('hosas-reverse','thrust')),new=True),
    Control('rate-throttle-ramp','float','Ramp rate','Speed setting change per second at full deflection.',1.,.1,3.,.05,'per-second',visible=NATIVE_HOSAS+(('hosas-stick-mode','rate'),)),
    Control('rate-throttle-decay','float','Return to idle','Speed setting lost per second while centred. 0 holds speed.',0.,0.,1.,.05,'per-second',visible=NATIVE_HOSAS+(('hosas-stick-mode','rate'),)),
    Control('lever-controls','choice','Lever controls','Speed holds a forward speed along the nose, without braking lateral drift. Thrust commands acceleration. Coast disables either controller.','speed',choices=(('speed','Speed'),('thrust','Thrust')),visible=HOTAS_ONLY+SULTAN_ONLY,new=True),
    Control('lever-reverse-mode','choice','Reverse zone','Full gives full retro demand throughout the zone. Proportional increases smoothly towards the bottom. Off removes reverse from the lever: its travel joins the parking zone above, or coast if that is off too.','full',choices=(('full','Full'),('proportional','Proportional'),('off','Off')),visible=HOTAS_ONLY+SULTAN_ONLY,new=True),
    Control('lever-parking-enabled','bool','Parking zone','Brake to a stop and hold position while the lever sits in the parking zone, like the Parking brake button. Off joins this range to coast.',True,visible=HOTAS_ONLY+SULTAN_ONLY,new=True),
    *[Control('lever-'+key,'float',label,'Lever position of this zone boundary. Boundaries stay ordered.',value,.005 if key=='reverse-end' else 0.,.995 if key=='boost-start' else 1.,.005,visible=HOTAS_ONLY+SULTAN_ONLY+LEVER_ZONE_ON.get(key,()),new=True) for key,label,value in (
        ('reverse-end','Reverse ends',.10),('parking-end','Parking ends',.18),('coast-end','Coast ends',.22),
        ('cruise-start','Cruise starts',.52),('cruise-end','Cruise ends',.58),('full-start','Full starts',.85),('boost-start','Boost starts',.90))],
    Control('lever-cruise-enabled','bool','Cruise zone','Hold the cruise level in the cruise zone. Off joins this range to the forward ramp.',True,visible=HOTAS_ONLY+SULTAN_ONLY,new=True),
    Control('lever-cruise-level','float','Cruise level','Forward demand while in the cruise zone, as a fraction of the speed cap or full thrust.',.5,0.,1.,.01,visible=HOTAS_ONLY+SULTAN_ONLY+(('lever-cruise-enabled',True),),new=True),
    Control('button-output','choice','Button output',"How the game-control rows (Combat, Ship, Quick menu) reach the game. Game actions: the button presses the game's own action, whatever keys you use in the game's settings, and without Keyboard & mouse output on. Simulated keyboard & mouse: the button sends the row's default key. Without game actions (for example right after a game update) the rows send keys.",'direct',choices=(('direct','Game actions (direct)'),('keys','Simulated keyboard & mouse')),new=True),
    Control('keyboard-flight-enabled','bool','Keyboard flight (experimental)',"Experimental. Fly with the keyboard: the keys below drive Absolute Flight's flight models and press the game's actions, with the mouse steering. Move the game's own ship keys out of the way first (Move the game's ship keys, then the game's Apply). They are moved, not removed: they stay on the right as a fallback that still works with the mod off or faulted, and the game's prompts show them. Reset to Default in the game's Controls puts them back. Needs Button output: game actions.",False,new=True),
    # T109 (user 2026-10-26): on by default; with it off, bound key buttons did nothing for the first Discord tester.
    Control('keyboard-minor-warning','bool','Warn about minor overlaps',"Show a short cockpit notice when a keyboard flight key is also one of the game's keys for something that doesn't move the ship (for example the quick menu's left and right on Q and E). Keyboard flight keeps working either way; overlaps on thrust, brake, roll, boost, pulse, landing, exit or combat follow always pause it.",True,new=True),
    Control('key-output-enabled','bool','Keyboard & mouse output','Send bound keyboard keys and mouse buttons to NMS (D20). Keys go out only while NMS has focus and are always released.',True,new=True),
    Control('cursor-stick-enabled','bool','Stick moves cursor','While a dialog or menu is open, pitch and yaw move the mouse cursor; bind left click (Fire) to select. Needs Keyboard & mouse output. Never active in flight.',True,new=True),
    Control('cursor-speed','float','Cursor speed','Cursor speed at full stick deflection. Small deflections move much slower, for fine aiming.',1400.,200.,4000.,50.,'pixels',visible=(('cursor-stick-enabled',True),),new=True),
    Control('cursor-invert-y','bool','Invert cursor vertical','Reverse the cursor direction for pitch, without changing flight.',False,visible=(('cursor-stick-enabled',True),),new=True),
    Control('parking-brake-mode','choice','Parking brake mode',"Latched: press the Parking brake button once to stop the ship and hold it there, press again to release. Hold to brake: the brake works only while you hold the button. A latched brake ignores thrust and strafe until you release it. A held brake lets a little through (Held brake override on Flight Tuning), so the ship can creep against it. Boost is off while it brakes.",'hold',choices=(('toggle','Latched'),('hold','Hold to brake')),new=True),
    Control('eject-hold-time','float','Eject hold time','How long the Eject button must be held before you leave the ship. The HUD counts down while you hold it.',3.,1.,10.,.5,'seconds',new=True),
    Control('lever-boost-enabled','bool','Boost zone','Request Sultan boost above the boost boundary. Enable boost for the flown class in Flight Tuning; boost adds acceleration while leaving the speed cap unchanged.',False,visible=HOTAS_ONLY+SULTAN_ONLY,new=True),
)

# Head tracking (OpenTrack FreeTrack -> cockpit camera, mod/head_tracking.py). Smoothing runs per
# rendered frame in the camera hook (live 2026-10-16: the unsmoothed path juddered).
HEAD_CONTROLS=(
    Control('head-tracking-enabled','bool','Head tracking','Turn the cockpit camera with your head through OpenTrack (FreeTrack 2.0 Enhanced output), for example with a Tobii tracker. First-person cockpit only; the camera is native in third person, photo mode, the galaxy map and menus.',False,new=True),
    *[c for axis,limit in (('yaw',90),('pitch',45),('roll',20)) for c in (
        Control(f'head-{axis}-scale','float',f'{axis.title()} scale',f'Camera {axis} per degree of head {axis}. 0 turns this axis off. The camera stops at {limit} degrees either way.',1.,0.,3.,.05,'multiplier',new=True),
        Control(f'head-{axis}-inverted','bool',f'Invert {axis}',f'Reverse the camera {axis} direction.',False,new=True))],
    Control('head-deadzone','float','Deadzone','Head movement around centre, in degrees on each axis, that leaves the camera still.',0.,0.,10.,.5,'degrees',new=True),
    Control('head-smoothing','float','Smoothing','Smooths the camera every frame. Strong when your head is nearly still (removes jitter), light when you turn quickly (keeps it responsive). 0 turns it off.',.5,0.,1.,.05,new=True),
)
CONTROLS+=HEAD_CONTROLS

# T88 planet settings shared by every class (Flight Tuning > PLANETS). Density knots: docs/PLANETARY-FLIGHT.md 5.1a.
AIR_CONTROLS=(
    Control('air-gravity','float','Planet gravity','Pull toward the planet near its surface. It weakens with distance as the game gravity does. 0 turns gravity off.',20.,0.,60.,1.,'acceleration',visible=AIR_ONLY,new=True),
    Control('air-gravity-compensation','choice','Gravity compensation','While thrusting: the engines hold altitude while you thrust or strafe, paid from thrust; with the lever in coast you glide on the wings, or drop in a ship without them. Always: the engines hold altitude even when coasting. Off (default): gravity acts in full; hold altitude with thrust or the lift trim buttons (Buttons page). The parking brake always holds position.','off',choices=(('thrusting','While thrusting'),('always','Always'),('off','Off')),visible=AIR_ONLY,new=True),
    Control('air-thick-top','float','Thick air up to','Altitude above sea level where the air starts to thin. Below it, drag and engine loss are at full strength.',500.,0.,5000.,100.,'distance',visible=AIR_ONLY,new=True),
    Control('air-auto-level','bool','Auto-level near planets',"On: the game levels the ship, as in native planet flight: it rolls upright when the roll stick is centred, and over water near the surface it stops bank and pitch at 45 degrees. Off: Sultan holds your bank, so you can bank, centre the stick and pull through the turn, at any angle.",False,visible=AIR_ONLY,new=True),
    Control('air-ground-push','bool','Terrain push',"On: the game's own ground avoidance pushes the ship up when the terrain comes close, as in native planet flight. It kicks the ship upward where the ground rises suddenly. Off: nothing holds you off the ground; fly low at your own risk (with Crash damage on, hitting the terrain costs hull). The gear-down hover and the sea are unaffected.",False,visible=AIR_ONLY,new=True),
    Control('air-top','float','Atmosphere top','Altitude above sea level where the air ends. Drag and engine loss fade smoothly to nothing between the thick air and here. Planet gravity ends here too, easing out over the top quarter (up to 2000 u), on planets with or without air: think of it as reaching orbit.',3500.,1000.,30000.,500.,'distance',visible=AIR_ONLY,new=True),
)
CONTROLS+=AIR_CONTROLS

# Gyurmak's Wind Turbulence (ported from gyurmak/TURBULENCE-X v3.9): Sultan Atmosphere Flight only, default off.
TURB_ON=AIR_ONLY+(('turbulence-enabled',True),)
TURBULENCE_CONTROLS=(
    Control('turbulence-enabled','bool','Wind turbulence',"Gyurmak's TURBULENCE-X atmospheric and storm turbulence model. Adds smooth anti-drift disturbances and storm gusts to roll, pitch and yaw while flying in an atmosphere, fading out with air density toward orbit. Off by default.",False,visible=AIR_ONLY,new=True),
    Control('turbulence-storms-only','bool','Storms only','On: quiet in calm air; turbulence kicks in during storm warnings, transitions and active storms. Off: light baseline air movement in calm weather that builds during storms.',False,visible=TURB_ON,new=True),
    Control('turbulence-test-storm','bool','Test storm','Force active storm intensity in any atmosphere so you can test and tune storm gusts without waiting for a real storm. Turn off for live planet weather.',False,visible=TURB_ON,new=True),
    Control('turbulence-strength','float','Overall strength','Master scale over roll, pitch, yaw and storm gusts. 100 % keeps the original TURBULENCE-X feel.',1.,0.,2.,.05,'percent',visible=TURB_ON,new=True),
    Control('turbulence-roll','float','Roll amplitude','Base roll disturbance share before overall strength and storm scaling.',.16,0.,.30,.01,'percent',visible=TURB_ON,new=True),
    Control('turbulence-pitch','float','Pitch amplitude','Base pitch disturbance share before overall strength and storm scaling.',.08,0.,.20,.01,'percent',visible=TURB_ON,new=True),
    Control('turbulence-yaw','float','Yaw amplitude','Base yaw disturbance share before overall strength and storm scaling.',.05,0.,.15,.01,'percent',visible=TURB_ON,new=True),
    Control('turbulence-storm-multiplier','float','Storm intensity boost','Extra smooth turbulence added at full storm intensity (120 % means 2.2x baseline in a full storm).',1.20,0.,3.,.10,'percent',visible=TURB_ON,new=True),
    Control('turbulence-storm-roll-gust','float','Storm roll gusts','Fast irregular roll gust multiplier during storm warnings and active storms.',1.55,0.,3.,.05,'multiplier',visible=TURB_ON,new=True),
    Control('turbulence-storm-pitch-gust','float','Storm pitch gusts','Fast irregular pitch gust multiplier during storm warnings and active storms.',1.65,0.,3.,.05,'multiplier',visible=TURB_ON,new=True),
    Control('turbulence-storm-yaw-gust','float','Storm yaw gusts','Fast irregular yaw gust multiplier during storm warnings and active storms.',1.80,0.,3.,.05,'multiplier',visible=TURB_ON,new=True),
    Control('turbulence-storm-ramp','float','Storm ramp time','Seconds for turbulence to ramp in when a storm starts or ramps down as it clears.',22.,1.5,45.,.5,'seconds',visible=TURB_ON,new=True),
)
CONTROLS+=TURBULENCE_CONTROLS

# T101 manual landing (Atmosphere Flight page, docs/MANUAL-LANDING.md). Stage 1: the gear and hover mode.
LANDING_CONTROLS=(
    Control('landing-manual','bool','Manual landing',"On: the Landing gear button puts the ship in hover mode, so you can fly it down to the ground yourself: low speed cap, gravity held, no boost, and the game no longer pushes you up off the ground. Gear up flies as before. Off: the game keeps you off the ground and lands for you, as before.",True,visible=AIR_ONLY+LANDING_ON,new=True),
    Control('landing-touchdown-height','float','Touchdown height',"With the gear down, once the ship is this close to the ground, nearly stopped, roughly level and not climbing for half a second, the mod presses the game's Land for you and the game finishes the landing. No push into the ground is needed: ease down onto it. It is the game's height of the ship above the ground, so a landed ship reads its gear height, not 0 (about 2 on a Fighter).",5.,1.,30.,.5,'distance',visible=AIR_ONLY+LANDING_ON+(('landing-manual',True),),new=True),
    Control('landing-vertical-rate','float','Hover climb and sink rate',"With the gear down the vertical stick sets how fast you climb or sink, and centred holds your height. Full stick is this rate; close to the ground the sink is eased down to 1.5 u/s so the ship settles onto its gear.",10.,2.,40.,1.,'speed',visible=AIR_ONLY+LANDING_ON+(('landing-manual',True),),new=True),
    Control('landing-hover-cap','float','Hover speed cap','Top speed with the gear down. Lowering the gear faster than this slows you down to it over about two seconds.',40.,10.,120.,5.,'speed',visible=AIR_ONLY+LANDING_ON+(('landing-manual',True),),new=True),
)
CONTROLS+=LANDING_CONTROLS

# Ship Damage page (user 2026-10-19: damage has its own page). T93 ditch at sea; T94 crash damage joins here.
DAMAGE_CONTROLS=(
    Control('air-ditch','bool','Ditch at sea',"On: the sea is a real surface. The game's push that keeps ships off the water is off over the sea, so a gentle touch floats and bobs, and hitting the water too fast or too steeply wipes you out: you black out, the thrusters flood and the ship sinks while the hull fails under the pressure. Relight them in the emergency purge before the hull gives out: the ship computer counts each thruster in, and you bring its thrust up into the HUD band as the ignition window opens, then hold it there (mains, then launch; all six thrusters with a full purge). The relight blasts you out of the water. A miss costs hull and time, and the longer the purge runs, the faster the hull fails. Off: the game keeps you above the water, as before.",True,visible=AIR_ONLY,new=True),
    Control('air-ditch-speed','float','Ditch speed','Touching the water faster than this, in any direction, wipes you out.',120.,20.,600.,10.,'speed',visible=AIR_ONLY+(('air-ditch',True),),new=True),
    Control('air-ditch-sink-rate','float','Ditch sink rate','Touching the water while descending faster than this wipes you out, even below the ditch speed.',30.,5.,200.,5.,'speed',visible=AIR_ONLY+(('air-ditch',True),),new=True),
    Control('air-sink-speed','float','Sink speed','How fast a ditched ship sinks toward the sea floor.',10.,2.,40.,1.,'speed',visible=AIR_ONLY+(('air-ditch',True),),new=True),
    Control('air-purge-style','choice','Purge style',"How the emergency purge after a ditch plays. Telemetry: a readout of each thruster's required level; hold the throttle at idle through the countdown, bring it up into the band as the ignition window opens, then hold the band. Gates: a side view where throttle forward sets your speed and strafe up lifts against the water's pull; fly through the gates and keep off the sea floor. With keyboard flight, choose Gates: Telemetry asks you to hold the throttle inside a band, which on/off keys can't do.",'telemetry',choices=(('telemetry','Telemetry'),('gates','Gates')),visible=AIR_ONLY+(('air-ditch',True),),new=True),
    Control('air-purge-length','choice','Purge length',"Telemetry purge only. Short: purge the main thrusters, then the launch thrusters. Full: every translational thruster in turn: mains, retro, up, down, starboard and port. A full purge takes about twice as long under the same water pressure.",'short',choices=(('short','Short (mains, launch)'),('full','Full (all six)')),visible=AIR_ONLY+(('air-ditch',True),('air-purge-style','telemetry')),new=True),
    Control('air-purge-difficulty','choice','Thruster purge','How hard the emergency purge after a ditch is: how wide the band is to hold (Telemetry) or how wide the gate openings are (Gates). Leaving the band or hitting a gate costs hull.','normal',choices=(('easy','Easy (wide)'),('normal','Normal'),('hard','Hard (narrow)')),visible=AIR_ONLY+(('air-ditch',True),),new=True),
    Control('crash-damage','bool','Crash damage','On: terrain and planet-object hits scale with impact speed into the surface instead of dealing flat damage. Above the safe speed, hits go straight to the hull, the launch-thruster break chance rises with speed, and a crash never kills: a disabling hit blacks you out, ejects you and leaves the ship essentials damaged until repaired. Off: native collision damage.',True,visible=SULTAN_ONLY,new=True),
    Control('crash-safe-speed','float','Safe impact speed','Below this impact speed into the surface, scrapes stay native and shields absorb them. Above it, the hit goes straight to the hull.',25.,5.,150.,5.,'speed',visible=SULTAN_ONLY+(('crash-damage',True),),new=True),
    Control('crash-damage-per-us','float','Hull damage per u/s','Extra damage added to the native hit (10 terrain, 30 object) for each u/s above the safe impact speed, before the game difficulty multiplier.',4.,.5,20.,.5,'number',visible=SULTAN_ONLY+(('crash-damage',True),),new=True),
    Control('crash-glancing','float','Glancing speed share','How much sideways sliding speed along the surface counts toward the impact speed, on top of speed straight into the surface.',.10,0.,.50,.05,'percent',visible=SULTAN_ONLY+(('crash-damage',True),),new=True),
    Control('crash-break-speed','float','Launcher break speed','Impact speed where the chance to break the launch thrusters reaches 100% (rises from the native 10% at the safe speed).',60.,20.,300.,5.,'speed',visible=SULTAN_ONLY+(('crash-damage',True),),new=True),
    Control('crash-disable-speed','float','Disabling speed','Impact speed that triggers a disabling crash: blackout, eject and damaged essentials (launch thruster, pulse engine, shield). Any hit that would empty the hull is also disabling.',60.,20.,300.,5.,'speed',visible=SULTAN_ONLY+(('crash-damage',True),),new=True),
    Control('alarm-sounds','choice','Alarm sounds',"What you hear when the ship is in trouble (a ditch at sea, a crash): the ship computer voice, the critical-damage siren, thruster ignition and the engines dying and relighting. In a ditch the computer talks you through the thruster purge, counting each stage in (3, 2, 1); in a crash it uses the game's own lines. Alarms only keeps the sounds without the voice.",'voice',choices=(('voice','Voice and alarms'),('alarms','Alarms only'),('off','Off')),visible=SULTAN_ONLY,new=True),
    Control('alarm-voice-volume','float','Voice volume','Loudness of the ship computer lines in a ditch (the purge countdown). They play outside the game mix, so the game volume sliders do not reach them.',.7,0.,1.,.05,visible=SULTAN_ONLY+(('alarm-sounds','voice'),),new=True),
    Control('alarm-lights','bool','Red alarm lights','The cockpit alarm lamps pulse red while the ship is in trouble, faster as the hull fails, slowly once it is wrecked. Off: the game keeps its own alarm lights.',True,visible=SULTAN_ONLY,new=True),
)
CONTROLS+=DAMAGE_CONTROLS

# Visuals page (user 2026-10-23): how the game looks, for every flight model.
VISUAL_CONTROLS=(
    Control('black-space','bool','Black space',"Space is black: the space colours, nebula clouds and space haze are turned off. Stars, suns and planets stay as they are, and ships stay lit. If some colour stays when you switch this on, warp to another system to see the rest. Off: the game's colourful space (fully back after a warp).",False,new=True),
    # T107 terrain look-ahead (user 2026-10-24/25): rocks and trees ahead of the ship appear sooner.
    Control('terrain-lookahead','bool','Terrain look-ahead',"Rocks, trees and the ground ahead of the ship appear sooner when you fly fast and low: the game builds them ahead of you in the direction you fly, builds faster and fades them in quicker. Costs some CPU time. Off: the game's own behaviour.",False,new=True),
    Control('terrain-lead','float','Look ahead','Seconds of flight ahead of the ship that rocks, trees and terrain are built around, up to about 64 m so the ground around the ship keeps its rocks.',1.,0.,2.,.25,'seconds',visible=(('terrain-lookahead',True),),new=True),
    Control('terrain-build-speed','float','Build speed','How much terrain, rocks and trees the game builds each frame, times its own amount. Higher fills in the ground ahead faster and costs CPU time.',2.,1.,4.,.5,'multiplier',visible=(('terrain-lookahead',True),),new=True),
    Control('terrain-fade','float','Fade-in','Longest time a new plant, tree or rock takes to fade in. The game uses up to 2.25 s. Shorter makes a new hazard solid sooner, so it pops in instead of fading.',.5,0.,2.25,.25,'seconds',visible=(('terrain-lookahead',True),),new=True),
)
CONTROLS+=VISUAL_CONTROLS

# Exocraft page (user 2026-10-28): driving stays the game's; these axes and buttons answer the game's own exocraft
# actions while you drive (tools/native_analog_actions.py), with their own bindings apart from flight.
EXO_ON=(('exo-enabled',True),)
EXO_LOOK=(('exo-look-x','Camera pan left / right'),('exo-look-y','Camera pan up / down'))
EXO_CONTROLS=(
    Control('exo-enabled','bool','Exocraft controls',"Drive exocraft with the axes and buttons on this page, through the game's own exocraft controls: steering, throttle and braking feel as they do on a gamepad. Works only while you drive, so they can share devices and buttons with your flight bindings. The keyboard keeps working. Off: the game's own input.",False,new=True),
    *[replace(c,visible=EXO_ON,new=True) for c in _axis_controls('exo-steer','Steering')],
    Control('bind-exo-throttle-axis','axis-binding','Binding','Physical axis that drives the exocraft forward: a throttle lever, a gas pedal or a stick axis. Select to rebind, then press the pedal or push the lever from idle toward full: Invert is set from the way it moves.',visible=EXO_ON,new=True),
    Control('exo-throttle-style','choice','Throttle style','Lever or pedal: one end is idle, the other full throttle. Centre stop: the centre is stop, forward drives and back brakes and reverses, for a centred stick axis or two toe brakes that share one axis.','lever',choices=(('lever','Lever or pedal'),('split','Centre stop')),visible=EXO_ON,new=True),
    Control('exo-throttle-inverted','bool','Invert','Reverse the direction of the throttle axis.',False,visible=EXO_ON,new=True),
    Control('exo-throttle-deadzone','float','Deadzone','Travel at idle (or around the centre) that produces no throttle.',.03,0.,.5,visible=EXO_ON,new=True),
    Control('bind-exo-brake-axis','axis-binding','Binding','Physical axis that brakes and, once stopped, reverses: a brake pedal or a second lever. Optional with the Centre stop throttle. Select to rebind, then press the pedal or push the lever from rest: Invert is set from the way it moves.',visible=EXO_ON,new=True),
    Control('exo-brake-inverted','bool','Invert','Reverse the direction of the brake axis.',False,visible=EXO_ON,new=True),
    Control('exo-brake-deadzone','float','Deadzone','Brake travel at rest that produces no braking.',.03,0.,.5,visible=EXO_ON,new=True),
    # Camera pan (user 2026-10-28): the game's own CameraLookX/Y while you drive, as a gamepad's right stick.
    *[replace(c,visible=EXO_ON,new=True) for channel,title in EXO_LOOK for c in _axis_controls(channel,title)],
)
CONTROLS+=EXO_CONTROLS

# Active-class tuning rows are views into profiles, never a second persisted source of truth.
PROFILE_CONTROLS=(
    Control('tuning-acceleration-scale','float','Acceleration scale','Multiplier on the ship effective native ThrustForce, including its class-tier (C/B/A/S) bonus.',1.,.05,3.,.05,'multiplier',new=True),
    *[Control('tuning-'+key,'float',label,'Directional authority as a fraction of forward native authority.',value,.05,2.,.05,'multiplier',new=True) for key,label,value in (
        ('forward-ratio','Forward authority',1.),('retro-ratio','Retro authority',.6),('lateral-ratio','Lateral authority',.4),('up-ratio','Up authority',.5),('down-ratio','Down authority',.4))],
    Control('tuning-speed-cap','float','Speed cap','Total speed cap. Outward thrust is removed at the cap. Optional acceleration fade eases the approach, and overspeed bleed returns excess speed to this cap.',1200.,10.,2000.,10.,'speed',new=True),
    Control('tuning-speed-cap-multiplier','float','Class speed multiplier','Class multiplier on the speed cap.',1.,.1,2.,.05,'multiplier',new=True),
    Control('tuning-speed-hold-gain','float','Lever speed response','Forward acceleration per unit of speed error in lever Speed mode.',1.,.1,10.,.1,'per-second',new=True),
    Control('tuning-accel-fade-exponent','float','Acceleration fade','Ease outward acceleration as total speed approaches the cap. 0 turns this off; 2 fades gradually, while 4 or more keeps thrust strong until nearer the cap. Steering thrust is unchanged.',0.,0.,10.,.25,'number',new=True),
    Control('tuning-brake-floor','float','Brake floor','Minimum share of inward thrust at high speed. 100% keeps braking unchanged; lower values ease braking above one quarter of the cap. Parking brake is unchanged.',1.,0.,1.,.05,new=True),
    Control('tuning-momentum','float','Momentum','How much slowing down and turning inherit the cost of building your speed. At 100%, braking mirrors the acceleration fade (so a flip-and-burn reversal takes twice the build-up) and sideways thrust is capped at the average acceleration it took to reach your speed (no stacking strafe and nose-across burns at speed). Low speed keeps full agility. 0 turns it off.',0.,0.,1.,.05,new=True),
    Control('tuning-overspeed-bleed-time','float','Overspeed bleed time','Automatically ease speed above the cap back towards it, while steering and retro remain available. 0 turns this off; after about three times this interval most excess speed is gone.',0.,0.,30.,.25,'seconds',new=True),
    Control('tuning-boost-enabled','bool','Sultan boost','Enable the bound Sultan boost button and the optional lever boost zone for this class. Boost multiplies acceleration, keeps the same speed cap, and locks out when overheated.',False,new=True),  # off in neutral_profile(); every class profile turns it on (_SHARED, T109)
    Control('tuning-boost-source','choice','Boost multiplier source','Use the ship effective native boost-to-thrust ratio, including upgrades, or a fixed multiplier. Only Sultan acceleration is boosted.','native',choices=(('native','Native class ratio'),('fixed','Fixed override')),visible=(('tuning-boost-enabled',True),),new=True),
    Control('tuning-boost-multiplier','float','Boost multiplier','Fixed acceleration multiplier while Sultan boost is active.',2.,1.,10.,.1,'multiplier',visible=(('tuning-boost-enabled',True),('tuning-boost-source','fixed')),new=True),
    Control('tuning-boost-heat-time','float','Time to overheat','Seconds of continuous Sultan boost from cold to overheat. Overheating locks out boost until the relight level is reached.',4.,.1,30.,.1,'seconds',visible=(('tuning-boost-enabled',True),),new=True),
    Control('tuning-boost-cool-time','float','Cooling time','Seconds to cool from full heat to cold after a short delay without boost.',6.,.1,60.,.1,'seconds',visible=(('tuning-boost-enabled',True),),new=True),
    Control('tuning-boost-cold-strength','float','Cold boost strength','Share of the boost multiplier you get from cold. Boost grows stronger as it heats, reaching full strength at the hot zone. 100% is flat boost at any heat.',.4,0.,1.,.05,visible=(('tuning-boost-enabled',True),),new=True),
    Control('tuning-boost-hot-zone','float','Hot zone starts','Heat where boost reaches full strength. Keep heat between here and overheat for the strongest boost.',.7,.1,.95,.05,visible=(('tuning-boost-enabled',True),),new=True),
    Control('tuning-boost-relight-level','float','Boost relight heat','Heat level that releases the overheat lockout. A held boost button can start boosting again once heat falls to this level.',.3,0.,.95,.05,visible=(('tuning-boost-enabled',True),),new=True),
    Control('tuning-brake-strength','float','Brake strength','Fraction of directional authority available to the parking brake.',1.,.05,1.,.05,new=True),
    Control('tuning-brake-override','float','Held brake override',"How much of your thrust and strafe pushes through the parking brake while you hold its button (Hold to brake). The brake keeps pulling, so the ship creeps and stops when you let go. 0% holds fully. A latched brake and the lever's parking zone always hold fully.",.1,0.,.5,.05,new=True),
    Control('tuning-settle-time','float','Settle time','Parking brake response time near zero speed.',1.,.1,5.,.1,'seconds',new=True),
    Control('tuning-hold-threshold','float','Hold threshold','Near-zero speed used by the parking brake hold state.',.1,.001,5.,.01,'speed',new=True),
    Control('tuning-jerk-limit','float','Jerk limit','Maximum acceleration change per second. Zero disables smoothing.',0.,0.,5000.,25.,'jerk',new=True),
    Control('tuning-additive-pitch-yaw','bool','Additive pitch/yaw','Give Fighter pitch and yaw their full independent authority together. Centre both axes after enabling. Other ship classes keep native handling. Native torque limits and Auto-bank on yaw still apply.',False,new=True),
    *[Control('tuning-'+axis+'-rate','float',axis.title()+' rate',f'Multiplier on this class top {axis} rate. 1.0 is native. Centre the stick after changing. Native torque limits still apply.',1.,.5,2.,.05,'multiplier',new=True) for axis in ('pitch','yaw','roll')],
    Control('tuning-turn-response','float','Turn response','How quickly pitch, yaw and roll reach their rate and settle: a multiplier on the class engine TurnStrength and RollForce. 1.0 is native. Native torque limits still apply.',1.,.5,2.,.05,'multiplier',new=True),
    # T118: the rotation seam yields to native in space combat unless this is on (the game also swaps in its combat engine).
    Control('tuning-rotation-in-combat','bool','Rotation in combat',"Keep this class's rotation rates, turn response and Fighter additive pitch/yaw while an enemy is engaged. Off, the game's own rotation takes over for the fight. Turn response stays relative to the game's combat engine.",False,new=True),
    Control('tuning-auto-bank-on-yaw','bool','Auto-bank on yaw','Allow the native RudderToRoll assist to bank the ship during yaw.',False,new=True),
    # T88 air style per class (planetary_flight.AirStyle).
    Control('tuning-air-terminal-speed','float','Terminal speed in thick air','Top speed at full forward thrust in thick air. Thinner air higher up lets the ship go faster.',400.,50.,1500.,10.,'speed',visible=AIR_ONLY,new=True),
    Control('tuning-air-engine-loss','float','Engine loss in thick air','Share of thrust the engines lose in thick air. It comes back as the air thins.',.2,0.,.8,.05,visible=AIR_ONLY,new=True),
    Control('tuning-air-lift','float','Lift','How quickly the air turns your velocity toward the nose in thick air, so bank-and-pull turns carve like a jet. Fades below 150 u/s and as you slide sideways. 0 turns it off.',0.,0.,4.,.1,'per-second',visible=AIR_ONLY,new=True),
    Control('tuning-air-side-drag','float','Side drag','Drag on sideways and vertical motion, as a multiple of nose-on drag. Above 1 the hull slices forward and resists sliding.',1.,.5,8.,.25,'multiplier',visible=AIR_ONLY,new=True),
    Control('tuning-air-nose-authority','float','Nose authority at speed','Share of the pitch and yaw rate left at terminal speed in thick air. It falls as air pressure builds with speed, so a blocky hull is hard to point fast and turns freely when slow or high up. 1.0 is off. Roll is unchanged.',1.,.25,1.,.05,'multiplier',visible=AIR_ONLY,new=True),
    Control('tuning-air-induced-drag','float','Turn drag','Speed the air takes for lift: a plain roll is free, a hard pull in the bank bleeds speed, and the harder you pull the more you lose. 0 turns it off.',0.,0.,2.,.05,'multiplier',visible=AIR_ONLY,new=True),
    Control('tuning-air-slip-authority','float','Nose authority in a slide','Share of pitch and yaw rate left when strafing or yawing puts the nose well off the flight path at speed. Thrust forward along the nose to get it back. 100% turns it off.',1.,.25,1.,.05,visible=AIR_ONLY,new=True),
    Control('tuning-air-damping','float','Air damping','How much of the air drag already acts at low speed. Higher feels held by the air from the first u/s; lower feels free until near top speed. Top speed stays at the terminal speed either way.',0.,0.,1.,.05,visible=AIR_ONLY,new=True),
    Control('tuning-air-boost','float','Boost in thick air','Share of the boost you keep in thick air. It comes back as the air thins, so boost pays off most up high.',1.,0.,1.,.05,visible=AIR_ONLY,new=True),
    Control('tuning-air-buffet','float','Buffet','How hard the nose shakes when you hold it well off the flight path in fast, thick air, so a bad angle is work to hold. 0 turns it off.',0.,0.,1.,.05,'per-second',visible=AIR_ONLY,new=True),
    Control('tuning-air-overspeed-penalty','float','Overspeed penalty','Above the terminal speed (boosting or diving), how much harder the air makes turning: stiffer nose, stronger pull and buffet, more speed bled in a pull. 0 turns it off.',0.,0.,3.,.1,'multiplier',visible=AIR_ONLY,new=True),
    Control('tuning-air-wing-support','float','Wing support','How much of the ship’s weight the wings carry when you coast: full at half the terminal speed and above, less as you slow. Lets you glide and trade height for speed. 0: no wings, the ship drops without thrust.',0.,0.,2.,.05,'multiplier',visible=AIR_ONLY,new=True),
    Control('tuning-air-glide-ratio','float','Glide ratio','With the power off, how far the ship glides for each unit of height it loses (4 = 4:1). The air drag along the nose eases as you cut forward thrust and comes back as you add it, so full thrust still tops out at the terminal speed. Needs Wing support. 0 turns gliding off: full drag at any power.',0.,0.,10.,.25,'number',visible=AIR_ONLY,new=True),
    Control('tuning-air-weathervane','float','Weathervane','How hard the air swings the nose back onto the flight path in a slide, as a sway. 0 turns it off.',0.,0.,5.,.1,'per-second',visible=AIR_ONLY,new=True),
    Control('tuning-air-sway-damping','float','Sway damping','How quickly the weathervane sway settles. Low values wallow back and forth; high values snap straight.',.5,.05,1.,.05,visible=AIR_ONLY,new=True),
    Control('tuning-air-omni','float','All-direction aero','How much of the lift and wing support also works when you slide sideways or backward. At 100% a strafe keeps its slide and still lifts and glides; at 0% only flight along the nose does.',0.,0.,1.,.05,visible=AIR_ONLY,new=True),
    Control('tuning-air-mav-lift','float','MAV lift',"Lift of the manoeuvring thrusters in thick air, in ship weights, whatever the engine tier: 1.25 only just lifts the ship, so you get up, point the nose and fire the mains. Strafe and down thrust scale with it. The ship's own MAVs return as the air thins. 0 turns it off.",0.,0.,3.,.05,'multiplier',visible=AIR_ONLY,new=True),
)
CONTROLS+=PROFILE_CONTROLS
PROFILE_KEYS={c.id:c.id[len('tuning-'):].replace('-','_') for c in PROFILE_CONTROLS}
ROTATION_STYLE_KEYS=('pitch_rate','yaw_rate','roll_rate','turn_response')
BY_ID={c.id:c for c in CONTROLS}
# (lower, upper): lower must stay MIN_GAP below upper, as the U3 boundaries do.
ORDERED_PAIRS=tuple((f'{ch}-deadzone',f'{ch}-saturation') for ch,_ in AXIS_CHANNELS+(('exo-steer','Steering'),)+EXO_LOOK)+(
    ('throttle-deadzone','hosas-saturation'),('throttle-idle-plateau','throttle-detent-center'))
LEVER_BOUNDARIES=('reverse-end','parking-end','coast-end','cruise-start','cruise-end','full-start','boost-start')
ZONE_PAIRS=tuple(('lever-'+a,'lever-'+b) for a,b in zip(LEVER_BOUNDARIES,LEVER_BOUNDARIES[1:]))
LEVER_IDS=tuple('lever-'+key for key in LEVER_BOUNDARIES)


# Sultan baselines (T89, restyled T90; docs/SHIP-CLASS-BASELINES.md). Each class is a flight style
# you feel at once, not a few percent: Fighter flies forward, rolls and pulls (little strafe, weak
# yaw); the specials fly in more dimensions (strafe and vertical at speed, flat yaw turns). Rotation
# rates multiply native top rates; turn response multiplies TurnStrength/RollForce (how fast the rate
# arrives). Native engine stats still set absolute strength: Fighter/Explorer/Exotic/Solar use the
# Light block (ThrustForce 80, TurnStrength 1.1), the rest start at 40 and 0.6/1.0, and the C/B/A/S
# roll adds to both. Corvette values are provisional: it flies native until T65 qualifies it.
_SHARED=dict(forward_ratio=.85,speed_cap=1100.,boost_enabled=True,boost_source='native',auto_bank_on_yaw=False)
SULTAN_BASELINES={
    # Fighter: point, roll, pull. Strongest forward punch, strafe only for fine aim, momentum keeps it
    # from sliding at speed. Fast roll and pitch, deliberately weak yaw.
    2:dict(acceleration_scale=1.,retro_ratio=.4,lateral_ratio=.2,up_ratio=.45,down_ratio=.25,speed_cap_multiplier=.9,
           accel_fade_exponent=3.25,brake_floor=1.,momentum=1.,overspeed_bleed_time=2.,jerk_limit=250.,settle_time=1.,
           boost_heat_time=6.,boost_cool_time=7.,boost_cold_strength=.5,
           pitch_rate=1.15,yaw_rate=.6,roll_rate=1.5,turn_response=1.,additive_pitch_yaw=True,
           # Air (T88): powerful mains that keep most thrust, low nose-on drag, a hull that carves. The user's
           # tuned air set from the 2026-10-19..21 Fighter flights, shipped as the default 2026-10-22: strong
           # lift, little engine loss, light damping; hard pulls bleed speed and the air snaps a slide back.
           air_terminal_speed=410.,air_engine_loss=.15,air_lift=2.4,air_side_drag=3.,air_damping=.05,air_boost=.45,
           air_induced_drag=.65,air_nose_authority=.65,air_slip_authority=.4,air_weathervane=2.9,air_sway_damping=.35,
           air_buffet=.25,air_overspeed_penalty=1.5,air_wing_support=1.,air_glide_ratio=2.75),
    # Exotic: drifter. Strafe as strong as forward and kept at speed; flat yaw turns, lazy roll.
    6:dict(acceleration_scale=.9,retro_ratio=.9,lateral_ratio=1.,up_ratio=.9,down_ratio=.8,speed_cap_multiplier=.85,
           accel_fade_exponent=3.5,brake_floor=1.,momentum=.25,overspeed_bleed_time=1.5,jerk_limit=300.,settle_time=.8,
           boost_heat_time=5.,boost_cool_time=6.,boost_cold_strength=.55,
           pitch_rate=1.,yaw_rate=1.4,roll_rate=.8,turn_response=1.3,
           # Air (T98, GUESS): slides and lifts in any direction. Drag alike on every axis, a slide keeps the
           # nose and the air barely fights it; strafing keeps lifting and gliding.
           air_terminal_speed=420.,air_engine_loss=.25,air_lift=.9,air_side_drag=1.,air_damping=.25,air_boost=.6,
           air_induced_drag=.15,air_slip_authority=.95,air_weathervane=.4,air_sway_damping=.8,
           air_overspeed_penalty=.8,air_wing_support=.9,air_glide_ratio=3.5,air_omni=.8),
    # Living: swimmer. Vertical is its strongest axis (lift and dive), smooth onset, everything flows.
    7:dict(acceleration_scale=1.05,retro_ratio=.8,lateral_ratio=.7,up_ratio=1.2,down_ratio=1.,speed_cap_multiplier=.8,
           accel_fade_exponent=3.,brake_floor=1.,momentum=.5,overspeed_bleed_time=2.,jerk_limit=150.,settle_time=1.,
           boost_heat_time=6.,boost_cool_time=4.5,boost_cold_strength=.6,
           pitch_rate=1.3,yaw_rate=1.15,roll_rate=1.2,turn_response=1.4,
           # Air (T98, GUESS): swims. Held by the air like water, glides long, a slide swings gently back.
           air_terminal_speed=400.,air_engine_loss=.25,air_lift=1.,air_side_drag=1.25,air_damping=.4,air_boost=.6,
           air_induced_drag=.2,air_slip_authority=.9,air_weathervane=.6,air_sway_damping=.5,
           air_overspeed_penalty=1.,air_wing_support=1.1,air_glide_ratio=4.5,air_omni=.6),
    # Solar: skirmisher. Closest special to the Fighter: some strafe at speed, long boost, even turns.
    8:dict(acceleration_scale=.9,retro_ratio=.7,lateral_ratio=.6,up_ratio=.6,down_ratio=.5,speed_cap_multiplier=.85,
           accel_fade_exponent=3.5,brake_floor=1.,momentum=.6,overspeed_bleed_time=2.,jerk_limit=225.,settle_time=1.,
           boost_heat_time=9.,boost_cool_time=8.,boost_cold_strength=.45,
           pitch_rate=1.05,yaw_rate=1.1,roll_rate=1.1,turn_response=1.1,
           # Air (T98, GUESS): the special nearest the Fighter. Carves, slides a little, and the sail glides furthest.
           air_terminal_speed=440.,air_engine_loss=.3,air_lift=1.1,air_side_drag=1.75,air_damping=.3,air_boost=.6,
           air_induced_drag=.25,air_slip_authority=.75,air_weathervane=1.,air_sway_damping=.65,air_buffet=.1,
           air_overspeed_penalty=1.2,air_wing_support=1.,air_glide_ratio=5.,air_omni=.4),
    # Interceptor: gunship. Full six-axis thrust at any speed, nose stays on target while it circles.
    9:dict(acceleration_scale=1.1,retro_ratio=1.1,lateral_ratio=1.1,up_ratio=1.1,down_ratio=1.,speed_cap_multiplier=.8,
           accel_fade_exponent=3.5,brake_floor=1.,momentum=.15,overspeed_bleed_time=1.5,jerk_limit=325.,settle_time=.8,
           boost_heat_time=5.,boost_cool_time=5.5,boost_cold_strength=.5,
           pitch_rate=1.25,yaw_rate=1.35,roll_rate=1.,turn_response=1.9,
           # Air (T98, GUESS): fully all-direction. Strafes and backs at full lift, the nose stays where you
           # put it, lower top speed and a short glide.
           air_terminal_speed=380.,air_engine_loss=.2,air_lift=.7,air_side_drag=1.,air_damping=.4,air_boost=.5,
           air_induced_drag=.1,air_slip_authority=1.,air_weathervane=.2,air_sway_damping=.9,
           air_overspeed_penalty=1.,air_wing_support=.7,air_glide_ratio=2.5,air_omni=1.),
    # Explorer: cruiser. Straight lines at top speed, gentle turns, little strafe.
    3:dict(acceleration_scale=.8,retro_ratio=.45,lateral_ratio=.3,up_ratio=.35,down_ratio=.3,speed_cap_multiplier=1.05,
           accel_fade_exponent=3.,brake_floor=.9,momentum=1.,overspeed_bleed_time=3.,jerk_limit=175.,settle_time=1.2,
           boost_heat_time=10.,boost_cool_time=9.,boost_cold_strength=.4,
           pitch_rate=.8,yaw_rate=.8,roll_rate=.8,turn_response=.9,
           # Air (T98, GUESS): balanced. Fastest in air, near-Fighter lift and glide, slides a little more.
           # Its weak space MAVs could not hold a C-class ship up in thick air, so they lift 1.6 weights at any
           # tier: more than the bricks, less than an upgraded Fighter.
           air_terminal_speed=500.,air_engine_loss=.3,air_lift=1.,air_side_drag=2.,air_damping=.25,air_boost=.5,
           air_induced_drag=.25,air_slip_authority=.7,air_weathervane=1.2,air_sway_damping=.55,air_buffet=.15,
           air_overspeed_penalty=1.2,air_wing_support=1.,air_glide_ratio=4.5,air_omni=.2,air_mav_lift=1.6),
    # Corvette: gunboat. Heavy, but real thrusters on every axis for a fight. Provisional (T65).
    10:dict(acceleration_scale=1.,retro_ratio=.6,lateral_ratio=.6,up_ratio=.7,down_ratio=.5,speed_cap_multiplier=.85,
            accel_fade_exponent=2.5,brake_floor=.8,momentum=.7,overspeed_bleed_time=3.,jerk_limit=125.,settle_time=1.5,
            boost_heat_time=7.,boost_cool_time=9.,boost_cold_strength=.5,
            pitch_rate=.8,yaw_rate=.8,roll_rate=.7,turn_response=1.2,
            # Air (T98, GUESS): balanced and heavier. Flies Sultan since 2026-10-22, incomplete (T104).
            # Flight 2026-10-22: its Planet block is only ThrustForce 20 and it could not leave the ground. MAV lift
            # carries it at any tier, like the Explorer (user: the endgame ship isn't punished for its mass).
            # Flight 2026-11-09 (dev.3): still a slog, full up and forward on boost until pulse height (user: 'give a
            # little more thrust'). MAV lift 1.6 -> 2.0 (climb surplus 0.6 g -> 1.0 g), engine loss .2 -> .1 (mains +12.5%).
            air_mav_lift=2.,
            air_terminal_speed=380.,air_engine_loss=.1,air_lift=.8,air_side_drag=2.,air_damping=.35,air_boost=.5,
            air_nose_authority=.8,air_induced_drag=.25,air_slip_authority=.7,air_weathervane=1.,air_sway_damping=.5,
            air_buffet=.15,air_overspeed_penalty=1.2,air_wing_support=.8,air_glide_ratio=3.,air_omni=.2),
    # Hauler: barge. Weak thrust, lift favoured over strafe, slow to turn and slower to roll.
    1:dict(acceleration_scale=.7,retro_ratio=.6,lateral_ratio=.3,up_ratio=.7,down_ratio=.5,speed_cap_multiplier=.85,
           accel_fade_exponent=2.,brake_floor=.7,momentum=1.,overspeed_bleed_time=4.,jerk_limit=75.,settle_time=1.8,
           boost_heat_time=8.,boost_cool_time=10.,boost_cold_strength=.35,
           pitch_rate=.7,yaw_rate=.7,roll_rate=.6,turn_response=1.,
           # Air (T92, restyled T98, GUESS): a brick. MAVs only just lift it (1.25 weights, any tier) to get up
           # and point the mains, which keep their power. No lift and little glide, drag alike on every axis,
           # the nose stiffens and shakes as speed builds, slides wallow.
           air_terminal_speed=300.,air_engine_loss=.2,air_damping=.5,air_boost=.6,air_lift=0.,air_side_drag=1.,air_nose_authority=.4,
           air_slip_authority=.4,air_weathervane=.5,air_sway_damping=.15,air_buffet=.3,air_overspeed_penalty=2.,
           air_wing_support=.15,air_mav_lift=1.25),
    # Shuttle: utility hopper. Weakest and slowest, but even on every axis and native turning.
    4:dict(acceleration_scale=.75,retro_ratio=.6,lateral_ratio=.5,up_ratio=.6,down_ratio=.5,speed_cap_multiplier=.75,
           accel_fade_exponent=2.5,brake_floor=.9,momentum=.8,overspeed_bleed_time=3.,jerk_limit=125.,settle_time=1.2,
           boost_heat_time=4.,boost_cool_time=8.,boost_cold_strength=.4,
           # Air (T92, restyled T98, GUESS): slower brick than the Hauler, a little more nose and MAV lift left.
           air_terminal_speed=260.,air_engine_loss=.2,air_damping=.5,air_boost=.6,air_lift=0.,air_side_drag=1.,air_nose_authority=.5,
           air_slip_authority=.5,air_weathervane=.6,air_sway_damping=.2,air_buffet=.25,air_overspeed_penalty=2.,
           air_wing_support=.2,air_mav_lift=1.3),
}


AIR_KEYS=tuple(k for k in PROFILE_KEYS.values() if k.startswith('air_'))
# Air styles shipped before T98, recognised on load so a class nobody retuned picks up its new style.
# Air values a class shipped with and later retuned (user, 2026-11-09: Corvette). A saved profile still holding the old
# stock value takes the new baseline at load; a value the player tuned stays. Per key, so tuning one keeps the other.
RETUNED_AIR={10:{'air_mav_lift':1.6,'air_engine_loss':.2}}
_RETIRED_AIR={1:dict(air_terminal_speed=300.,air_engine_loss=.4,air_damping=.4,air_boost=.5,air_nose_authority=.4,
                     air_slip_authority=.4,air_weathervane=.5,air_sway_damping=.15),
              4:dict(air_terminal_speed=260.,air_engine_loss=.35,air_damping=.4,air_boost=.5,air_nose_authority=.5,
                     air_slip_authority=.5,air_weathervane=.6,air_sway_damping=.2)}


def neutral_profile():
    """The plain law with every class character and energy term off (control defaults)."""
    return {PROFILE_KEYS[c.id]:c.default for c in PROFILE_CONTROLS}


def _stock_air(class_id,raw_profile):
    """Whether a class saved before T98 still has untouched air values: all neutral (its class had no air
    style yet) or the style shipped then. Those take the class air style; tuned values stay."""
    if 'air_omni' in raw_profile:return False  # saved since T98
    neutral=neutral_profile()
    def same(saved,stock):
        return not isinstance(saved,bool) and isinstance(saved,(int,float)) and abs(float(saved)-stock)<1e-9
    return any(all(same(raw_profile[k],style[k]) for k in AIR_KEYS if k in raw_profile)
               for style in (neutral,{**neutral,**_RETIRED_AIR.get(class_id,{})}))


def profile_defaults(class_id=4):
    p=neutral_profile()
    p.update(_SHARED);p.update(SULTAN_BASELINES.get(class_id,{}));return p


def flight_profile(source,class_id=4,native_thrust=1.,native_boost_thrust=None):
    """One class profile for FlightProfile.from_mapping; native thrust is applied by the law.

    The optional engine values are accepted for callers that share one native snapshot;
    the flight consumer resolves native thrust and boost authority from that snapshot.
    """
    if hasattr(source,'profile'):return source.profile(class_id)
    p=profile_defaults(class_id)
    for control_id,key in PROFILE_KEYS.items():
        if control_id in source:p[key]=source[control_id]
    return p


def lever_zone_settings(values):
    return {key.replace('-','_'):values['lever-'+key] for key in (*LEVER_BOUNDARIES,'cruise-level','cruise-enabled','boost-enabled','reverse-mode','parking-enabled')}


def lever_hidden(values):
    """Boundaries of lever zones that are switched off (T123). They stay stored and ordered, so the zone
    comes back where it was, but they never limit the boundaries still on the page."""
    return {'lever-'+key for key,rule in LEVER_ZONE_ON.items()
            if not all(values.get(k) in v if isinstance(v,tuple) else values.get(k)==v for k,v in rule)}


def _lever_limits(control_id,values):
    """(low, high) for a shown lever boundary: the nearest shown neighbours, leaving room for hidden ones between."""
    hidden=lever_hidden(values);i=LEVER_IDS.index(control_id);low=high=None
    below=i-1
    while below>=0 and LEVER_IDS[below] in hidden:below-=1
    low=(values[LEVER_IDS[below]] if below>=0 else 0.)+ZONE_MIN_GAP*(i-below)
    above=i+1
    while above<len(LEVER_IDS) and LEVER_IDS[above] in hidden:above+=1
    if above<len(LEVER_IDS):high=values[LEVER_IDS[above]]-ZONE_MIN_GAP*(above-i)
    return low,high


def settle_lever(values):
    """Move hidden lever boundaries back between their neighbours after a shown one moved; returns the ids changed."""
    hidden=lever_hidden(values);before={i:values[i] for i in hidden}
    for i in reversed(range(len(LEVER_IDS)-1)):
        if LEVER_IDS[i] in hidden:values[LEVER_IDS[i]]=round(min(values[LEVER_IDS[i]],values[LEVER_IDS[i+1]]-ZONE_MIN_GAP),6)
    for i in range(len(LEVER_IDS)):
        if LEVER_IDS[i] in hidden:values[LEVER_IDS[i]]=round(max(values[LEVER_IDS[i]],(values[LEVER_IDS[i-1]] if i else 0.)+ZONE_MIN_GAP),6)
    return {i for i in hidden if values[i]!=before[i]}


def defaults():return {c.id:c.default for c in CONTROLS}


def is_visible(control,values):
    if any(k=='manual-landing-built' for k,_ in control.visible):
        import manual_landing
        values={**values,'manual-landing-built':manual_landing.ENABLED}
    return all(values.get(k) in v if isinstance(v,tuple) else values.get(k)==v for k,v in control.visible)


def keyboard_defaults():
    """The default keyboard flight layout (T112, docs/KEYBOARD-FLIGHT.md) as stored binding dicts."""
    return [hotas_buttons.coerce_binding({'action':a,'token':hotas_buttons.keyboard_token(vk)}).to_json()
            for a,vk in hotas_buttons.KEYBOARD_DEFAULTS]


def strafe_enabled(values):return values['flight-model'] in STRAFE_MODELS


def _validate_binding(value):
    if value is None:return None
    match=AXIS_TOKEN.fullmatch(value) if isinstance(value,str) else None
    if not match:raise ValueError('Binding must be a {GUID} or virtual:agent-0 @axis:0x3N token or None')
    device=match[1].upper() if match[1].startswith('{') else match[1].lower()
    return f'{device}@axis:0x{match[2]}'


def parse_token(token):
    """(device identity, axis index 0..7) for a canonical binding token."""
    guid,usage=AXIS_TOKEN.fullmatch(token).groups()
    return guid,int(usage,16)-0x30


def describe_binding(token,device_names=None):
    if token is None:return 'Unbound'
    guid,index=parse_token(token)
    name=(device_names or {}).get(guid) or ('Agent agent-0' if guid=='virtual:agent-0' else 'Missing device '+guid[1:9])
    return f'{name} - {AXIS_USAGE_NAMES[index]}'


def coerce(control,value,values=None):
    """Validated value for control; floats are clamped to bounds and ordered pairs."""
    if control.kind=='bool':
        if not isinstance(value,bool):raise ValueError(f'{control.id}: expected bool')
        return value
    if control.kind=='choice':
        if value not in [v for v,_ in control.choices]:raise ValueError(f'{control.id}: unknown choice {value!r}')
        return value
    if control.kind=='axis-binding':return _validate_binding(value)
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value):
        raise ValueError(f'{control.id}: expected finite number')
    value=min(control.high,max(control.low,float(value)))
    if values is not None:
        for lower,upper in ORDERED_PAIRS:
            if control.id==lower:value=min(value,values[upper]-MIN_GAP)
            elif control.id==upper:value=max(value,values[lower]+MIN_GAP)
        if control.id in LEVER_IDS and control.id not in lever_hidden(values):
            low,high=_lever_limits(control.id,values)
            value=max(value,low) if high is None else min(max(value,low),high)
        else:
            for lower,upper in ZONE_PAIRS:
                if control.id==lower:value=min(value,values[upper]-ZONE_MIN_GAP)
                elif control.id==upper:value=max(value,values[lower]+ZONE_MIN_GAP)
        value=min(control.high,max(control.low,value))
    return round(value,6)


def exo_binding(binding_id):return binding_id.startswith('bind-exo-')


def binding_conflict(values,binding_id,token):
    """Other binding currently holding token, or None. Exocraft axes act only while driving and flight axes only
    in the ship, so an exocraft axis shares a device axis with a flight axis freely; each side holds it once."""
    for c in CONTROLS:
        if (c.kind=='axis-binding' and c.id!=binding_id and exo_binding(c.id)==exo_binding(binding_id)
                and values.get(c.id)==token):return c.id
    return None


@dataclass
class LoadReport:
    issues:list=field(default_factory=list)


class SettingsStore:
    def __init__(self,path):
        self.path=Path(path);self.values=defaults();self.saved=dict(self.values);self.listeners=[]
        self.current_class=4
        self.profiles={str(i):profile_defaults(i) for i in SHIP_CLASSES}
        self.saved_profiles={i:dict(p) for i,p in self.profiles.items()}
        self._sync_profile();self.saved=dict(self.values)
        self.buttons=[];self.saved_buttons=[]  # canonical Binding.to_json() dicts (T61)
        self.button_modifier=None;self.saved_modifier=None  # shift-layer button token
        self.keyboard=keyboard_defaults();self.saved_keyboard=[dict(b) for b in self.keyboard]  # T112 keyboard flight keys
        # Named flight tunings (2026-10-22): the runtime attaches flight_tunings.FlightTunings; each class
        # remembers which tuning it uses (absent = Sultan's), and Reset class returns to that tuning.
        self.tuning_files=None;self.tunings={};self.saved_tunings={};self.tuning_error=None

    @property
    def dirty(self):
        return (any(self.values[k]!=self.saved[k] for k in self.values if k not in PROFILE_KEYS)
                or self.profiles!=self.saved_profiles or self.buttons!=self.saved_buttons or self.button_modifier!=self.saved_modifier
                or self.tunings!=self.saved_tunings or self.keyboard!=self.saved_keyboard)

    def _notify(self,changed):
        for listener in list(self.listeners):listener(dict(self.values),changed)

    def load(self):
        report=LoadReport();values=defaults()
        profiles={str(i):profile_defaults(i) for i in SHIP_CLASSES}
        try:data=json.loads(self.path.read_text(encoding='utf-8'))
        except FileNotFoundError:data=None
        except (OSError,ValueError) as e:data=None;report.issues.append(f'unreadable settings file: {e}')
        if data is not None:
            if not isinstance(data,dict) or data.get('schema') not in SCHEMA_VERSIONS or not isinstance(data.get('values'),dict):
                report.issues.append('unsupported settings file; using defaults')
            else:
                raw=data['values']
                for key in raw:
                    if key not in BY_ID:report.issues.append(f'ignored unknown setting {key}')
                for c in CONTROLS:  # schema order puts each ordered pair's members before use
                    if c.id not in raw or c.id in PROFILE_KEYS:continue
                    try:values[c.id]=coerce(c,raw[c.id])
                    except ValueError as e:report.issues.append(f'{e}; using default')
                if data['schema']<LATERAL_SIGN_SCHEMA:values['strafe-lateral-inverted']=False
                if data['schema']<AIR_CEILING_SCHEMA:
                    if values['air-top']==12000.:values['air-top']=BY_ID['air-top'].default
                    if values['air-thick-top']==1000.:values['air-thick-top']=BY_ID['air-thick-top'].default
                for lower,upper in ORDERED_PAIRS:
                    if values[lower]>values[upper]-MIN_GAP:
                        report.issues.append(f'{lower}/{upper} overlap; using defaults')
                        values[lower]=BY_ID[lower].default;values[upper]=BY_ID[upper].default
                if any(values[a]>values[b]-ZONE_MIN_GAP+1e-9 for a,b in ZONE_PAIRS):
                    report.issues.append('lever zones overlap; using defaults')
                    for key in LEVER_BOUNDARIES:values['lever-'+key]=BY_ID['lever-'+key].default
                raw_profiles=data.get('profiles',{})
                if not isinstance(raw_profiles,dict):report.issues.append('invalid class profiles; using defaults')
                else:
                    for class_key,raw_profile in raw_profiles.items():
                        if class_key not in profiles or not isinstance(raw_profile,dict):
                            report.issues.append(f'ignored invalid class profile {class_key}');continue
                        allowed=set(PROFILE_KEYS.values())
                        for key in raw_profile:
                            if key not in allowed:report.issues.append(f'ignored unknown class field {class_key}/{key}')
                        # A class saved before T90 keeps native rotation until Reset class loads its style.
                        for key in ROTATION_STYLE_KEYS:
                            if key not in raw_profile:profiles[class_key][key]=1.
                        stock_air=_stock_air(int(class_key),raw_profile)
                        for c in PROFILE_CONTROLS:
                            key=PROFILE_KEYS[c.id]
                            if key not in raw_profile or stock_air and key in AIR_KEYS:continue
                            old=RETUNED_AIR.get(int(class_key),{}).get(key)
                            if (old is not None and not isinstance(raw_profile[key],bool) and isinstance(raw_profile[key],(int,float))
                                    and abs(float(raw_profile[key])-old)<1e-9):continue  # untouched old stock: new baseline
                            try:profiles[class_key][key]=coerce(c,raw_profile[key])
                            except ValueError as e:report.issues.append(f'class {class_key}: {e}; using default')
        buttons=[];modifier=None
        if isinstance(data,dict) and isinstance(data.get('values'),dict) and data.get('schema') in SCHEMA_VERSIONS and 'buttons' in data:
            raw_buttons=data['buttons'] if isinstance(data['buttons'],dict) else {}
            raw_list=raw_buttons.get('bindings')
            if isinstance(raw_list,list):  # 0.2.3 dev game-action rows move onto their shared rows, after the bindings already there
                raw_list=([b for b in raw_list if not (isinstance(b,dict) and b.get('action') in hotas_buttons.DEV_ROWS)]
                          +[dict(b,action=hotas_buttons.DEV_ROWS[b['action']]) for b in raw_list
                            if isinstance(b,dict) and b.get('action') in hotas_buttons.DEV_ROWS])
            loaded,modifier,issues=hotas_buttons.load_bindings(raw_list,raw_buttons.get('modifier'))
            seen=set()
            for b in loaded:  # the menu keeps one binding per action
                if b.action in seen:issues.append(f'{b.action}: extra binding on {b.token} dropped');continue
                seen.add(b.action);buttons.append(b.to_json())
            report.issues.extend('buttons: '+i for i in issues)
            # A file from before Parking brake mode (T106) keeps a brake saved as held: Hold to brake.
            # (Hold to brake is the default since 2026-10-30, so a file whose brake was latched keeps Latched.)
            brake=next((b['behaviour'] for b in buttons if b['action']=='mod.parking-brake'),None)
            if 'parking-brake-mode' not in data['values'] and brake is not None:
                values['parking-brake-mode']='hold' if brake=='press' else 'toggle'
        tunings={}
        raw_tunings=data.get('tunings',{}) if isinstance(data,dict) else {}
        if isinstance(raw_tunings,dict):
            for class_key,name in raw_tunings.items():
                if class_key in profiles and isinstance(name,str) and name and name!=SULTAN_TUNING:tunings[class_key]=name
                else:report.issues.append(f'ignored invalid tuning selection {class_key}')
        keyboard=keyboard_defaults()
        raw_keyboard=data.get('keyboard') if isinstance(data,dict) else None
        if isinstance(raw_keyboard,dict):  # absent: the default layout (T112)
            loaded,_,issues=hotas_buttons.load_bindings(raw_keyboard.get('bindings'))
            keyboard=[b.to_json() for b in loaded if hotas_buttons.is_keyboard(b.token)]
            report.issues.extend('keyboard: '+i for i in issues)
        self.keyboard=keyboard;self.saved_keyboard=[dict(b) for b in keyboard]
        self.tunings=tunings;self.saved_tunings=dict(tunings)
        self.values=values;self.profiles=profiles;self.buttons=buttons;self.saved_buttons=[dict(b) for b in buttons]
        self.button_modifier=self.saved_modifier=modifier
        self._sync_profile();self.saved=dict(values)
        self.saved_profiles={i:dict(p) for i,p in profiles.items()};self._notify(set(values)|{'buttons'})
        return report

    def _sync_profile(self):
        profile=self.profiles[str(self.current_class)]
        for control_id,key in PROFILE_KEYS.items():self.values[control_id]=profile[key]

    def profile(self,class_id):
        """A copy: consumers cannot bypass validation or mutate another class accidentally."""
        return dict(self.profiles.get(str(class_id),profile_defaults(class_id)))

    def select_class(self,class_id):
        """Select the flown class for menu editing; selection itself is not a dirty edit."""
        if type(class_id) is not int or class_id not in SHIP_CLASSES or class_id==self.current_class:return False
        self.current_class=class_id;self._sync_profile();return True

    def reset_class(self):
        self.profiles[str(self.current_class)]=self.baseline(self.current_class)
        self._sync_profile();self._notify(set(PROFILE_KEYS))

    # ----- named flight tunings (user design 2026-10-22) -----
    def tuning(self,class_id):
        return self.tunings.get(str(class_id),SULTAN_TUNING)

    def baseline(self,class_id):
        """The profile the class's selected tuning sets; Sultan's when it is selected or its file is unusable."""
        name=self.tuning(class_id)
        if name!=SULTAN_TUNING and self.tuning_files is not None:
            try:return self.tuning_files.profile(class_id,name)
            except (OSError,ValueError):pass
        return profile_defaults(class_id)

    def tuning_edited(self,class_id):
        return self.profile(class_id)!=self.baseline(class_id)

    def select_tuning(self,name):
        """Load a named tuning into the edited class. A bad file leaves the profile as it was and is reported."""
        class_id=self.current_class
        try:profile=self.tuning_files.profile(class_id,name) if name!=SULTAN_TUNING else profile_defaults(class_id)
        except (OSError,ValueError) as error:self.tuning_error=str(error);return False
        self.tuning_error=None
        if name==SULTAN_TUNING:self.tunings.pop(str(class_id),None)
        else:self.tunings[str(class_id)]=name
        self.profiles[str(class_id)]=profile;self._sync_profile();self._notify(set(PROFILE_KEYS))
        return True

    def save_tuning(self,new=False):
        """Write the edited class's profile to its tuning file, or to a new <Class>_Custom.json. Sultan's is read-only."""
        class_id=self.current_class;name=self.tuning(class_id)
        if new:name=self.tuning_files.new_name(class_id)
        elif name==SULTAN_TUNING:raise ValueError("Sultan's is built in; save as a new tuning instead")
        path=self.tuning_files.save(class_id,name,self.profile(class_id))
        if self.tunings.get(str(class_id))!=name:self.tunings[str(class_id)]=name;self._notify(set())
        return path

    def reset_air_style(self):
        """The edited class's air style back to its baseline; space tuning and planet settings stay."""
        self.reset([c for c,k in PROFILE_KEYS.items() if k in AIR_KEYS])

    def copy_class_to_all(self):
        current=self.profile(self.current_class)
        self.profiles={str(i):dict(current) for i in SHIP_CLASSES}
        self._notify(set(PROFILE_KEYS))

    def set(self,control_id,value):
        """Apply immediately; returns the stored (possibly clamped) value."""
        control=BY_ID[control_id]
        value=coerce(control,value,self.values)
        if self.values[control_id]!=value:
            self.values[control_id]=value
            if control_id in PROFILE_KEYS:self.profiles[str(self.current_class)][PROFILE_KEYS[control_id]]=value
            self._notify({control_id}|(settle_lever(self.values) if control_id in LEVER_IDS else set()))
        return value

    def assign_binding(self,binding_id,token,steal_from=None):
        changed={binding_id}
        if steal_from is not None:self.values[steal_from]=None;changed.add(steal_from)
        self.values[binding_id]=_validate_binding(token);self._notify(changed)

    def reset(self,control_ids):
        """Back to defaults; class tuning rows return to the edited class's selected tuning."""
        baseline=self.baseline(self.current_class)
        target={i:baseline[PROFILE_KEYS[i]] if i in PROFILE_KEYS else BY_ID[i].default for i in control_ids}
        changed={i for i in control_ids if self.values[i]!=target[i]}
        for i in control_ids:
            self.values[i]=target[i]
            if i in PROFILE_KEYS:self.profiles[str(self.current_class)][PROFILE_KEYS[i]]=target[i]
        if changed:self._notify(changed)

    # ----- button bindings (T61): one binding per action, on the normal or shift layer -----
    def button_bindings(self):
        return hotas_buttons.load_bindings(self.buttons,self.button_modifier)[0]

    def button_for(self,action_id):
        return next((b for b in self.buttons if b['action']==action_id),None)

    def button_conflict(self,action_id,token,layer=None):
        """What already uses token on this action's layer: an action id, 'modifier', or None.

        layer defaults to the action's current layer (normal when unbound)."""
        token=hotas_buttons.canonical(token)
        if token==self.button_modifier:return 'modifier'
        if layer is None:layer=(self.button_for(action_id) or {}).get('layer','normal')
        context=hotas_buttons.context_for(action_id)  # an exocraft binding shares its button with a flight one
        return next((b['action'] for b in self.buttons if b['token']==token and b['layer']==layer and b['action']!=action_id
                     and hotas_buttons.context_for(b['action'])==context),None)

    def assign_button(self,action_id,token,steal_from=None,layer=None):
        """Bind action_id to token, keeping its behaviour (and its layer unless layer is given).
        steal_from: the action (or 'modifier') that held the token, which is cleared."""
        current=self.button_for(action_id) or {}
        binding=hotas_buttons.coerce_binding({'action':action_id,'token':token,'behaviour':current.get('behaviour'),'layer':layer or current.get('layer','normal')})
        if steal_from=='modifier':self.button_modifier=None
        self.buttons=[b for b in self.buttons if b['action'] not in (action_id,steal_from)]
        self.buttons.append(binding.to_json());self._notify({'buttons'})

    def clear_button(self,action_id):
        kept=[b for b in self.buttons if b['action']!=action_id]
        if kept!=self.buttons:self.buttons=kept;self._notify({'buttons'})

    def _replace(self,current,**change):
        candidate=hotas_buttons.coerce_binding({**current,**change})
        others=[hotas_buttons.coerce_binding(b) for b in self.buttons if b is not current]
        if hotas_buttons.find_conflict(others,candidate,self.button_modifier) is not None:return False
        self.buttons=[candidate.to_json() if b is current else b for b in self.buttons];self._notify({'buttons'})
        return True

    def cycle_button_behaviour(self,action_id):
        current=self.button_for(action_id)
        if current is None:return None
        allowed=hotas_buttons.action(action_id).behaviours
        nxt=allowed[(allowed.index(current['behaviour'])+1)%len(allowed)] if current['behaviour'] in allowed else allowed[0]
        return nxt if self._replace(current,behaviour=nxt) else current['behaviour']  # e.g. two long presses on one button

    def cycle_button_layer(self,action_id):
        """Normal <-> shift (with the modifier held). Refused when the other layer's slot is taken."""
        current=self.button_for(action_id)
        if current is None:return None
        nxt='normal' if current['layer']=='shift' else 'shift'
        return nxt if self._replace(current,layer=nxt) else current['layer']

    def modifier_conflict(self,token):
        """Action bound to token on any layer: the modifier button carries nothing else."""
        token=hotas_buttons.canonical(token)
        return next((b['action'] for b in self.buttons if b['token']==token),None)

    def set_modifier(self,token,steal_from=None):
        token=hotas_buttons.canonical(token)
        self.buttons=[b for b in self.buttons if b['token']!=token or b['action']!=steal_from]
        self.button_modifier=token;self._notify({'buttons'})

    def clear_modifier(self):
        if self.button_modifier is not None:self.button_modifier=None;self._notify({'buttons'})

    # ----- keyboard flight keys (T112): one key per action, kept apart from the HOTAS buttons -----
    def keyboard_bindings(self):
        return hotas_buttons.load_bindings(self.keyboard)[0]

    def key_for(self,action_id):
        return next((b for b in self.keyboard if b['action']==action_id),None)

    def key_conflict(self,action_id,token):
        """The action already on this key, or None."""
        token=hotas_buttons.canonical(token)
        return next((b['action'] for b in self.keyboard if b['token']==token and b['action']!=action_id),None)

    def assign_key(self,action_id,token,steal_from=None):
        binding=hotas_buttons.coerce_binding({'action':action_id,'token':token})
        self.keyboard=[b for b in self.keyboard if b['action'] not in (action_id,steal_from)]
        self.keyboard.append(binding.to_json());self._notify({'buttons'})

    def clear_key(self,action_id):
        kept=[b for b in self.keyboard if b['action']!=action_id]
        if kept!=self.keyboard:self.keyboard=kept;self._notify({'buttons'})

    def reset_keyboard(self):
        layout=keyboard_defaults()
        if layout!=self.keyboard:self.keyboard=layout;self._notify({'buttons'})

    def clear_buttons(self):
        if self.buttons or self.button_modifier:self.buttons=[];self.button_modifier=None;self._notify({'buttons'})

    def revert(self):
        changed={k for k in self.values if self.values[k]!=self.saved[k]}
        if self.profiles!=self.saved_profiles:changed.update(PROFILE_KEYS)
        if self.buttons!=self.saved_buttons or self.button_modifier!=self.saved_modifier:
            changed.add('buttons');self.buttons=[dict(b) for b in self.saved_buttons];self.button_modifier=self.saved_modifier
        if self.keyboard!=self.saved_keyboard:changed.add('buttons');self.keyboard=[dict(b) for b in self.saved_keyboard]
        self.values=dict(self.saved)
        self.profiles={i:dict(p) for i,p in self.saved_profiles.items()};self._sync_profile()
        self.tunings=dict(self.saved_tunings)
        if changed:self._notify(changed)

    def save(self):
        if not self.dirty and self.path.exists():return False
        self.path.parent.mkdir(parents=True,exist_ok=True)
        tmp=self.path.with_name(self.path.name+'.tmp')
        base={k:v for k,v in self.values.items() if k not in PROFILE_KEYS}
        tmp.write_text(json.dumps({'schema':SCHEMA_VERSION,'values':base,'profiles':self.profiles,'tunings':self.tunings,'buttons':{'bindings':self.buttons,'modifier':self.button_modifier},
                                   'keyboard':{'bindings':self.keyboard}},indent=1,sort_keys=True),encoding='utf-8')
        os.replace(tmp,self.path)
        self.saved=dict(self.values);self.saved_buttons=[dict(b) for b in self.buttons];self.saved_modifier=self.button_modifier
        self.saved_keyboard=[dict(b) for b in self.keyboard]
        self.saved_profiles={i:dict(p) for i,p in self.profiles.items()};self.saved_tunings=dict(self.tunings)
        return True

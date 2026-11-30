"""Renderer-agnostic HOTAS menu: routes, native-style rows, meters and binding capture.

The NMS page (T40 F1b) maps each Row to one cGcOptionsPageUI call and each meter to the U3
in-flow drawing; nothing here touches the game. Layout follows NMS Options: a list of category
buttons, each opening one scrolling page of rows with Headers, native Back between levels,
help in the native description panel, values applied as they change and saved on leave.
"""
from dataclasses import dataclass,field
import math,time
from hotas_settings import SULTAN_TUNING,AIR_CONTROLS,TURBULENCE_CONTROLS,EXO_CONTROLS,EXO_LOOK,LANDING_CONTROLS,DAMAGE_CONTROLS,VISUAL_CONTROLS,AXIS_CHANNELS,BY_ID,CONTROLS,HEAD_CONTROLS,PROFILE_CONTROLS,SHIP_CLASSES,LEVER_BOUNDARIES,binding_conflict,describe_binding,is_visible,strafe_enabled
from flight_shaping import bipolar,lever_thrust,shape_axis
import hotas_buttons
import keyboard_layout
import tuning_guide
import crash_damage
import manual_landing
from planetary_flight import AIR_CLASSES
from newtonian_runtime import profile_class

ROOT='root'
# Placement rule (user, 2026-10-17; docs/RELEASE-RUNTIME.md "Menu pages"): a setting lives on the one
# page named for what it affects. route_controls() is the single map; tests fail if a setting is
# on no page or on two.
# Order rule (docs/RELEASE-RUNTIME.md "Order on a page"): root pages in three groups (flight model,
# controls, ship and pilot); on a page, page-wide settings before per-section ones, each section's
# switch before its knobs, a binding beside what it acts on, live readouts last, then page actions.
ROUTES=(('flight-model','Flight Model',None),('flight-tuning','Flight Tuning',None),
        ('atmosphere','Atmosphere Flight',None),
        ('turbulence',"Gyurmak's Wind Turbulence",None),
        ('flight-axes','Flight Axes',None),('buttons','Buttons',None),('keyboard','Keyboard',None),('exocraft','Exocraft',None),
        ('head-tracking','Head Tracking',None),
        ('hud','HUD',None),('g-force','G-Force',None),('combat','Combat',None),('damage','Ship Damage',None),
        ('visuals','Visuals',None),
        ('devices','Devices & Calibration','Waits on the input bus (T4/T35).'),
        ('status','Status','Not built yet.'))
SULTAN_ROUTES=('flight-tuning','atmosphere','turbulence','damage','hud','g-force')
# T88 Atmosphere Flight page (user, 2026-10-19: its own mechanics, its own page): the choice, the
# planet settings shared by every class, then the edited class's air style.
AIR_STYLE_GROUPS=(('SPEED AND ENGINES',('air-terminal-speed','air-engine-loss','air-boost','air-mav-lift','air-damping')),
                  ('LIFT AND GLIDE',('air-lift','air-induced-drag','air-wing-support','air-glide-ratio','air-omni')),
                  ('HANDLING',('air-nose-authority','air-slip-authority','air-side-drag','air-weathervane','air-sway-damping',
                               'air-buffet','air-overspeed-penalty')))
AIR_STYLE_KEYS=tuple(k for _,keys in AIR_STYLE_GROUPS for k in keys)
HUD_GROUPS=((None,('vr-hud','vr-hud-test','hud-scale','hud-font')),
            ('FLIGHT READOUTS',('hud-mode-tag','hud-brake-warning','hud-speed-readout','hud-target-relative','hud-velocity-marker','hud-boost-gauge','hud-g-meter')),
            ('PLANETARY',('hud-planetary','hud-altitude','hud-vertical-speed','hud-atmosphere','hud-trim','hud-landing')))
HUD_CONTROLS=tuple(k for _,keys in HUD_GROUPS for k in keys)
ROUTE_TITLES={ROOT:'Absolute Flight',**{r:t for r,t,_ in ROUTES}}
VR_REPORT_HELP=('For VR testers: after flying the steps in VR-TESTING.md (in the mod folder), save this and send the zip. It is the '
                'support bundle plus a summary of what the mod saw in the headset, and goes in the same support folder. Nothing is sent anywhere.')
SUPPORT_HELP=('Save your settings and recent logs as one zip to attach to a bug report. It goes in the support folder '
              'under %LOCALAPPDATA%\\AbsoluteHOTAS (config\\support in a dev install). Nothing is sent anywhere.')
CAPTURE_PROMPT='Move an axis... (Delete clears, Back cancels)'
BUTTON_PROMPT='Press a button or hat... (Delete clears, Back cancels)'
KEY_PROMPT='Press a keyboard key... (Back to cancel)'
# T122 (user 2026-11-13): pages whose binding prompts and button conflicts go in a pane instead of rows in the list,
# so the rows never move. The pane is drawn, not clickable, so a conflict is answered with the stick: the capture
# keeps listening. It shows only while there is a prompt or a conflict, over the game's own description panel.
PANE_ROUTES=('buttons',)
CAPTURE_SECONDS=10  # hotas_input.CAPTURE_TIMEOUT, for the pane's text
CONFIRM_TIMEOUT=30.  # seconds a button conflict waits for its answer; then the current binding stays
CONFIRM_GUARD=.35  # the same button again sooner than this is switch bounce, not an answer
PEDAL_INVERT={'bind-exo-throttle-axis':'exo-throttle-inverted','bind-exo-brake-axis':'exo-brake-inverted'}
# Mod actions the release runtime acts on (same list as button_actions.LIVE_MOD_ACTIONS).
LIVE_MOD_ACTIONS=('mod.parking-brake','mod.gear','mod.boost',
                  'mod.strafe-left','mod.strafe-right','mod.strafe-up','mod.strafe-down',
                  'mod.thrust-forward','mod.thrust-back','mod.vanilla-mode','mod.trim-up','mod.trim-down','mod.trim-hover','mod.trim-reset',
                  'mod.flight-model-next','mod.flight-model-toggle','mod.lever-mode-toggle','mod.coupled-toggle',
                  'mod.pip-toggle',
                  'mod.head-tracking-toggle','mod.head-recentre','mod.head-tracking-on','mod.head-tracking-off',
                  'mod.power-next','mod.power-previous','mod.power-balanced','mod.power-weapons','mod.power-engines','mod.power-shields','mod.eject','mod.vr-recentre')
# Bound on the Head Tracking page (user, 2026-10-16), not in the Buttons page's FLIGHT list.
HEAD_ACTIONS=('mod.head-recentre','mod.head-tracking-toggle','mod.head-tracking-on','mod.head-tracking-off')
# Feature-specific bindings live beside their tuning, as on Head Tracking.
COMBAT_ACTIONS=('mod.pip-toggle',)
PIP_CONTROLS=('pip-visible','pip-mode')  # the Lead/Lag binding follows these
AIM_SLOWDOWN_CONTROLS=('aim-slowdown-enabled','aim-slowdown-strength','aim-slowdown-radius','aim-slowdown-escape')
AIMING_CONTROLS=PIP_CONTROLS+AIM_SLOWDOWN_CONTROLS
# Enemy pilot sections: (header id, title, controls). Header ids are kept from the earlier layout.
AI_SECTIONS=(('ai-header','ENEMY PILOTS',('ai-pilots','ai-readability','ai-lateral-grip','ai-turn-rate','ai-thrust-fade',
                                          'ai-attack-delay','ai-evasive-commitment','ai-boost-alignment')),
             ('ai-aim-tuning-enabled-header','GUN ACCURACY',('ai-aim-tuning-enabled','ai-aim-precision','ai-evasion-loss',
                                                            'ai-evasion-acceleration','ai-aim-recovery')),
             ('ai-low-health-beams-header','LOW-HEALTH BEAMS',('ai-low-health-beams','ai-beam-switch-health')),
             ('ai-shield-recharge-header','NPC SHIELDS',('ai-shield-recharge','ai-shield-delay-scale','ai-shield-refill-scale')))
AI_CONTROLS=tuple(k for _,_,keys in AI_SECTIONS for k in keys)
PENDING='pending live test'
G_CONTROLS=('g-effects-enabled','vr-g-effects','g-blackout-controls','g-tolerance-up','g-tolerance-down','g-tolerance-lateral',
            'g-tolerance-forward','g-onset','g-recovery','g-unit-scale')
CRASH_CONTROLS=('crash-damage','crash-safe-speed','crash-damage-per-us','crash-glancing','crash-break-speed','crash-disable-speed')
ALARM_CONTROLS=('alarm-sounds','alarm-voice-volume','alarm-lights')
# Sultan HOTAS lever, bottom to top: each zone's switch sits with its boundaries.
LEVER_ORDER=('lever-controls','lever-reverse-mode','lever-reverse-end','lever-parking-enabled','lever-parking-end','lever-coast-end',
             'lever-cruise-enabled','lever-cruise-start','lever-cruise-end','lever-cruise-level','lever-full-start',
             'lever-boost-enabled','lever-boost-start')


@dataclass
class Row:
    kind:str  # header | button | bool | float | choice | binding | meter | select (choice not backed by a setting)
    id:str
    label:str
    help:str=''
    enabled:bool=True
    value:object=None  # display value: bool, number in display units, choice index, text
    low:float=0.
    high:float=1.
    step:float=.01
    suffix:str=''
    options:tuple=()
    meter:dict=None


@dataclass
class Page:
    route:str
    title:str
    rows:list
    modal:dict=None  # {'kind': 'capture'|'conflict', 'text': ..., ...}


def _scale(control):return 100. if control.unit=='percent' else 1.


def _suffix(control):return {'percent':' %','multiplier':'x','per-second':' /s','speed':' u/s','acceleration':' u/s²','seconds':' s','jerk':' u/s³','pixels':' px/s','degrees':' deg','number':'','g':' g','distance':' u'}[control.unit]


def row_help(control):
    """A setting's help for the game's description panel: the Flight Tuning and Atmosphere Flight settings say what
    they do to the ship's performance (tuning_guide, T122); every other setting has its own help."""
    return tuning_guide.paragraph(control.id) or control.help


def control_row(control,values,device_names=None):
    v=values[control.id];help_text=row_help(control)
    if control.kind=='bool':return Row('bool',control.id,control.label,help_text,value=v)
    if control.kind=='choice':
        keys=[k for k,_ in control.choices]
        return Row('choice',control.id,control.label,help_text,value=keys.index(v),options=tuple(l for _,l in control.choices))
    if control.kind=='axis-binding':
        return Row('binding',control.id,control.label,help_text,value=describe_binding(v,device_names))
    s=_scale(control)
    return Row('float',control.id,control.label,help_text,value=round(v*s,4),low=control.low*s,high=control.high*s,step=control.step*s,suffix=_suffix(control))


def _footer(route):
    return [Row('header',f'{route}-footer-header',''),
            Row('button',f'{route}-revert','Revert to saved','Undo every change since this menu was opened.'),
            Row('button',f'{route}-reset','Reset page to defaults',"Restore this page's settings to their defaults.")]


# --- meters: zone lists in instrument coordinates (axes -1..1, throttle 0..1) ---

def axis_meter(channel,values,live=None,focused=None):
    dz,sat=values[f'{channel}-deadzone'],values[f'{channel}-saturation']
    zones=[(-1.,-sat,'SAT'),(-sat,-dz,'ACTIVE'),(-dz,dz,'DEAD'),(dz,sat,'ACTIVE'),(sat,1.,'SAT')]
    highlight={f'{channel}-deadzone':(-dz,dz),f'{channel}-saturation':(-sat,sat)}.get(focused)
    raw=live.get(channel) if live else None
    markers=None if raw is None else {'input':bipolar(raw,values[f'{channel}-inverted']),'output':shape_axis(values,channel,raw)}
    return {'range':(-1.,1.),'zones':[z for z in zones if z[0]<z[1]],'highlight':highlight,'markers':markers}


def throttle_meter(values,live=None,focused=None):
    raw=live.get('throttle') if live else None
    sultan=values['flight-model']=='sultan'
    if values['throttle-style']=='hotas':
        if sultan:
            r,p,c,cs,ce,f,b=(values['lever-'+key] for key in LEVER_BOUNDARIES)
            # T123: a zone that is off joins the one above (reverse into parking, parking into coast).
            zones=[];low=0.
            if values['lever-reverse-mode']!='off':zones.append((0.,r,'REVERSE'));low=r
            if values['lever-parking-enabled']:zones.append((low,p,'PARK'));low=p
            zones.append((low,c,'COAST'))
            if values['lever-cruise-enabled']:zones.extend(((c,cs,'FORWARD'),(cs,ce,'CRUISE'),(ce,f,'FORWARD')))
            else:zones.append((c,f,'FORWARD'))
            if values['lever-boost-enabled']:zones.extend(((f,b,'FULL'),(b,1.,'BOOST')))
            else:zones.append((f,1.,'FULL'))
            highlight=(values[focused],) if focused in ('lever-'+k for k in LEVER_BOUNDARIES) else None
            markers=None if raw is None else {'input':1.-raw if values['throttle-inverted'] else raw}
            return {'range':(0.,1.),'zones':[z for z in zones if z[0]<z[1]],'highlight':highlight,'markers':markers}
        idle,sat=values['throttle-idle-plateau'],values['throttle-saturation']
        full=idle+sat*(1.-idle)
        zones=[(0.,idle,'IDLE'),(idle,full,'FORWARD'),(full,1.,'FULL')]
        if values['cruise-detent-enabled']:
            c,w=values['throttle-detent-center'],values['throttle-detent-width']
            zones.append((max(0.,c-w),min(1.,c+w),'CRUISE'))
        highlight={'throttle-idle-plateau':(idle,),'throttle-saturation':(full,),
                   'throttle-detent-center':(values['throttle-detent-center'],),
                   'throttle-detent-width':(values['throttle-detent-center']-values['throttle-detent-width'],values['throttle-detent-center']+values['throttle-detent-width'])}.get(focused)
        markers=None
        if raw is not None:
            lever=1.-raw if values['throttle-inverted'] else raw
            detent=(values['throttle-detent-center'],values['throttle-detent-width']) if values['cruise-detent-enabled'] else None
            markers={'input':lever,'output':lever_thrust(lever,idle,sat,detent)}
        return {'range':(0.,1.),'zones':[z for z in zones if z[0]<z[1]],'highlight':highlight,'markers':markers}
    dz=values['throttle-deadzone']
    if values['hosas-stick-mode']=='direct' or sultan:
        sat=values['hosas-saturation']
        zones=[(-1.,-sat,'FULL RETRO' if sultan else 'FULL BRAKE'),(-sat,-dz,'RETRO' if sultan else 'BRAKE'),(-dz,dz,'COAST' if sultan else 'STOP'),(dz,sat,'THRUST'),(sat,1.,'FULL')]
        highlight={'throttle-deadzone':(-dz,dz),'hosas-saturation':(-sat,sat)}.get(focused)
    else:
        zones=[(-1.,-dz,'SLOWER'),(-dz,dz,'HOLD'),(dz,1.,'FASTER')]
        highlight={'throttle-deadzone':(-dz,dz)}.get(focused)
    markers=None if raw is None else {'input':bipolar(raw,values['throttle-inverted'])}
    if markers is not None and live.get('throttle-target') is not None:markers['target']=live['throttle-target']
    return {'range':(-1.,1.),'zones':[z for z in zones if z[0]<z[1]],'highlight':highlight,'markers':markers}


def bindable(action_id):
    """Actions the release runtime delivers today: live mod actions, the game's own actions and keyboard/mouse output."""
    a=hotas_buttons.action(action_id)
    if a is not None and a.id=='mod.gear' and not manual_landing.ENABLED:return False  # manual landing off (user 2026-10-25)
    return a is not None and (a.id in LIVE_MOD_ACTIONS or a.lane in ('key','mouse','native'))


def _action_rows(action_id,label,help_text,b,device_names,has_modifier=False):
    """One row per action (user 2026-10-16: less clutter). Behaviour is the action's default; the
    layer comes from capture (shift held while pressing), and pressing the bound button again clears."""
    value=hotas_buttons.describe_input(b['token'] if b else None,device_names)
    if b and b['layer']=='shift':value+='  + shift'
    how=' Select, then press a button or hat direction'+(' (hold shift for the shift layer)' if has_modifier else '')+'. Press the bound button again to clear.'
    return [Row('binding','button-bind:'+action_id,label,help_text+how,value=value)]


CURSOR_STATES={'on':'STICK','flight':'IN FLIGHT, OFF','off':'OFF','key output off':'OFF','unfocused':'OFF',
               'hotas menu':'OFF IN THIS MENU','no frontend flag':'NO MENU SIGNAL'}
GAME_PATH_STATES={'direct':'SENDING: GAME ACTIONS','keys':'SENDING: KEYS','fallback':'GAME ACTIONS UNAVAILABLE: SENDING KEYS'}
KEY_OUTPUT_STATES={'unqualified':'OFF: TURN ON THE SWITCH ABOVE','unfocused':'WAITING: NMS NOT FOCUSED','active':'ON','idle':'ON'}


def _input_name(token,layer=None,device_names=None):
    return hotas_buttons.describe_input(token,device_names)+('  + shift' if layer=='shift' else '')


def button_pane(buttons,device_names=None,modal=None):
    """The Buttons page's pane (T122, user 2026-11-13: "do binding collision reconciliation on the right ... instead of
    writing it inline ... keep the main right pane's lines in the same order/position"). Drawn by
    hotas_draw.MeterPainter.side_panel over the game's description panel, and only while it has something that panel
    doesn't: states capture (what the page is listening for) and conflict (what the button is bound to, and the
    choices). Idle is empty and nothing is drawn (user 2026-11-13, after seeing an always-on pane in game: "they
    overlap existing descriptions"). options: (what to do, what it does); nothing here is clickable."""
    buttons=buttons or {};modifier=buttons.get('modifier');bound={b['action']:b for b in buttons.get('bindings',())}
    pane={'kind':'side-panel','state':'idle','title':'','lines':[],'options':[],'footer':None}
    capture=(modal or {}).get('capture');conflict=(modal or {}).get('conflict')
    if capture:
        pane.update(state='capture',footer=f'Stops listening after {CAPTURE_SECONDS} seconds.')
        if capture.get('key'):
            pane['title']='ADD CUSTOM KEY'
            pane['options']=[('PRESS A KEYBOARD KEY','the key your button will send. Then press the button.')]
        elif capture.get('modifier'):
            pane['title']='SETTING: SHIFT BUTTON'
            pane['lines']=['Set now: '+_input_name(modifier,None,device_names)] if modifier else ['Not set yet.']
            pane['options']=[('PRESS A BUTTON OR HAT','make it the shift button')]
            if modifier:pane['options'].append(('PRESS IT AGAIN, OR DELETE','clear the shift button'))
        else:
            action_id=capture['action'];b=bound.get(action_id);title=_action_title(action_id)
            pane['title']='BINDING: '+title.upper()
            pane['lines']=['Bound now: '+_input_name(b['token'],b['layer'],device_names)] if b else ['Not bound yet.']
            pane['options']=[('PRESS A BUTTON OR HAT',f'bind it to {title}')]
            if modifier:pane['options'].append(('HOLD SHIFT AND PRESS','bind it on the shift layer'))
            if b:pane['options'].append(('PRESS THE BOUND BUTTON AGAIN, OR DELETE','clear this binding'))
        pane['options'].append(('SELECT ANOTHER BINDING','cancel'))
    elif conflict:
        c=conflict;shift_owner=c['owner']=='modifier';owner=_action_title(c['owner'])
        target='the shift button' if c.get('modifier') else _action_title(c['action'])
        pane.update(state='conflict',
                    title=_input_name(c['token'],c.get('layer'),device_names).upper()+(' IS THE SHIFT BUTTON' if shift_owner else ' IS ALREADY BOUND'),
                    footer=f"No answer in {CONFIRM_TIMEOUT:.0f} seconds keeps it {'as' if shift_owner else 'on'} {owner}.")
        pane['lines']=['Bound to: '+owner] if not shift_owner else []
        pane['lines'].append(('Setting: ' if c.get('modifier') else 'Binding: ')+target)
        left='No shift button is left set.' if shift_owner else f'{owner} is left unbound.'
        pane['options']=[('PRESS IT AGAIN',(f'make it the shift button. {left}' if c.get('modifier') else f'move it to {target}. {left}'))]
        if modifier and not c.get('modifier') and not shift_owner and c.get('layer','normal')=='normal':
            pane['options'].append(('HOLD SHIFT AND PRESS IT',f'put {target} on its shift layer and keep both'))
        pane['options'].append(('PRESS ANOTHER BUTTON','make that the shift button instead' if c.get('modifier') else f'bind that to {target} instead'))
        pane['options'].append(('DELETE, OR SELECT ANOTHER BINDING',f"keep it {'as' if shift_owner else 'on'} {owner}"))
    return pane


# Pages with a pane (T122): route -> content(context), context {'buttons','device_names','modal','values',
# 'editing_class'}. The pane has no row of its own: build_page hangs it on the page's first header, whose native
# row tells the runtime where the list is on screen, so the list is exactly what it would be without a pane. A pane
# is content only ({'kind':'side-panel','state','title','lines','options','footer'}); state 'idle' draws nothing.
# PANE_ROUTES (above) is separate: the pages whose binding prompts use their pane.
PANES={'buttons':lambda c:button_pane(c['buttons'],c['device_names'],c['modal'])}


def button_rows(buttons,values,device_names=None,live=None):
    """Buttons page (T61). buttons: {'bindings': [...], 'modifier': token or None}."""
    bound={b['action']:b for b in buttons.get('bindings',())}
    modifier=buttons.get('modifier')
    # Shift first: it is held while binding everything below.
    rows=[Row('header','buttons-modifier-header','SHIFT BUTTON'),
          Row('binding','button-modifier','Shift button','Hold it while binding to put a binding on the shift layer, so one button or hat can carry two actions. Press the bound button again to clear.',
              value=hotas_buttons.describe_input(modifier,device_names)),
          Row('header','buttons-flight-header','FLIGHT')]
    for a in hotas_buttons.ACTIONS:
        if a.group!='flight' or a.id in HEAD_ACTIONS or a.id in COMBAT_ACTIONS:continue
        if a.id=='mod.gear' and not manual_landing.ENABLED:continue  # manual landing off (user 2026-10-25)
        if a.id not in LIVE_MOD_ACTIONS:
            rows.append(Row('button','button-bind:'+a.id,a.label,a.help+' Not part of this runtime yet.',enabled=False));continue
        rows+=_action_rows(a.id,a.label,a.help,bound.get(a.id),device_names,modifier is not None)
        if a.id=='mod.parking-brake':rows+=_visible_rows(('parking-brake-mode',),values)  # T106: latched or hold
        if a.id=='mod.eject':rows+=_visible_rows(('eject-hold-time',),values)  # T93: this action's hold
    # T59 (user 2026-10-28): one row per game control; Button output picks the game action or the key for all of them.
    rows.append(Row('header','buttons-game-header','GAME CONTROLS'))
    rows.append(control_row(BY_ID['button-output'],values))
    path=((live or {}).get('key-output') or {}).get('path')
    if path:rows.append(Row('header','buttons-path',GAME_PATH_STATES.get(path,str(path).upper())))
    for group,presets in hotas_buttons.GAME_GROUPS:
        rows.append(Row('header','buttons-preset-'+group.lower().replace(' ','-'),group))
        for action_id,label in presets:
            rows+=_action_rows(action_id,label,"Presses the game's own action, or sends this key (Button output).",bound.get(action_id),device_names,modifier is not None)
    rows.append(Row('header','buttons-key-header','KEYBOARD & MOUSE'))
    if (live or {}).get('vr'):  # T125 (user 2026-11-13: 'No Man's Sky natively disables keyboard/mouse input in VR')
        rows.append(Row('header','buttons-vr-keys',"VR: THE GAME TAKES NO KEYBOARD OR MOUSE. THE ROWS ABOVE PRESS THE GAME'S OWN ACTIONS; KEY ROWS BELOW DO NOTHING"))
    rows.append(control_row(BY_ID['key-output-enabled'],values))
    status=(live or {}).get('key-output')
    if status:
        text='KEY OUTPUT: '+KEY_OUTPUT_STATES.get(status['output'],str(status['output']).upper())
        if status.get('cursor'):text+='  CURSOR: '+CURSOR_STATES.get(status['cursor'],str(status['cursor']).upper())
        if status.get('held'):text+='  SENDING: '+', '.join(_action_title(a) for a in status['held'])
        if status.get('send_failures'):text+=f"  SENDINPUT FAILURES: {status['send_failures']}"
        rows.append(Row('header','buttons-key-status',text))
    for group,presets in hotas_buttons.KEY_PRESETS:
        rows.append(Row('header','buttons-preset-'+group.lower().replace(' ','-'),group))
        if group=='DIALOGS & MENUS':rows+=_visible_rows(('cursor-stick-enabled','cursor-speed','cursor-invert-y'),values)
        for action_id,label in presets:
            rows+=_action_rows(action_id,label,'Sends this key to NMS while NMS has focus.',bound.get(action_id),device_names,modifier is not None)
    rows.append(Row('header','buttons-custom-header','CUSTOM KEYS'))
    for b in buttons.get('bindings',()):
        if b['action'].startswith(('key.','mouse.')) and b['action'] not in hotas_buttons.PRESET_ROWS:
            rows+=_action_rows(b['action'],_action_title(b['action']),'Sends this key to NMS while NMS has focus.',b,device_names,modifier is not None)
    rows.append(Row('button','button-add-key','Add custom key','Press a keyboard key, then the joystick button that should send it.'))
    return rows


# T112 Keyboard page (D26): the flight keys, then the game actions they press. Labels name the function, not a key.
KEYBOARD_FLIGHT=(('mod.thrust-forward','Thrust forward'),('mod.thrust-back','Thrust back'),('mod.strafe-left','Strafe left'),
                 ('mod.strafe-right','Strafe right'),('mod.strafe-up','Strafe up'),('mod.strafe-down','Strafe down'),
                 ('ship.roll-left','Roll left'),('ship.roll-right','Roll right'),('mod.boost','Sultan boost'),
                 ('mod.parking-brake','Parking brake'),('key.0x45:land','Land'),('mod.gear','Landing gear'),('mod.vanilla-mode','Vanilla mode'))
KEYBOARD_GAME=(('key.0x20','Pulse drive / warp to star'),('key.0x43','Scan'),('key.0x45','Interact / hold prompts'),
               ('key.0x45:exit','Exit ship (hold)'),('key.0x25','Quick menu left'),('key.0x27','Quick menu right'))


# The mod's other actions (user 2026-10-30: "bind our other specialized actions ... to the keyboard"), unbound by default.
KEYBOARD_MORE=(('keyboard-trim-header','TRIM',(('mod.trim-up','Trim up'),('mod.trim-down','Trim down'),('mod.trim-hover','Trim to hover'),
                                                ('mod.trim-reset','Trim reset'))),
               ('keyboard-model-header','FLIGHT MODEL AND LEVER',(('mod.flight-model-next','Next flight model'),
                                                                  ('mod.flight-model-toggle','Flight model toggle'),
                                                                  ('mod.lever-mode-toggle','Lever: speed / thrust'),
                                                                  ('mod.coupled-toggle','Coupled flight on/off'))),
               ('keyboard-head-header','HEAD TRACKING',(('mod.head-tracking-toggle','Head tracking on/off'),('mod.head-recentre','Recentre head tracking'),
                                                        ('mod.head-tracking-on','Head tracking on'),('mod.head-tracking-off','Head tracking off'))),
               ('keyboard-combat-header','COMBAT',(('mod.pip-toggle','Switch lead / lag pip'),)),
               ('keyboard-ship-header','SHIP',(('mod.power-next','Power: next mode'),('mod.power-previous','Power: previous mode'),
                                               ('mod.power-balanced','Power: balanced'),('mod.power-weapons','Power: weapons'),
                                               ('mod.power-engines','Power: engines'),('mod.power-shields','Power: shields'),
                                               ('mod.eject','Eject (hold)'))),
               ('keyboard-vr-header','VR',(('mod.vr-recentre','Recentre VR view'),)))
KEYBOARD_SECTIONS=(('keyboard-flight-header','FLIGHT',KEYBOARD_FLIGHT),('keyboard-game-header','GAME ACTIONS',KEYBOARD_GAME))+KEYBOARD_MORE
KEYBOARD_ALL=tuple(row for _,_,actions in KEYBOARD_SECTIONS for row in actions)


def keyboard_rows(keyboard,values,live=None):
    """Keyboard page (T112). keyboard: the stored keyboard bindings; live['game-keys']: {vk: labels} the game uses
    while you fly, with the player's own remaps (keys on it are marked), or None when the game's file is unreadable."""
    live=live or {};bound={b['action']:b for b in keyboard};game=live.get('game-keys')
    rows=[control_row(BY_ID['keyboard-flight-enabled'],values),control_row(BY_ID['keyboard-minor-warning'],values)]
    # The layout diagram (user 2026-10-30: a two-panel page): drawn beside the list by hotas_draw.MeterPainter.keyboard_panel,
    # anchored on this row, which shows a caption.
    remaps=live.get('game-remaps')
    if remaps is not None:
        rows.append(Row('meter','keyboard-layout','',meter={'kind':'keyboard-panel','caption':'KEYBOARD LAYOUT: BESIDE THIS LIST',
                                                           'rows':keyboard_layout.rows(keyboard,remaps)}))
    if values.get('button-output')!='direct':
        rows.append(Row('header','keyboard-output','GAME ACTIONS NEED BUTTON OUTPUT: GAME ACTIONS (BUTTONS PAGE)'))
    def vk(action_id):
        b=bound.get(action_id);return int(b['token'][-2:],16) if b else None
    clashes={vk(a) for a,_ in KEYBOARD_ALL if bindable(a) and game and vk(a) in game}
    remaps_now=live.get('game-remaps')
    paused=keyboard_layout.clashes(keyboard,remaps_now) if values.get('keyboard-flight-enabled') and remaps_now is not None else []
    if paused:rows.append(Row('header','keyboard-paused',f"KEYBOARD FLIGHT PAUSED: {len(paused)} KEYS ARE STILL THE GAME'S FLIGHT KEYS. MOVE THE GAME'S SHIP KEYS"))
    minor=keyboard_layout.minor_overlaps(keyboard,remaps_now) if values.get('keyboard-flight-enabled') and remaps_now is not None else []
    if minor:rows.append(Row('header','keyboard-minor',f"MINOR OVERLAPS, ALLOWED: {' '.join(minor)}"))
    if game is None:rows.append(Row('header','keyboard-collisions',"COULDN'T READ THE GAME'S KEY BINDINGS"))
    elif clashes:
        rows.append(Row('header','keyboard-collisions',f'THE GAME STILL USES {len(clashes)} OF THESE KEYS IN THE SHIP: '
                        'MOVE ITS SHIP KEYS IN ITS CONTROLS (MARKED BELOW)'))
    else:rows.append(Row('header','keyboard-collisions','NO CLASHES WITH THE GAME\'S SHIP KEYS'))
    rows.append(Row('header','keyboard-experimental',"EXPERIMENTAL: THE GAME'S SHIP KEYS MOVE TO THE RIGHT AS A FALLBACK, NOT REMOVED"))
    # Ditch at sea (T93) with keys (user 2026-10-30): the Telemetry purge holds the throttle in a band, which on/off keys
    # can't; Gates suits taps. Pointed at, not switched: the setting stays the player's.
    if values.get('keyboard-flight-enabled') and values.get('air-ditch') and values.get('air-purge-style')=='telemetry':
        rows.append(Row('header','keyboard-purge',"DITCH AT SEA WITH KEYS: SET PURGE STYLE TO GATES (SHIP DAMAGE PAGE)"))
    # Take-off is the game's own launch, read from its Thrust binding (user 2026-10-30): name the key it is on now.
    remaps=live.get('game-remaps')
    if remaps is not None:
        thrust=keyboard_layout.thrust_key(remaps)
        if thrust:rows.append(Row('header','keyboard-launch',f"TO LAUNCH WHEN LANDED, HOLD THE GAME'S THRUST KEY: {thrust.upper()}"))
    moved=live.get('game-keys-moved')
    rows.append(Row('button','keyboard-move-game-keys',"Move the game's ship keys",
                    "Moves the game's own ship keys that sit on this layout to the right of the keyboard: Thrust I, Brake K, "
                    "Roll U and O, Boost Right Shift, Pulse N, Land Home, Exit End, Combat follow Page Up and Page Down, Tag "
                    "marker Insert, Scan Delete, quick menu left and right Z and C. Then press Apply in the game's options, as "
                    "after changing a binding yourself, and the game saves them. To undo: Reset to Default in the game's Controls.",
                    enabled=live.get('game-rebind')=='ready',
                    suffix={'done':'done','staged':"press the game's Apply"}.get(live.get('game-rebind'))))
    if moved:rows.append(Row('header','keyboard-moved',moved))
    elif live.get('game-rebind')=='done':rows.append(Row('header','keyboard-moved',"THE GAME'S SHIP KEYS ARE ALREADY MOVED"))
    elif live.get('game-rebind')=='staged':rows.append(Row('header','keyboard-moved',"READY: PRESS APPLY IN THE GAME'S OPTIONS TO SAVE"))
    how=' Select, then press a key. Clear on the prompt unbinds it.'
    for header,section,actions in KEYBOARD_SECTIONS:
        rows.append(Row('header',header,section))
        for action_id,label in actions:
            if not bindable(action_id):continue
            a=hotas_buttons.action(action_id);b=bound.get(action_id);k=vk(action_id)
            value=hotas_buttons.describe_input(b['token'] if b else None)
            if game and k in game:value+=f'  (game: {game[k]})'
            help_text=a.help if a.lane=='mod' or action_id.startswith('ship.') else "Presses the game's own action (Button output: game actions)."
            rows.append(Row('binding','key-bind:'+action_id,label,help_text+how,value=value))
    return rows


HEAD_SOURCE_STATES={'off':'OFF','waiting':'WAITING FOR OPENTRACK (FREETRACK 2.0 ENHANCED OUTPUT)','connected':'OPENTRACK CONNECTED',
                    'stale':'OPENTRACK STOPPED SENDING','invalid':'OPENTRACK DATA INVALID'}
HEAD_CAMERA_STATES={'off':'NATIVE (HEAD TRACKING OFF)','applied':'HEAD TRACKING','frontend':'NATIVE WHILE A MENU OR MAP IS OPEN',
                    'pilot_stale':'NATIVE, NOT FLYING','pilot_inactive':'NATIVE, NOT FLYING','behaviour':'NATIVE, NOT COCKPIT VIEW',
                    'config':'NATIVE, NOT COCKPIT VIEW','no_pose':'NATIVE, WAITING FOR A HEAD POSE','expired':'NATIVE, HEAD POSE TOO OLD',
                    'stale':'NATIVE, HEAD POSE TOO OLD','ramp':'RETURNING TO HEAD TRACKING','changed':'HEAD TRACKING',
                    'output_alias':'NATIVE, UNEXPECTED CAMERA CALL','error':'NATIVE AFTER A CAMERA ERROR','faulted':'OFF AFTER REPEATED ERRORS',
                    'waiting':'NATIVE, WAITING FOR COCKPIT VIEW'}


EXO_STATES={'answered':'WORKING: YOUR AXES AND BUTTONS REACH THE EXOCRAFT','ready':'READY: GET IN AN EXOCRAFT AND MOVE A BOUND AXIS',
            'unavailable':'UNAVAILABLE ON THIS BUILD (SEE LOG)','off':'OFF'}


def exocraft_rows(values,live=None,buttons=None,device_names=None,focused=None):
    """Exocraft page (user 2026-10-28): the switch, then steering, throttle, brake and the exocraft's own buttons.
    Bindings here act only while you drive, so they may share axes and buttons with flight."""
    rows=_visible_rows(['exo-enabled'],values)
    if not values['exo-enabled']:return rows
    state=(live or {}).get('exocraft')
    if state:rows.append(Row('header','exo-live','EXOCRAFT: '+EXO_STATES.get(state,str(state).upper())))
    rows.append(Row('header','exo-steer-header','STEERING'))
    steer=_visible_rows([c.id for c in EXO_CONTROLS if c.id=='bind-exo-steer-axis' or c.id.startswith('exo-steer-')],values,device_names)
    rows+=[steer[0],Row('meter','exo-steer-meter','',meter=axis_meter('exo-steer',values,live,focused))]+steer[1:]
    rows.append(Row('header','exo-throttle-header','THROTTLE'))
    rows+=_visible_rows(['bind-exo-throttle-axis','exo-throttle-style','exo-throttle-inverted','exo-throttle-deadzone'],values,device_names)
    rows.append(Row('header','exo-brake-header','BRAKE / REVERSE'))
    rows+=_visible_rows(['bind-exo-brake-axis','exo-brake-inverted','exo-brake-deadzone'],values,device_names)
    for channel,title in EXO_LOOK:
        rows.append(Row('header',f'{channel}-header',title.upper()))
        look=_visible_rows([c.id for c in EXO_CONTROLS if c.id==f'bind-{channel}-axis' or c.id.startswith(channel+'-')],values,device_names)
        rows+=[look[0],Row('meter',f'{channel}-meter','',meter=axis_meter(channel,values,live,focused))]+look[1:]
    rows.append(Row('header','exo-buttons-header','EXOCRAFT BUTTONS'))
    buttons=buttons or {};bound={b['action']:b for b in buttons.get('bindings',())}
    for action_id in hotas_buttons.EXO_ACTIONS:
        a=hotas_buttons.action(action_id)
        rows+=_action_rows(action_id,a.label,(a.help+' ' if a.help else '')+"The game's own exocraft action, while you drive. A button may also carry a flight binding; while you drive, this one wins.",
                           bound.get(action_id),device_names,buttons.get('modifier') is not None)
    return rows


def head_rows(values,live=None,buttons=None,device_names=None):
    """Head Tracking page: switch, recentre, stick bindings, shaping for all axes then each axis, then the live readout."""
    rows=_visible_rows(['head-tracking-enabled'],values)
    rows.append(Row('button','head-recentre','Recentre now','Take your current head pose as straight ahead.'))
    rows.append(Row('header','head-bindings-header','STICK BUTTONS'))
    buttons=buttons or {};bound={b['action']:b for b in buttons.get('bindings',())}
    for action_id in HEAD_ACTIONS:
        a=hotas_buttons.action(action_id)
        rows+=_action_rows(action_id,a.label,a.help,bound.get(action_id),device_names,buttons.get('modifier') is not None)
    rows.append(Row('header','head-all-header','ALL AXES'))
    rows+=_visible_rows(['head-deadzone','head-smoothing'],values)
    for axis in ('yaw','pitch','roll'):
        rows.append(Row('header',f'head-{axis}-header',axis.upper()))
        rows+=_visible_rows([f'head-{axis}-scale',f'head-{axis}-inverted'],values)
    rows.append(Row('header','head-live-header','LIVE'))
    head=(live or {}).get('head')
    if not head:
        rows.append(Row('header','head-no-live','HEAD TRACKING READOUT UNAVAILABLE'));return rows
    rows.append(Row('header','head-source','SOURCE: '+HEAD_SOURCE_STATES.get(head.get('source'),str(head.get('source')).upper())))
    rows.append(Row('header','head-camera','CAMERA: '+HEAD_CAMERA_STATES.get(head.get('camera'),str(head.get('camera')).upper())))
    command=head.get('command') or (0.,0.,0.)
    for axis,value in zip(('Yaw','Pitch','Roll'),command):
        rows.append(Row('readout','head-live-'+axis.lower(),'Head '+axis.lower(),value=value,suffix=' deg'))
    return rows


def _action_title(action_id):
    if action_id=='modifier':return 'the shift button'
    if action_id in hotas_buttons.PRESET_LABELS:return hotas_buttons.PRESET_LABELS[action_id]
    a=hotas_buttons.action(action_id)
    return a.label if a else action_id


def terrain_rows(values,live):
    """T107 status line under the terrain rows, only while the switch is on and something needs saying."""
    if not values.get('terrain-lookahead'):return []
    state=live.get('state')
    if state=='unavailable':return [Row('header','terrain-lookahead-live','TERRAIN LOOK-AHEAD: NOT AVAILABLE ON THIS GAME BUILD')]
    if state=='error':return [Row('header','terrain-lookahead-live','TERRAIN LOOK-AHEAD: OFF AFTER AN ERROR (SEE LOG)')]
    if 'unavailable' in (live.get('budgets'),live.get('fade')):
        return [Row('header','terrain-lookahead-live','TERRAIN LOOK-AHEAD: SOME VALUES CHANGED BY ANOTHER MOD')]
    return []


def _visible_rows(ids,values,device_names=None):
    return [control_row(BY_ID[i],values,device_names) for i in ids if is_visible(BY_ID[i],values)]


def throttle_controls():
    """The throttle section of Flight Axes (its own page until 2026-10-24: user found it confusing apart)."""
    return [c.id for c in CONTROLS if c.id in ('throttle-style','bind-throttle-axis','throttle-inverted','hosas-stick-mode','cruise-detent-enabled') or c.id.startswith(('throttle-','hosas-','rate-throttle-','lever-'))]


def route_controls(route):
    # vr-crosshair sits here, not on the HUD page: that page is Sultan only, and the crosshair is for every flight model
    # (the game's own VR crosshair needs a hand on the in-world stick, which a HOTAS pilot never has).
    if route=='flight-model':return ['flight-controls-enabled','vr-experimental','vr-flat-input','vr-desk-input','vr-menu-pointer','vr-menu-mouse','vr-quick-menu-hud','vr-crosshair','flight-model','sultan-coupled','sultan-power-modes','sultan-engine-audio']
    if route=='flight-axes':
        return (['turn-rate-scale','strafe-authority','launch-control']+[c.id for c in CONTROLS if any(c.id==f'bind-{ch}-axis' or c.id.startswith(ch+'-') for ch,_ in AXIS_CHANNELS)]
                +throttle_controls())
    if route=='hud':return list(HUD_CONTROLS)
    if route=='g-force':return list(G_CONTROLS)
    if route=='combat':return list(AIMING_CONTROLS+AI_CONTROLS)
    if route=='keyboard':return ['keyboard-flight-enabled','keyboard-minor-warning']
    if route=='buttons':return ['button-output','key-output-enabled','cursor-stick-enabled','cursor-speed','cursor-invert-y','parking-brake-mode','eject-hold-time']
    if route=='flight-tuning':return [c.id for c in PROFILE_CONTROLS if c.id[len('tuning-'):] not in AIR_STYLE_KEYS]
    if route=='atmosphere':return ['atmosphere-model']+['tuning-'+k for k in AIR_STYLE_KEYS]+[c.id for c in AIR_CONTROLS+LANDING_CONTROLS]
    if route=='turbulence':return [c.id for c in TURBULENCE_CONTROLS]
    if route=='damage':return [c.id for c in DAMAGE_CONTROLS]
    if route=='visuals':return [c.id for c in VISUAL_CONTROLS]
    if route=='head-tracking':return [c.id for c in HEAD_CONTROLS]
    if route=='exocraft':return [c.id for c in EXO_CONTROLS]
    return []


TUNING_HELP=("Which tuning this class flies. Sultan's is built in and always there to go back to. Others are files named "
             "<Class>_<Name>.json in the flight-tunings folder; add one and it appears here. Your edits show as (edited) until saved.")


def tuning_rows(tuning):
    """Named flight tunings (2026-10-22): the Tuning choice for the edited class, plus a file error if one failed."""
    names=list(tuning['names']);selected=tuning['selected']
    if selected not in names:names.append(selected)  # its file was removed or renamed; the profile stays loaded
    labels=tuple(n+(' (edited)' if n==selected and tuning['edited'] else '')+('' if n in tuning['names'] else ' (file missing)')
                 for n in names)
    rows=[Row('select','flight-tuning-select','Tuning',TUNING_HELP,value=names.index(selected),options=labels)]
    if tuning.get('error'):rows.append(Row('header','flight-tuning-error','TUNING NOT LOADED: '+tuning['error'].upper()))
    return rows


def _throttle_rows(values,live,focused,device_names):
    """Flight Axes' THROTTLE section: style and binding, the meter, behaviour, then the lever zones."""
    rows=[Row('header','throttle-header','THROTTLE')]
    if values['flight-model']=='sultan' and values['throttle-style']=='hosas':
        rows.append(Row('header','signed-thrust-help','CENTRE COASTS / PULL FOR RETRO'))
    rows+=_visible_rows(['throttle-style','bind-throttle-axis'],values,device_names)
    rows.append(Row('meter','throttle-meter','',meter=throttle_meter(values,live,focused)))
    rows+=_visible_rows([i for i in throttle_controls() if i not in ('throttle-style','bind-throttle-axis') and i not in LEVER_ORDER],values)
    lever=_visible_rows(LEVER_ORDER,values)
    if lever:rows+=[lever[0],Row('header','lever-zones-header','LEVER ZONES')]+lever[1:]
    return rows


def build_page(route,values,live=None,focused=None,modal=None,device_names=None,editing_class=4,buttons=None,tuning=None):
    """Rows for route. live: calibrated units by channel ('pitch', ..., 'throttle'), None = no data."""
    # T125 (first VR flight 2026-11-13: "my sticks have no authority", with Experimental VR off): say so where the player looks.
    vr_off=(live or {}).get('vr')=='off'
    if route==ROOT:
        rows=[Row('header','vr-off-root','VR: HOTAS FLIGHT IS OFF. FLIGHT MODEL > EXPERIMENTAL VR TURNS IT ON')] if vr_off else []
        rows+=[Row('button',f'open-{r}',t,reason or '',enabled=reason is None) for r,t,reason in ROUTES if r not in SULTAN_ROUTES or values['flight-model']=='sultan']
        rows.append(Row('button','support-bundle','Save support bundle',SUPPORT_HELP))
        if (live or {}).get('vr'):rows.append(Row('button','vr-test-report','Save VR test report',VR_REPORT_HELP))  # T125
        return Page(ROOT,ROUTE_TITLES[ROOT],rows,modal)
    rows=[]
    if route=='flight-model':
        if vr_off:rows.append(Row('header','vr-off-flight-model','VR: HOTAS FLIGHT IS OFF UNTIL EXPERIMENTAL VR IS ON'))
        rows+=_visible_rows(route_controls(route),values)
    elif route=='hud':
        for title,keys in HUD_GROUPS:
            section=_visible_rows(keys,values)
            if section and title:rows.append(Row('header','hud-'+keys[0]+'-header',title))
            rows+=section
    elif route=='g-force':
        rows+=_visible_rows(route_controls(route),values)
        g=(live or {}).get('g')
        if g and values['g-effects-enabled']:
            # Coarse steps: native labels are pooled strings, so a per-frame exact value would leak them.
            rows.append(Row('header','g-live','G: '+('BLACKED OUT' if g.get('out') else f"STRAIN {5*round(20*g.get('strain',0.))}%")+
                            ('' if g.get('installed') else '  (NATIVE EFFECT NOT INSTALLED: '+str(g.get('reason','')).upper()+')')))
    elif route=='combat':
        rows.append(Row('header','aiming-header','AIMING PIP'))
        rows+=_visible_rows(PIP_CONTROLS,values)
        bindings=buttons or {};bound={b['action']:b for b in bindings.get('bindings',())}
        for action_id in COMBAT_ACTIONS:
            a=hotas_buttons.action(action_id)
            rows+=_action_rows(action_id,a.label,a.help,bound.get(action_id),device_names,bindings.get('modifier') is not None)
        slowdown=_visible_rows(AIM_SLOWDOWN_CONTROLS,values)
        if slowdown:rows+=[Row('header','aim-slowdown-header','AIM SLOWDOWN')]+slowdown
        ai=(live or {}).get('ai-pilots');combat=(live or {}).get('npc-combat');aim=(live or {}).get('ai-aim')
        for header_id,title,keys in AI_SECTIONS:
            section=_visible_rows(keys,values)
            if section or header_id=='ai-header':rows+=[Row('header',header_id,title)]+section
            # Each section's live status closes it.
            if header_id=='ai-header' and ai:rows.append(Row('header','ai-live','PILOTS: '+str(ai.get('state','unknown')).upper()))
            if header_id=='ai-aim-tuning-enabled-header' and aim and values.get('ai-aim-tuning-enabled'):
                rows.append(Row('header','ai-aim-live','AIM: '+str(aim.get('state','unknown')).upper()))
                if 'disruption' in aim:
                    rows.append(Row('header','ai-aim-disruption','LAST GUN AIM DISRUPTION: '+str(5*round(20*aim['disruption']))+'%'))
        if combat:rows.append(Row('header','npc-combat-live','BEAMS/SHIELDS: '+str(combat.get('state','unknown')).upper()))
    elif route=='flight-axes':
        rows+=_visible_rows(['turn-rate-scale','strafe-authority','launch-control'],values)
        ids=route_controls(route)
        # Stick axes, then the throttle, then the optional strafe axes.
        for channel,title in AXIS_CHANNELS:
            if channel=='strafe-lateral':rows+=_throttle_rows(values,live,focused,device_names)
            if channel.startswith('strafe') and not strafe_enabled(values):continue
            section=_visible_rows([i for i in ids if i==f'bind-{channel}-axis' or i.startswith(channel+'-')],values,device_names)
            rows.append(Row('header',f'{channel}-header',title.upper()))
            rows.append(section[0])  # binding row, then the meter directly under it
            rows.append(Row('meter',f'{channel}-meter','',meter=axis_meter(channel,values,live,focused)))
            rows+=section[1:]
    elif route=='flight-tuning':
        if values['flight-model']!='sultan':raise KeyError('Flight Tuning requires Sultan flight model')
        rows.append(Row('header','editing-class','Editing: '+SHIP_CLASSES[editing_class]))
        if editing_class==10:rows.append(Row('header','corvette-fallback','CORVETTE: WORK IN PROGRESS'))
        flown=(live or {}).get('ship-class')
        if type(flown) is int and flown not in SHIP_CLASSES and profile_class(flown)==editing_class:
            rows.append(Row('header','unknown-class',f'UNKNOWN SHIP CLASS {flown}: FLYING THE {SHIP_CLASSES[editing_class].upper()} PROFILE'))
        if tuning:
            # The tuning file's own actions sit with its picker, where "(edited)" shows.
            rows+=tuning_rows(tuning)
            builtin=tuning['selected']==SULTAN_TUNING
            rows.append(Row('button','flight-tuning-save','Save tuning',f"Write this class's profile to {tuning['selected']}'s file.",
                            enabled=not builtin,suffix="Sultan's is built in"))
            rows.append(Row('button','flight-tuning-save-new','Save as new tuning',
                            f"Write this class's profile to a new <Class>_Custom.json in {tuning['folder']} and select it. "
                            'Rename the file to rename the tuning; share the file to share the tuning.'))
        groups=(('THRUST',('acceleration-scale','forward-ratio','retro-ratio','lateral-ratio','up-ratio','down-ratio','jerk-limit')),
                ('SPEED',('speed-cap','speed-cap-multiplier','speed-hold-gain','accel-fade-exponent','brake-floor','momentum','overspeed-bleed-time')),
                ('ROTATION',('pitch-rate','yaw-rate','roll-rate','turn-response','additive-pitch-yaw','rotation-in-combat','auto-bank-on-yaw')),
                ('BOOST',('boost-enabled','boost-source','boost-multiplier','boost-heat-time','boost-cool-time','boost-cold-strength','boost-hot-zone','boost-relight-level')),
                ('PARKING BRAKE',('brake-strength','brake-override','settle-time','hold-threshold')))
        for group,keys in groups:
            rows.append(Row('header','tuning-group-'+keys[0],group))
            rows+=_visible_rows(['tuning-'+k for k in keys],values)
        rows.append(Row('header','tuning-readout-header','LIVE FLIGHT'))
        rotation=(live or {}).get('additive-rotation') or {}
        rotation_state=str(rotation.get('state','off')).upper()
        rotation_reason=str(rotation.get('reason','disabled for this ship class'))
        modes=str(rotation.get('mode') or '').split('+')
        rotation_title='CLASS ROTATION' if rotation.get('mode') and 'additive' not in modes else 'ADDITIVE PITCH/YAW'
        rows.append(Row('header','tuning-rotation-status',rotation_title+': '+rotation_state))
        rows.append(Row('header','tuning-rotation-reason',rotation_reason.upper()))
        native=rotation.get('native') or {}
        if 'override_applied' in native:
            applied=all(native.get(key)==1 for key in ('override_applied','admitted','fresh','qualified','complete'))
            applied_text='SHAPED' if 'additive' not in modes else 'ADDITIVE'
            rows.append(Row('header','tuning-rotation-native','NATIVE ROTATION: '+(applied_text if applied else 'FALLBACK')))
        state=(live or {}).get('newtonian') or {}
        if state:
            status='NEWTONIAN' if state.get('admitted') else 'NATIVE FALLBACK: '+str(state.get('reason','not admitted'))
            rows.append(Row('header','tuning-admission',status))
            rows.append(Row('header','tuning-command-state','COMMAND: '+str(state.get('command_state','unknown')).upper()))
            rows.append(Row('header','tuning-cap-state','SPEED CAP: '+('ACTIVE' if state.get('cap_active') else 'CLEAR')))
            if 'bleeding_overspeed' in state:
                rows.append(Row('header','tuning-bleed-state','OVERSPEED BLEED: '+('ACTIVE' if state['bleeding_overspeed'] else 'CLEAR')))
            if any(key in state for key in ('boost_active','boost_overheated','boost_heat')):
                boost_state=('OVERHEATED' if state.get('boost_overheated') else 'ACTIVE' if state.get('boost_active')
                             else 'READY' if values['tuning-boost-enabled'] else 'OFF')
                rows.append(Row('header','tuning-boost-state','BOOST: '+boost_state))
            if state.get('boost_heat') is not None:
                rows.append(Row('readout','tuning-live-boost-heat','Boost heat',value=100.*state['boost_heat'],suffix=' %'))
            if state.get('boost_multiplier') is not None:
                rows.append(Row('readout','tuning-live-boost-multiplier','Applied boost',value=state['boost_multiplier'],suffix='x'))
            rows.append(Row('header','tuning-parking-state','PARKING BRAKE: '+str(state.get('parking','off')).upper()))
            if state.get('speed') is not None:rows.append(Row('readout','tuning-live-speed','Actual speed',value=state['speed'],suffix=' u/s'))
            if state.get('forward_speed') is not None:rows.append(Row('readout','tuning-live-forward-speed','Actual forward speed',value=state['forward_speed'],suffix=' u/s'))
            if state.get('target_speed') is not None:rows.append(Row('readout','tuning-live-target','Forward target',value=state['target_speed'],suffix=' u/s'))
            port,up,forward=state.get('acceleration_body',(0.,0.,0.))  # row 0 is the pilot's left
            for axis,value in zip(('Lateral','Vertical','Forward'),(-port,up,forward)):
                rows.append(Row('readout','tuning-live-'+axis.lower(),axis+' acceleration',value=value,suffix=' u/s²'))
        else:rows.append(Row('header','tuning-no-live','FLIGHT READOUT UNAVAILABLE'))
        rows.append(Row('header','tuning-actions-header','CLASS PROFILE'))
        rows.append(Row('button','flight-tuning-copy-all','Copy to all classes','Copy the currently edited profile into every flyable class. Revert restores the saved profiles.'))
    elif route=='atmosphere':
        if values['flight-model']!='sultan':raise KeyError('Atmosphere Flight requires Sultan flight model')
        rows+=_visible_rows(['atmosphere-model'],values)
        if values['atmosphere-model']=='sultan':
            rows.append(Row('header','air-planets-header','PLANETS (ALL CLASSES)'))
            rows+=_visible_rows([c.id for c in AIR_CONTROLS],values)
            if manual_landing.ENABLED:  # off for release (user 2026-10-25)
                rows.append(Row('header','landing-header','LANDING (ALL CLASSES)'))  # T101; Landing gear binds on Buttons
                rows+=_visible_rows([c.id for c in LANDING_CONTROLS],values)
            rows.append(Row('header','air-style-header','AIR STYLE: '+SHIP_CLASSES[editing_class].upper()))
            if editing_class not in AIR_CLASSES:
                rows.append(Row('header','air-style-native','NATIVE ATMOSPHERE FLIGHT FOR THIS CLASS (NOT QUALIFIED FOR SULTAN YET)'))
            for group,keys in AIR_STYLE_GROUPS:
                rows.append(Row('header','air-group-'+keys[0],group))
                rows+=_visible_rows(['tuning-'+k for k in keys],values)
            rows.append(Row('button','air-style-reset','Reset class air style',"Restore this class's air style. Space tuning and the planet settings stay."))
            rows.append(Row('header','air-live-header','LIVE AIR'))
            air=((live or {}).get('newtonian') or {}).get('planetary')
            if air:
                rows.append(Row('readout','air-live-altitude','Altitude above sea level',value=air['altitude'],suffix=' u'))
                rows.append(Row('readout','air-live-density','Air density',value=100.*air['density'],suffix=' %'))
                rows.append(Row('readout','air-live-engines','Engine efficiency',value=100.*air['engine_efficiency'],suffix=' %'))
                rows.append(Row('readout','air-live-gravity','Gravity',value=air['gravity'],suffix=' u/s²'))
                rows.append(Row('readout','air-live-drag','Drag',value=air['drag'],suffix=' u/s²'))
                rows.append(Row('readout','air-live-lift','Lift',value=air['lift'],suffix=' u/s²'))
                if 'overspeed' in air:  # past the terminal speed for this air (boost or dive)
                    rows.append(Row('readout','air-live-overspeed','Over terminal',value=100.*air['overspeed'],suffix=' %'))
                    rows.append(Row('readout','air-live-penalty','Air penalty',value=air.get('overspeed_multiplier',1.),suffix='x'))
                if air.get('water_owned'):
                    rows.append(Row('readout','air-live-submerged','Hull under water',value=100.*air['submerged'],suffix=' %'))
                if air.get('clearance') is not None:  # T101: the game's height above ground or sea
                    rows.append(Row('readout','air-live-clearance','Height above ground',value=air['clearance'],suffix=' u'))
                if air.get('gear'):
                    touchdown=(live or {}).get('touchdown')
                    rows.append(Row('header','air-live-gear','GEAR DOWN: HOVER MODE'+(f': {touchdown.upper()}' if touchdown else '')))
            else:rows.append(Row('header','air-live-none','NOT IN SULTAN PLANETARY FLIGHT'))
            rotation=(live or {}).get('additive-rotation') or {}
            if rotation.get('air_authority') is not None:  # T92: pitch/yaw rate share left by the air
                rows.append(Row('header','air-live-nose',f"NOSE AUTHORITY: {round(100*rotation['air_authority'])}%"))
    elif route=='turbulence':
        if values['flight-model']!='sultan':raise KeyError("Gyurmak's Wind Turbulence requires Sultan flight model")
        if values['atmosphere-model']!='sultan':
            rows.append(Row('header','turbulence-needs-air','NEEDS SULTAN ATMOSPHERE FLIGHT (ATMOSPHERE FLIGHT PAGE)'))
        else:
            rows+=_visible_rows(['turbulence-enabled'],values)
            if values.get('turbulence-enabled'):
                rows.append(Row('header','turbulence-mode-header','STRENGTH AND MODE'))
                rows+=_visible_rows(['turbulence-storms-only','turbulence-test-storm','turbulence-strength'],values)
                rows.append(Row('header','turbulence-axes-header','AXIS AMPLITUDES'))
                rows+=_visible_rows(['turbulence-roll','turbulence-pitch','turbulence-yaw'],values)
                rows.append(Row('header','turbulence-storms-header','STORMS'))
                rows+=_visible_rows(['turbulence-storm-multiplier','turbulence-storm-roll-gust','turbulence-storm-pitch-gust','turbulence-storm-yaw-gust','turbulence-storm-ramp'],values)
            rows.append(Row('header','turbulence-live-header','LIVE TURBULENCE'))
            turb=(live or {}).get('turbulence')
            if turb:
                rows.append(Row('header','turbulence-live-state','STATUS: '+str(turb.get('state','off')).upper()))
                rows.append(Row('header','turbulence-live-weather','WEATHER: '+str(turb.get('storm_name','CALM'))+('' if turb.get('storm_verified',True) else '  (STORM READER UNAVAILABLE)')))
                if values.get('turbulence-enabled'):
                    rows.append(Row('readout','turbulence-live-storm-level','Storm level',value=100.*turb.get('storm_level',0.),suffix=' %'))
                    rows.append(Row('readout','turbulence-live-density','Air density',value=100.*turb.get('density',0.),suffix=' %'))
                    rows.append(Row('readout','turbulence-live-strength','Total strength',value=turb.get('total_strength',0.),suffix='x'))
            else:
                rows.append(Row('header','turbulence-live-none','TURBULENCE STATUS UNAVAILABLE'))
    elif route=='damage':
        # T94 crash damage (anywhere you can hit something), T93 ditch at sea (Sultan atmosphere flight only).
        rows.append(Row('header','damage-crash-header','CRASH DAMAGE'))
        rows+=_visible_rows(CRASH_CONTROLS,values)
        crash=(live or {}).get('crash-damage')
        if crash and values.get('crash-damage'):
            state='ACTIVE' if crash.get('enabled') else str(crash.get('state','waiting')).upper()
            rows.append(Row('header','damage-crash-live','CRASH DAMAGE: '+state))
            last_hit=crash_damage.format_last_hit(crash.get('last_hit'))
            if last_hit:rows.append(Row('header','damage-crash-last-hit',last_hit))
        rows.append(Row('header','damage-ditch-header','DITCH AT SEA'))
        ditch=_visible_rows(['air-ditch','air-ditch-speed','air-ditch-sink-rate','air-sink-speed','air-purge-style','air-purge-length','air-purge-difficulty'],values)
        rows+=ditch or [Row('header','damage-ditch-unavailable','NEEDS SULTAN ATMOSPHERE FLIGHT (ATMOSPHERE FLIGHT PAGE)')]
        # T95: what the ship sounds and looks like in trouble (ditch, crash).
        alarms=_visible_rows(ALARM_CONTROLS,values)
        if alarms:rows+=[Row('header','damage-alarms-header','ALARMS')]+alarms
        alarm_state=(live or {}).get('ship-alarms') or {}
        if alarm_state.get('unavailable'):rows.append(Row('header','damage-alarms-off','ALARMS UNAVAILABLE ON THIS BUILD'))
        # Ship condition (from a crash or a ditch) closes the page, as live readouts do elsewhere.
        air=((live or {}).get('newtonian') or {}).get('planetary') or {}
        condition=air.get('condition','intact');purge=air.get('purge')
        if condition=='wrecked':rows.append(Row('header','damage-live-condition','WRECKED: HULL FAILED, EJECT'))
        elif condition!='intact':
            remaining=air.get('restart_in')
            rows.append(Row('header','damage-live-condition','ENGINES OUT'+(f": PURGE {purge['stage']} {round(100*purge['progress'])}%" if purge
                                                                          else '' if remaining is None else f': RESTART IN {math.ceil(remaining)} S')))
        if air.get('hull') is not None and air['hull']<1.:
            rows.append(Row('header','damage-live-hull',f"HULL {round(100*air['hull'])}%"))
    elif route=='visuals':
        rows+=_visible_rows(['black-space'],values)
        sky=(live or {}).get('black-space') or {}
        if values.get('black-space') and sky.get('state') in ('waiting','unavailable','error'):
            rows.append(Row('header','black-space-live',{'waiting':'BLACK SPACE: WAITING FOR THE GAME',
                                                         'unavailable':'BLACK SPACE: SKY CHANGED BY ANOTHER MOD OR BUILD',
                                                         'error':'BLACK SPACE: OFF AFTER AN ERROR (SEE LOG)'}[sky['state']]))
        elif values.get('black-space') and sky.get('palettes')=='unavailable':
            rows.append(Row('header','black-space-live','BLACK SPACE: COLOURS CHANGED BY ANOTHER MOD OR BUILD'))
        rows+=_visible_rows([i for i in route_controls(route) if i!='black-space'],values)
        rows+=terrain_rows(values,(live or {}).get('terrain-lookahead') or {})
    elif route=='buttons':
        rows+=button_rows(buttons or {},values,device_names,live)
    elif route=='keyboard':
        rows+=keyboard_rows((buttons or {}).get('keyboard',()),values,live)
    elif route=='head-tracking':
        rows+=head_rows(values,live,buttons,device_names)
    elif route=='exocraft':
        rows+=exocraft_rows(values,live,buttons,device_names,focused)
    else:
        raise KeyError(route)
    rows+=_footer(route)
    if route=='flight-tuning':rows[-1].label='Reset class';rows[-1].help='Restore the starting profile for the class you are flying.'
    if route=='keyboard':rows[-1].label='Reset keyboard layout';rows[-1].help='Put every key back on the default layout. Revert restores the saved one.'
    if route=='buttons':rows[-1].label='Clear all button bindings';rows[-1].help='Remove every button binding. Revert restores the saved ones.'
    if route in PANES:
        anchor=next((r for r in rows if r.kind=='header' and r.label),None)
        if anchor is not None:
            anchor.meter=PANES[route]({'buttons':buttons,'device_names':device_names,'modal':modal,'values':values,'editing_class':editing_class})
    return Page(route,ROUTE_TITLES[route],rows,modal)


@dataclass
class MenuController:
    """Route stack, edits, capture and conflict flow over a SettingsStore.

    capture_start/capture_cancel are the bus hooks (T35); the bus calls capture_result(token).
    """
    store:object
    capture_start:object=None
    capture_cancel:object=None
    stack:list=field(default_factory=lambda:[ROOT])
    capture:dict=None
    conflict:dict=None
    on_action:object=None  # runtime callback for one-shot actions ('head-recentre')
    now:object=time.monotonic

    @property
    def route(self):return self.stack[-1]

    def page(self,live=None,focused=None,device_names=None):
        if live and type(live.get('ship-class')) is int and profile_class(live['ship-class']) in SHIP_CLASSES:
            self.store.select_class(profile_class(live['ship-class']))  # an unknown class edits the Solar profile it flies
        modal=None
        if self.capture:
            c=self.capture
            text=KEY_PROMPT if c.get('key') or c.get('keyboard') else BUTTON_PROMPT if (c.get('action') or c.get('modifier')) else CAPTURE_PROMPT
            if c.get('action','').startswith(('key.','mouse.')):text=f'{_action_title(c["action"])}: '+text
            modal={'kind':'capture','text':text,'binding':c['id'],'clearable':self._bound(c)}
            if self.route in PANE_ROUTES:modal.update(pane=True,capture=c)
        elif self.conflict:
            c=self.conflict
            if c.get('modifier'):
                text=f"{hotas_buttons.describe_input(c['token'],device_names)} is bound to {_action_title(c['owner'])}. Make it the shift button instead?"
            elif c.get('action'):
                text=f"{hotas_buttons.describe_input(c['token'],device_names)} is bound to {_action_title(c['owner'])}. Move it to {_action_title(c['action'])}?"
            else:
                text=f"{describe_binding(c['token'],device_names)} is bound to {_binding_title(c['owner'])}. Move it to {_binding_title(c['id'])}?"
                if {c['id'],c['owner']}==set(PEDAL_INVERT):
                    # Toe brakes on one axis, one per half (Olorin, 2026-10-29): Centre stop already splits it.
                    text+=' Two pedals on one axis: keep it on Throttle and set Throttle style to Centre stop.'
            modal={'kind':'conflict','binding':c['id'],'text':text,'options':('Move binding','Keep current')}
            if c.get('confirm'):modal.update(pane=True,conflict=c)
        buttons={'bindings':getattr(self.store,'buttons',[]),'modifier':getattr(self.store,'button_modifier',None),
                 'keyboard':getattr(self.store,'keyboard',[])}
        return build_page(self.route,self.store.values,live,focused,modal,device_names,self.store.current_class,buttons,self._tuning())

    def _tuning(self):
        """Named tunings for the Flight Tuning page, or None when the runtime attached no tuning folder."""
        files=getattr(self.store,'tuning_files',None)
        if self.route!='flight-tuning' or files is None:return None
        c=self.store.current_class
        return {'names':files.names(c),'selected':self.store.tuning(c),'edited':self.store.tuning_edited(c),
                'folder':str(files.folder),'error':self.store.tuning_error}

    def choose(self,row_id,index):
        """A choice row not backed by a setting (the Tuning row) stepped to index."""
        if row_id!='flight-tuning-select' or self.capture:return 'ignored'
        tuning=self._tuning()
        names=list(tuning['names']) if tuning else []
        if not 0<=index<len(names):return 'ignored'
        return 'loaded' if self.store.select_tuning(names[index]) else 'failed'

    def change(self,row_id,display_value):
        """A native Float/Boolean/List row reported a new value; returns the display value to show."""
        control=BY_ID[row_id]
        if control.kind=='float':return round(self.store.set(row_id,display_value/_scale(control))*_scale(control),4)
        if control.kind=='choice':
            keys=[k for k,_ in control.choices]
            return keys.index(self.store.set(row_id,keys[display_value]))
        return self.store.set(row_id,display_value)

    def activate(self,row_id):
        if self.capture:
            # A capture times out by itself (CAPTURE_TIMEOUT). On a pane page there is no Cancel row to click, so
            # selecting a binding ends the capture and acts on the row selected (T122).
            if self.route not in PANE_ROUTES:return 'busy'
            self.capture=None
            if self.capture_cancel:self.capture_cancel()
        # A pending conflict never blocks the page: choosing another row keeps the current binding
        # (alpha 2026-10-22: the prompt was off-screen on long pages and every row looked dead).
        self._drop_conflict()
        if row_id.startswith('open-'):
            route=row_id[5:]
            if dict((r,reason) for r,_,reason in ROUTES).get(route,'missing') is not None:return 'unavailable'
            if route in SULTAN_ROUTES and self.store.values['flight-model']!='sultan':return 'unavailable'
            self.stack.append(route);return 'opened'
        if row_id==f'{self.route}-revert':self.store.revert();return 'reverted'
        if row_id=='head-recentre':
            if self.on_action is None:return 'unavailable'
            self.on_action('head-recentre');return 'recentred'
        if row_id in ('support-bundle','vr-test-report'):
            if self.on_action is None:return 'unavailable'
            self.on_action(row_id);return 'saving'
        if row_id=='keyboard-move-game-keys':
            if self.on_action is None:return 'unavailable'
            self.on_action('keyboard-move-game-keys');return 'moved'
        if row_id=='buttons-reset':self.store.clear_buttons();return 'reset'
        if row_id=='keyboard-reset':self.store.reset_keyboard();return 'reset'
        if row_id.startswith('key-bind:'):
            action_id=row_id[len('key-bind:'):]
            if not bindable(action_id) or self.capture_start is None:return 'unavailable'
            self.capture={'id':row_id,'action':action_id,'keyboard':True};self.capture_start(row_id);return 'capturing'
        if row_id.startswith('button-bind:'):
            action_id=row_id[len('button-bind:'):]
            if not bindable(action_id) or self.capture_start is None:return 'unavailable'
            self.capture={'id':row_id,'action':action_id};self.capture_start(row_id);return 'capturing'
        if row_id in ('button-modifier','button-add-key'):
            if self.capture_start is None:return 'unavailable'
            self.capture={'id':row_id,'modifier' if row_id=='button-modifier' else 'key':True};self.capture_start(row_id);return 'capturing'
        if row_id=='flight-tuning-copy-all':self.store.copy_class_to_all();return 'copied'
        if row_id in ('flight-tuning-save','flight-tuning-save-new'):
            if getattr(self.store,'tuning_files',None) is None:return 'unavailable'
            try:self.store.save_tuning(new=row_id.endswith('new'));self.store.tuning_error=None;return 'saved'
            except (OSError,ValueError) as error:self.store.tuning_error=str(error);return 'failed'
        if row_id=='flight-tuning-reset':self.store.reset_class();return 'reset'
        if row_id=='air-style-reset':self.store.reset_air_style();return 'reset'
        if row_id==f'{self.route}-reset':self.store.reset([i for i in route_controls(self.route) if BY_ID[i].kind!='axis-binding']);return 'reset'
        if BY_ID.get(row_id) is not None and BY_ID[row_id].kind=='axis-binding':
            if self.capture_start is None:return 'unavailable'
            self.capture={'id':row_id};self.capture_start(row_id);return 'capturing'
        return 'ignored'

    def _drop_conflict(self):
        """Forget a pending conflict; one that is listening for its answer stops listening."""
        c,self.conflict=self.conflict,None
        if c and c.get('confirm') and self.capture_cancel:self.capture_cancel()
        return c

    def _ask(self,conflict,capture):
        """A capture hit a binding. On a pane page a button conflict keeps listening (T122): the same button again moves
        it, another button is bound instead, Delete or another row keeps the current binding."""
        self.conflict=conflict
        if self.route in PANE_ROUTES and self.capture_start is not None and not conflict.get('keyboard') and (conflict.get('action') or conflict.get('modifier')):
            conflict.update(confirm=True,capture=capture,at=self.now());self.capture_start(conflict['id'])
        return 'conflict'

    def _confirm(self,token):
        """The answer to a listening conflict."""
        c=self.conflict
        name,_,suffix=token.partition('+') if isinstance(token,str) else (token,'','')
        try:same=hotas_buttons.canonical(name)==hotas_buttons.canonical(c['token'])
        except (ValueError,AttributeError,TypeError):same=False
        if same and not c.get('modifier'):same=('shift' if suffix=='shift' else 'normal')==c.get('layer','normal')
        if not same:
            # Another button (or the same one on the other layer): bind that to the same row instead.
            self.conflict=None;self.capture=c['capture'];return self.capture_result(token)
        if self.now()-c['at']<CONFIRM_GUARD:self.capture_start(c['id']);return 'conflict'
        return self.resolve_conflict(True)

    def capture_timeout(self):
        """The bus stopped listening: a capture ends, a listening conflict keeps the current binding."""
        self.capture=None
        if self.conflict and self.conflict.get('confirm'):self.resolve_conflict(False)

    def capture_result(self,token):
        if self.conflict and self.conflict.get('confirm'):return self._confirm(token)
        return self._capture_result(token)

    def _capture_result(self,token):
        if not self.capture:return 'stale'
        capture=self.capture;binding_id=capture['id'];action_id=capture.get('action');self.capture=None
        if capture.get('key'):
            # Step 1 of a custom key: the key chosen, now capture the joystick button that sends it.
            if not isinstance(token,str) or hotas_buttons.action(token) is None or hotas_buttons.action(token).lane!='key':return 'stale'
            self.capture={'id':'button-bind:'+token,'action':token};self.capture_start('button-bind:'+token);return 'key'
        token,_,suffix=token.partition('+') if isinstance(token,str) else (token,'','')
        layer='shift' if suffix=='shift' else 'normal'
        if capture.get('modifier'):
            try:owner=self.store.modifier_conflict(token)
            except ValueError:return 'stale'
            if self.store.button_modifier is not None and owner is None and hotas_buttons.canonical(token)==self.store.button_modifier:
                self.store.clear_modifier();return 'cleared'
            if owner is None:self.store.set_modifier(token);return 'bound'
            return self._ask({'id':binding_id,'modifier':True,'token':token,'owner':owner},capture)
        if capture.get('keyboard'):
            if not hotas_buttons.is_keyboard(token):return 'stale'
            owner=self.store.key_conflict(action_id,token);current=self.store.key_for(action_id)
            if current and current['token']==hotas_buttons.canonical(token):self.store.clear_key(action_id);return 'cleared'
            if owner is None:self.store.assign_key(action_id,token);return 'bound'
            return self._ask({'id':binding_id,'action':action_id,'token':token,'owner':owner,'keyboard':True},capture)
        if action_id:
            try:owner=self.store.button_conflict(action_id,token,layer)
            except ValueError:return 'stale'  # not a button token
            current=self.store.button_for(action_id)
            if current and current['token']==hotas_buttons.canonical(token) and current['layer']==layer:
                self.store.clear_button(action_id);return 'cleared'
            if owner is None:self.store.assign_button(action_id,token,layer=layer);return 'bound'
            if owner=='mod.gear' and not manual_landing.ENABLED:
                # A hidden Landing gear binding gives its button up without asking (user 2026-10-25: binding Land
                # asked to move a binding they could no longer see).
                self.store.assign_button(action_id,token,steal_from=owner,layer=layer);return 'bound'
            return self._ask({'id':binding_id,'action':action_id,'token':token,'layer':layer,'owner':owner},capture)
        owner=binding_conflict(self.store.values,binding_id,token)
        if owner is None:
            self.store.assign_binding(binding_id,token);self._pedal_direction(binding_id,suffix=='down');return 'bound'
        return self._ask({'id':binding_id,'token':token,'owner':owner,'down':suffix=='down'},capture)

    def _pedal_direction(self,binding_id,down):
        """A pedal or lever bound by pressing it: Invert follows the way it moved, so a pedal that reads full at rest
        (Logitech G923, Olorin's bug report 2026-10-29) still drives forward with the gas and brakes with the brake."""
        invert=PEDAL_INVERT.get(binding_id)
        if invert is None or (binding_id=='bind-exo-throttle-axis' and self.store.values['exo-throttle-style']!='lever'):return
        self.store.set(invert,down)

    def resolve_conflict(self,move):
        if not self.conflict:return 'stale'
        c=self._drop_conflict()
        if move and c.get('modifier'):self.store.set_modifier(c['token'],steal_from=c['owner']);return 'moved'
        if move and c.get('keyboard'):self.store.assign_key(c['action'],c['token'],steal_from=c['owner']);return 'moved'
        if move and c.get('action'):self.store.assign_button(c['action'],c['token'],steal_from=c['owner'],layer=c.get('layer'));return 'moved'
        if move:self.store.assign_binding(c['id'],c['token'],steal_from=c['owner']);self._pedal_direction(c['id'],c.get('down'));return 'moved'
        return 'kept'

    def _bound(self,capture):
        """Whether the row being captured currently has a binding to clear."""
        if capture.get('key'):return False
        if capture.get('modifier'):return getattr(self.store,'button_modifier',None) is not None
        if capture.get('keyboard'):return self.store.key_for(capture['action']) is not None
        if capture.get('action'):return self.store.button_for(capture['action']) is not None
        return self.store.values.get(capture['id']) is not None

    def clear_capture(self):
        """The capture prompt's Clear binding button: unbind the row and end the capture."""
        if not self.capture and self.conflict and self.conflict.get('confirm'):return self.resolve_conflict(False)  # Delete: keep
        c=self.capture
        if not c or not self._bound(c):return 'stale'
        self.capture=None
        if self.capture_cancel:self.capture_cancel()
        if c.get('modifier'):self.store.clear_modifier()
        elif c.get('keyboard'):self.store.clear_key(c['action'])
        elif c.get('action'):self.store.clear_button(c['action'])
        else:self.store.assign_binding(c['id'],None)
        return 'cleared'

    def back(self):
        """Native Back. Returns False when the HOTAS menu itself closes (after saving)."""
        if self.capture:
            self.capture=None
            if self.capture_cancel:self.capture_cancel()
            return True
        if self.conflict:self._drop_conflict();return True
        if len(self.stack)>1:self.stack.pop();self.store.save();return True
        self.store.save();return False


def _binding_title(binding_id):
    channel=binding_id[len('bind-'):-len('-axis')]
    return dict(AXIS_CHANNELS).get(channel,channel.title())

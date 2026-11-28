"""G-load strain: greyout, tunnel vision and blackout from the ship's acceleration (user design, 2026-10-17).

In space the pilot feels the ship's acceleration, which is the vector the Sultan flight law commands
each frame (FlightConsumer.latest['acceleration_body'], u/s^2 along right, up, forward). Star Citizen
with G-safe off allows extreme G, but the pilot pays: short spikes are fine, sustained load greys
out, tunnels and blacks out, and recovery takes seconds. That makes pulsing hard manoeuvres the skill.

Model, all pure:
- g per axis = acceleration * unit_scale / 9.81 (unit_scale: metres per NMS unit, a tuning value).
- Load L = |(g_up+/tol_up, g_up-/tol_down, g_lat/tol_lat, g_fwd/tol_fwd)|: 1 means at tolerance.
  Accelerating up through the canopy (+Gz) drives blood to the feet (blackout, lowest positive
  tolerance); accelerating down (-Gz) is redout (lowest of all). Forward/back is the most tolerant.
- Strain s in 0..1 rises at (L-1)/onset while over tolerance and falls at 1/recovery after a short
  delay while under it. At s=1 the pilot is out until s falls to WAKE.
- Effects (user, 2026-10-18: no closing tunnel; mono first, dark edges, then a fade to black):
  greyout (native whole-screen desaturation) from s=.2, fully monochrome by s=.7; a dark, soft-edged
  periphery ('tunnel', drawn by the HUD) from s=.35, full by s=.9, which never closes the centre;
  'fade', a whole-view fade to black from s=.8 to s=1. While out the view stays black and fades back
  in over the last stretch before WAKE. Negative load (-Gz) builds redout polarity instead of greyout:
  red periphery/wash on onset and opaque deep crimson at full negative G-lock.
- Control: optional loss of pilot input during blackout only. The stick keeps full authority right up
  to it (user, 2026-10-17): greyout and tunnel are the warning, holding on is the skill.
"""
import math

G = 9.81
RECOVERY_DELAY = .5  # seconds under tolerance before strain starts to fall
WAKE = .6            # strain below which a blacked-out pilot comes back


def _smooth(edge0, edge1, x):
    t = min(1., max(0., (x-edge0)/(edge1-edge0)))
    return t*t*(3.-2.*t)


# Crash daze (user 2026-10-25: "a redout without full loss of consciousness ... you get to experience the crash"):
# while a disabling crash's wreck falls, the strain is held just short of blackout, drawn red by the mod HUD with
# little greying. The clamp at the end is a real knock-out, so the eject and respawn are never seen.
DAZE_STRAIN = .55   # held through the daze: a light red edge, most of the view clear (user 2026-10-25: .75 too harsh)
DAZE_GREY = .3      # share of the usual greyout while red: the scene keeps most of its colour


class GStrain:
    def __init__(self):
        self.strain = 0.; self.out = False; self.under = 0.; self.load = 0.; self.g = (0., 0., 0.); self.negative = False
        self.crash = False  # T93: knocked out by a crash; plays out even with G effects off
        self.dazed = 0.     # s of crash daze left
        self.red = False    # the strain came from a crash daze: drawn red until it has recovered
        self.redout = 0.    # 0..1 share of accumulated strain coming from -Gz

    def reset(self):
        self.__init__()

    def measure(self, acceleration_body, values):
        """Per-axis G and load for the HUD readout, without touching strain. Returns the load."""
        if acceleration_body is None or not all(math.isfinite(a) for a in acceleration_body):
            lateral = up = forward = 0.
        else:
            scale = float(values['g-unit-scale'])/G
            lateral, up, forward = (a*scale for a in acceleration_body)
        self.g = (lateral, up, forward); self.negative = up < 0.
        self.load = math.sqrt((max(up, 0.)/values['g-tolerance-up'])**2+(min(up, 0.)/values['g-tolerance-down'])**2
                              +(lateral/values['g-tolerance-lateral'])**2+(forward/values['g-tolerance-forward'])**2)
        return self.load

    def knock_out(self, hold):
        """Crash (T93 ditch, user 2026-10-19): the pilot passes out at once, so the dead stop is never seen,
        and stays out hold seconds longer than the normal recovery delay before recovering as usual."""
        self.strain = 1.; self.out = True; self.under = -max(0., hold); self.crash = True; self.dazed = 0.
        self.red = False; self.redout = 0.

    def daze(self, seconds):
        """Crash daze for seconds: conscious, the view red and narrowed, then a normal recovery (or a
        knock_out, which ends it)."""
        self.dazed = max(0., seconds); self.strain = max(self.strain, DAZE_STRAIN); self.out = False
        self.under = 0.; self.crash = True; self.red = True

    def step(self, acceleration_body, dt, values):
        """acceleration_body: (right, up, forward) u/s^2, or None when unknown (strain recovers)."""
        if not math.isfinite(dt) or dt <= 0.: return self.effects(values)
        dt = min(dt, .25)
        load = self.measure(acceleration_body, values)
        if self.dazed > 0.:  # held, not recovering, until the daze ends
            self.dazed = max(0., self.dazed-dt); self.strain = max(self.strain, DAZE_STRAIN); self.under = 0.
        elif load > 1.:
            self.under = 0.
            old_strain = self.strain
            new_strain = min(1., old_strain+(load-1.)*dt/values['g-onset'])
            self.strain = new_strain
            delta = new_strain - old_strain
            up = self.g[1]
            neg = min(1., max(0., (-min(up, 0.)/values['g-tolerance-down'])**2 / max(load*load, 1e-9)))
            if delta > 0.:
                if old_strain <= 0.: self.redout = neg
                else: self.redout = min(1., max(0., (old_strain*self.redout + delta*neg) / max(new_strain, 1e-9)))
            elif old_strain >= 1.:
                self.redout = min(1., max(0., self.redout + (neg - self.redout)*min(1., dt/values['g-onset'])))
        else:
            self.under += dt
            if self.under > RECOVERY_DELAY:
                self.strain = max(0., self.strain-dt/values['g-recovery'])
        if self.strain >= 1.: self.out = True
        elif self.out and self.strain <= WAKE: self.out = False
        if self.strain <= 0.: self.crash = False; self.red = False; self.redout = 0.
        return self.effects(values)

    def effects(self, values):
        """{'greyout': 0..1, 'tunnel': 0..1, 'fade': 0..1, 'blackout': bool, 'control': 0..1, 'red': 0..1}."""
        s = self.strain
        if self.out:
            return {'greyout': 1.-self.redout, 'tunnel': 1., 'fade': _smooth(WAKE, WAKE+.15, s), 'blackout': True,
                    'control': 0. if values['g-blackout-controls'] else 1., 'red': self.redout}
        neg_red = self.redout*_smooth(.15, .85, s)
        daze_red = min(1., s/DAZE_STRAIN) if self.red else 0.
        red = max(daze_red, neg_red)
        greyout = _smooth(.2, .7, s)*(1.-self.redout)*(1.-(1.-DAZE_GREY)*daze_red)
        return {'greyout': greyout, 'tunnel': _smooth(.35, .9, s),
                'fade': _smooth(.8, 1., s), 'blackout': False, 'control': 1., 'red': red}

    def status(self):
        return {'strain': round(self.strain, 3), 'load': round(self.load, 2), 'out': self.out,
                'g': [round(v, 1) for v in self.g], 'redout_side': self.negative, 'redout': round(self.redout, 3)}

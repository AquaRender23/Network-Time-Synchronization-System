"""Pure decision logic for the controller's automatic (utilisation-driven) priority policy.

Kept free of any Ryu imports so it can be unit-tested without an SDN stack.

Modes:
    "none"      sync traffic is classified (counted) but NOT queued separately
    "priority"  sync traffic is sent to the high-priority OVS queue (queue 1)
    "auto"      the controller switches between the two using measured link utilisation
"""

VALID_REQUESTED = ("none", "priority", "auto")
VALID_EFFECTIVE = ("none", "priority")


class AutoPolicy:
    """Hysteresis controller: enable priority when the busiest switch port is congested.

    utilisation = max port TX rate / link capacity.
      - go to "priority" after `hold_up` consecutive intervals with utilisation >= high
      - go back to "none" after `hold_down` consecutive intervals with utilisation <= low
    Hysteresis (high > low, plus hold counts) prevents flapping.
    """

    def __init__(self, high=0.7, low=0.3, hold_up=1, hold_down=3):
        if not 0.0 <= low < high <= 1.5:
            raise ValueError("need 0 <= low < high")
        self.high, self.low = high, low
        self.hold_up, self.hold_down = hold_up, hold_down
        self._up = 0
        self._down = 0

    def reset(self):
        self._up = self._down = 0

    def update(self, utilisation, current):
        """Return the new effective mode ("none"/"priority") or None if unchanged."""
        if current == "none":
            self._down = 0
            self._up = self._up + 1 if utilisation >= self.high else 0
            if self._up >= self.hold_up:
                self._up = 0
                return "priority"
        else:
            self._up = 0
            self._down = self._down + 1 if utilisation <= self.low else 0
            if self._down >= self.hold_down:
                self._down = 0
                return "none"
        return None

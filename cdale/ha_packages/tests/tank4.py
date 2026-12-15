"""A 4-layer stratified water-heater tank, the Python reference for water_heater_model.yaml.

Layers top to bottom. The upper element heats layer 1 while it is below the thermostat's cut-in
(140 - 4 °F), otherwise the lower element heats layer 3; warmer layers rise (pairwise mixing); standby
loss UA to the room; a draw of 120 °F-equivalent gallons leaves the top while inlet water enters the
bottom (plug flow). `usable()` counts the gallons, from the top down, of layers at 105 °F or more,
each as its 120 °F-equivalent volume.
"""
VOL_GAL = 46.0          # usable tank volume (nominal 50 gal)
LB = 8.34               # lb per gal
T_SET, DIFF = 140.0, 4.0
T_AMB = 55.0            # air around the tank, °F (the measured average)
UA_W = 1.25             # W/°F standby loss
T_DELIV, T_SHOWER = 120.0, 105.0
BTU_KWH = 3412.14


class Tank4:
    N = 4

    def __init__(self, t0=T_SET, t_in=45.0):
        self.T = [float(t0)] * self.N
        self.t_in = t_in
        self.m = VOL_GAL * LB / self.N          # lb per layer

    def tick(self, e_kwh, draw_gal120, dt_h):
        T = self.T
        if e_kwh > 0:
            k = 1 if T[1] < T_SET - DIFF else 3
            T[k] += e_kwh * BTU_KWH / self.m
        for _ in range(self.N):
            for k in range(self.N - 1, 0, -1):
                if T[k] > T[k - 1]:
                    T[k] = T[k - 1] = (T[k] + T[k - 1]) / 2
        for k in range(self.N):
            T[k] -= UA_W / self.N * (T[k] - T_AMB) * dt_h * 3.412 / self.m
        need = draw_gal120 * LB * (T_DELIV - self.t_in) / BTU_KWH
        for _ in range(self.N):
            if need <= 1e-9 or T[0] <= self.t_in + 0.5:
                break
            per = self.m * (T[0] - self.t_in) / BTU_KWH
            f = min(1.0, need / per)
            need -= f * per
            for k in range(self.N - 1):
                T[k] = (1 - f) * T[k] + f * T[k + 1]
            T[-1] = (1 - f) * T[-1] + f * self.t_in

    def full(self):
        self.T = [T_SET] * self.N

    def usable(self, t_min=T_SHOWER):
        g = 0.0
        for t in self.T:
            if t < t_min:
                break
            g += (VOL_GAL / self.N) * (t - self.t_in) / (T_DELIV - self.t_in)
        return g

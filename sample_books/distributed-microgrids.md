# Distributed Microgrids - Original Teaching Notes

> Provenance: original text by the project's frontend author, written 2026-12-13 for the Textbook-to-Playable-Lab demo. No third-party source is reproduced.
> Units: SI plus per-unit. Base quantities are defined in Section 1 and reused everywhere after it.

This primer follows one islanded 400 V distribution feeder through a complete operating day: two inverter-interfaced sources, one solar array, one lithium-iron-phosphate battery bank and a variable load. Every number quoted later in the text is derived here from the base quantities of Section 1, so the article can be read as either a tutorial or a specification for a small teaching laboratory. The emphasis is on the arithmetic that connects a control law to a physical limit, because that connection is what a student has to be able to defend in an exam and what an interactive lab has to expose as a slider.

## 1. Scope, notation and per-unit conventions

Per-unit notation is not decoration. It removes the transformer ratios and the voltage levels from every equation, so a 100 kVA inverter and a 500 kVA inverter can be compared on one axis. A quantity is divided by its base, and the base is a single consistent set: pick a power base, derive the voltage base from the network, then derive current and impedance from those two.

| Quantity | Definition | Value used here |
|---|---|---|
| Power base | S_base, three phase | 100 kVA |
| Voltage base | V_base, line to line | 400 V |
| Current base | S_base / (sqrt(3) * V_base) | 144.3 A |
| Impedance base | V_base^2 / S_base | 1.6 ohm |
| Frequency base | nominal frequency f0 | 50.0 Hz |
| Time base | 1 / (2 * pi * f0) | 3.183 ms |

The current base follows from the three-phase power definition:

    S_base = sqrt(3) * V_base * I_base

so a 100 kW injection at unity power factor is exactly 1.0 pu current, and a feeder segment with 0.02 pu resistance is 0.02 * 1.6 = 0.032 ohm in SI. The time base matters when the controllers are discretised: one per-unit time unit is 3.183 ms, which is slightly more than one 50 Hz cycle, so a control loop running every 2 ms is running at about 0.63 pu time.

Two conventions are used throughout. First, positive power flows from the inverter into the feeder, so a battery that is charging is a negative source. Second, per-unit voltage is quoted line to line unless the text says phase, and 1.0 pu is 400 V. When a quantity is a ratio of two per-unit values the base cancels, which is why the droop coefficients in Section 2 can be written as plain numbers and still be dimensionally honest.

## 2. Droop control and the frequency-active-power characteristic

An inverter that has no communication link with its neighbours still has to decide how much power to inject. Droop control solves that by making the local frequency a function of the local power, exactly as a synchronous generator's governor does. The simplest form is a straight line:

    f = f0 - k_p * P

with f in Hz, P in kW and k_p in Hz/kW. The inverter measures its own output power, applies the line, and drives its internal reference to the resulting frequency. Because every inverter in the island sees the same steady-state frequency, the operating point is the intersection of all droop lines with the total load.

For two inverters the algebra is short. At steady state f is common, so

    f0 - k_A * P_A = f0 - k_B * P_B

and therefore

    P_A / P_B = k_B / k_A

The unit with the steeper slope (the larger k) carries less power. That is the whole sharing law: sharing is set by the ratio of the droop gains, not by the ratings, unless the gains are themselves chosen proportional to rating.

Take inverter A with k_A = 0.005 Hz/kW over a 100 kW rating, so it drops 0.5 Hz at full output, and inverter B with k_B = 0.010 Hz/kW, so it drops 1.0 Hz at full output. With a total load of 150 kW:

    P_A + P_B = 150
    P_A = 2 * P_B
    P_B = 50 kW, P_A = 100 kW

Inverter A is at its rating and inverter B carries 50 percent of its rating. The steady-state frequency is

    f = 50.0 - 0.005 * 100 = 49.5 Hz

so the price of autonomous sharing is a 0.5 Hz frequency offset. That offset is not an error to be hidden; it is the signal that tells every unit how loaded the island is. Secondary control, when it exists, integrates the frequency error back to zero by adding a common power offset to all units, and it does so slowly, over tens of seconds, so that it does not fight the fast droop loop.

Droop also imposes a stability condition. A very small gain makes the frequency stiff, so two units with different measurement delays exchange large oscillating power; a very large gain makes the frequency soft and the island collapses on a load step. In practice the gain is chosen so that full load corresponds to a 0.5 to 1.0 Hz deviation, and a first-order low-pass filter of 0.5 to 2 Hz is inserted between the measured power and the droop line to keep the loop from reacting to switching ripple.

## 3. Reactive power sharing and the voltage characteristic

The second half of the droop pair ties reactive power to voltage:

    V = V0 - k_q * Q

with V in per-unit and Q in per-unit of the same power base. If k_q = 0.02 pu voltage per pu reactive power and inverter A delivers 20 kvar, then Q = 0.2 pu and the voltage reference falls by 0.004 pu, which is 1.6 V on the 400 V base:

    dV = 0.02 * 0.2 = 0.004 pu
    V  = 400 * (1 - 0.004) = 398.4 V

Reactive sharing is much less well behaved than active sharing, and the reason is the feeder impedance. The decoupled droop law assumes that active power is transported at a phase angle and reactive power at a voltage magnitude, which is true when the line reactance dominates the resistance. A low-voltage feeder does not satisfy that assumption: a 400 V cable can easily have R comparable to or larger than X, so injecting active power also raises the local voltage and injecting reactive power also shifts the angle. The practical consequences are a steady-state reactive sharing error between units at different points on the feeder, and a slow oscillation between the voltage loop and the frequency loop when both gains are pushed up. The usual mitigations are virtual impedance (the inverter behaves as if a series reactance were in front of it), a small amount of integral action on the reactive error, or an explicit communication channel for the reactive setpoint.

For the worked day in Section 7 the coupling is deliberately kept small by keeping the reactive load under 0.25 pu, so the voltage deviation stays inside the 1.6 V computed above and does not disturb the power balance.

## 4. Solar MPPT and the module temperature derate

A photovoltaic string is a current source in parallel with a forward-biased diode. In the simplest useful model the terminal current is

    I = I_sc - I_0 * (exp((V + I * R_s) / (n * V_t)) - 1)

where V_t is the thermal voltage, n the ideality factor and R_s the series resistance. The important qualitative fact needs no model at all: the power-voltage curve has one broad maximum, and the maximum moves to the left as the cell temperature rises because the diode's forward voltage falls with temperature.

For the string used in this primer the datasheet-scale numbers are a short-circuit current of 10.8 A, an open-circuit voltage of 450 V, a maximum-power voltage of 380 V and a maximum-power current of 10 A. The fill factor is the ratio of the maximum power rectangle to the open-circuit rectangle:

    FF = (380 * 10) / (450 * 10.8) = 3800 / 4860 = 0.782

so the string makes 3.8 kW at 25 degC cell temperature and 1000 W/m2 irradiance. A temperature coefficient of -0.35 percent per kelvin on the maximum-power voltage and -0.40 percent per kelvin on power gives, at a realistic 55 degC cell temperature,

    V_mp(hot) = 380 * (1 - 0.0035 * 30) = 340.1 V
    P(hot)    = 3800 * (1 - 0.0040 * 30) = 3344 W

A cross-check is available from the rule of thumb that the maximum-power voltage sits at about 0.76 of the open-circuit voltage: 0.76 * 450 = 342 V, close to the 340.1 V computed from the coefficient. Agreement between two independent estimates is the cheapest sanity check available and it is worth doing before a number enters a design.

The maximum power point tracker is a DC/DC converter that perturbs the operating voltage and observes the power. Its efficiency is not unity, so the power delivered to the inverter's DC link is

    P_dc = 3344 * 0.97 = 3244 W

and that 0.97 efficiency is the value used again in the daily energy balance of Section 6. Two failure modes deserve a mention. Perturb-and-observe can drift in the wrong direction when the irradiance rises quickly, because the power change caused by the irradiance is indistinguishable from the power change caused by the perturbation. And a partly shaded string with bypass diodes has two local maxima, so a tracker that only climbs a gradient can settle on the lower one; a periodic full-voltage sweep is the usual remedy. Neither failure is visible on a power meter that only shows the daily total, which is why the interactive lab in Section 9 exposes the instantaneous curve.

## 5. LiFePO4 limits: current, temperature and internal heating

The battery is a 16-cell series string with a nominal cell voltage of 3.2 V, so 51.2 V nominal, and a capacity of 100 Ah, so 5.12 kWh per pack. Four packs in parallel give 20.48 kWh of stored energy. The limits that matter for dispatch are current, temperature and state of charge, and they are tabulated here because every one of them appears in the worked example.

| Limit | Value | Consequence when violated |
|---|---|---|
| Continuous charge current | 0.5 C = 50 A per pack | plating and capacity loss |
| Continuous discharge current | 1.0 C = 100 A per pack | cell heating, voltage sag |
| Charge temperature window | 0 to 45 degC | charging below 0 degC damages the anode |
| Discharge temperature window | -20 to 55 degC | power fade above 45 degC |
| Charge cut-off | 3.65 V per cell | overcharge protection trips |
| Discharge cut-off | 2.50 V per cell | inverter trips on DC undervoltage |
| Usable depth of discharge | 90 percent | cycle life target |

Internal heating is the limit that is easiest to underestimate. A pack with 20 milliohm of internal resistance carrying 100 A dissipates

    P_loss = I^2 * R = 100^2 * 0.020 = 200 W

and the pack's thermal capacity of about 40.5 kJ/K turns that into a temperature rise rate of

    dT/dt = 200 / 40500 = 0.00494 K/s = 0.296 K/min = 17.8 K/h

which is why a pack asked to deliver a full 1 C discharge for an hour needs a cooling path, and why the dispatch in Section 7 keeps the discharge current well below 1 C at the hottest part of the day. The same 200 W figure is quoted again in Section 7 when the inverter loading is checked, because the inverter and the battery share a thermal enclosure in this design.

Round-trip efficiency is quoted separately for each direction, because the losses are not symmetric. With 96 percent on charge and 96 percent on discharge,

    eta_rt = 0.96 * 0.96 = 0.9216

so one kilowatt-hour put into the battery returns 0.92 kWh. Using a single round-trip number for both directions is a common modelling shortcut and it makes the state-of-charge bookkeeping in Section 6 wrong by a few percent on every cycle, which accumulates.

## 6. Load dispatch and state-of-charge bookkeeping

The island has one decision to make every few minutes: how much power should come from the battery, how much from the array, and whether the backup generator should run. The energy balance over a dispatch interval is

    P_pv + P_batt + P_gen = P_load

with the sign convention that P_batt is positive on discharge. State of charge is integrated from the battery power, with a different efficiency in each direction:

    SOC(t+dt) = SOC(t) - (P_batt * dt) / (eta_dis * C)      when discharging
    SOC(t+dt) = SOC(t) - (P_batt * eta_chg * dt) / C        when charging (P_batt < 0)

where C is the usable stored energy. Two floors constrain the result: a minimum state of charge of 10 percent, which protects cycle life, and the charge current limit, which caps how fast surplus solar can be absorbed. When the array produces more than the load and the battery is full, the surplus has to be curtailed, and curtailment is the correct answer rather than an inefficiency to be engineered away.

The generator is dispatched only when the projected state of charge at the end of the night would fall below the floor. Its fuel use is modelled as a specific consumption of 0.35 litres per kilowatt-hour generated, and its minimum stable load of 2 kW is ignored here because the deficit in the worked example is small. That choice is deliberate: adding a minimum-load constraint would change the dispatch decision, and a student should be able to see which constraint drives the answer.

## 7. Worked example: one islanded day

The array is three strings of the 3.8 kW module group from Section 4, so 11.4 kW nameplate. At the 55 degC cell temperature already computed, the whole array derates to

    11.4 * (1 - 0.0040 * 30) = 10.03 kW
    10.03 * 0.97 = 9.73 kW at the inverter DC links

The site receives 4.2 peak-sun-hours in the day being modelled, so the AC energy delivered from the array is

    E_pv = 9.73 * 4.2 = 40.87 kWh

The load is 38 kWh over 24 hours, of which 14 kWh falls between 18:00 and 06:00. The daytime surplus is therefore

    E_surplus = 40.87 - 38.00 + 14.00 - 14.00 = 2.87 kWh

and after the round-trip efficiency of Section 5 the energy actually available in the battery the next morning is 2.87 * 0.92 = 2.65 kWh. The battery starts the day at 60 percent of 20.48 kWh, that is 12.29 kWh, so at sunset the stored energy is

    SOC(18:00) = 12.29 + 2.65 = 14.93 kWh

The night draws 14 kWh at the load, which from the battery costs 14 / 0.96 = 14.58 kWh of stored energy, leaving

    SOC(06:00) = 14.93 - 14.58 = 0.35 kWh = 1.7 percent

which is below the 10 percent floor of 20.48 * 0.10 = 2.05 kWh. The shortfall is 1.70 kWh, and at 0.96 efficiency the generator has to deliver 1.77 kWh, which at 0.35 litres per kilowatt-hour burns 0.62 litres. That single number is the whole point of the exercise: a system that looks balanced on a daily energy basis is short by 1.7 kWh once the round-trip loss, the temperature derate and the state-of-charge floor are all applied in the right order.

The evening peak load is 150 kW, and the droop characteristic of Section 2 puts the island at 49.5 Hz with inverter A at its 100 kW rating. The under-frequency trip is set at 48.5 Hz, so the margin is 1.0 Hz, which is 0.20 pu of the 0.5 Hz full-load droop band. Inverter A is at 1.0 pu current and dissipating its share of the 200 W internal heating computed in Section 5, so the thermal check and the frequency check are the same check seen from two different sides.

## 8. Protection, islanding detection and failure modes

A microgrid that can run islanded must also be able to prove that it is islanded before it energises a feeder that the utility believes is dead. Passive detection watches for rate of change of frequency, voltage phase jump and voltage magnitude; active detection injects a small periodic disturbance and looks for the response that only an island produces. Droop-controlled inverters are awkward for both methods, because a droop law deliberately holds the frequency and voltage close to nominal over a wide power range, which is exactly the behaviour that passive detection is looking for the absence of.

Fault current is the second structural difference from a utility feeder. An inverter limits current to roughly 1.1 to 1.5 pu for a fraction of a second, so the overcurrent coordination that a rotating-machine network relies on does not transfer: a downstream fuse may never see enough energy to melt. Protection therefore relies more on differential and directional elements, on communication-assisted tripping, and on the inverter's own ride-through settings, which are configured per country and per connection agreement.

Black start is the third. A grid-forming inverter can establish voltage and frequency from a dead bus, and then the other units synchronise to it. The order matters: the largest grid-forming unit closes first, the loads are picked up in blocks, and the battery state of charge sets how many blocks can be picked up before the array comes online. Every one of these procedures is a dispatch problem with a protection constraint attached, which is why the same state-of-charge bookkeeping from Section 6 reappears in the black-start plan of any real island.

## 9. Suggested interactive lab

Expose four controls: the droop gain of inverter A (0.002 to 0.020 Hz/kW), the irradiance (200 to 1000 W/m2), the cell temperature (25 to 60 degC) and the load scale (50 to 200 percent). Show the instantaneous P-V curve with the operating point, the two droop lines moving on a frequency-power axis, the state of charge over 24 hours, and the battery temperature rise computed from the internal resistance.

Three warnings should be visible in the interface rather than buried in a tooltip. First, when the reactive load exceeds 0.25 pu the R/X coupling invalidates the decoupled droop model used in Section 3. Second, when the requested load exceeds 1.0 pu on either inverter, the sharing law of Section 2 is no longer achievable without load shedding. Third, when the projected morning state of charge falls below the 10 percent floor, the dispatch has to call the generator, and the interface should show the litres of fuel rather than hiding the decision behind a status light.

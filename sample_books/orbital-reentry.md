# Orbital Reentry - Original Teaching Notes

> Provenance: original text by the project's frontend author, written 2026-12-13 for the Textbook-to-Playable-Lab demo. No third-party source is reproduced.
> Units: SI, angles in degrees where stated. Earth constants are in the table in Section 1.

This primer takes a 500 kg capsule in a 300 km circular orbit and follows it all the way to a landing site: a Hohmann transfer to demonstrate the energy bookkeeping, a deorbit burn, a ballistic entry through an exponential atmosphere, and a heat shield sized from the integrated heat load. Every number is derived from the constants in Section 1, and the numerical trajectory of Section 7 is checked against a closed-form estimate so that the reader can see which assumptions the closed form is making. The same chain of numbers is what an interactive lab needs in order to let a student move a single slider, the entry flight-path angle, and watch both the peak deceleration and the integrated heat load respond in opposite directions.

## 1. Vis-viva and the energy of an orbit

The vis-viva equation relates the speed on an orbit to the distance from the centre of the attracting body and the semi-major axis:

    v^2 = mu * (2 / r - 1 / a)

with mu the gravitational parameter of the central body and r and a measured from the centre, not from the surface. Two special cases carry most of the intuition. On a circular orbit of radius r, a = r, so v = sqrt(mu / r) and the speed depends only on the radius. On an ellipse, the speed is largest at periapsis and smallest at apoapsis, and the product of speed and radius at those two points is the same, which is the angular-momentum statement r_p * v_p = r_a * v_a.

| Constant | Symbol | Value |
|---|---|---|
| Earth gravitational parameter | mu | 3.986004418e14 m3/s2 |
| Earth mean radius | R_E | 6371 km |
| Standard gravity at the surface | g0 | 9.80665 m/s2 |
| Sea-level density | rho_0 | 1.225 kg/m3 |
| Scale height used here | H | 7200 m |
| Entry interface altitude | h_e | 120 km |

For the 500 kg capsule the orbital radius at 300 km is 6371 + 300 = 6671 km, so

    v_300 = sqrt(3.986004418e14 / 6.671e6) = 7729.9 m/s

and the orbital period follows from Kepler's third law:

    T = 2 * pi * sqrt(a^3 / mu) = 2 * pi * sqrt(6.671e6^3 / 3.986e14) = 5422 s = 90.4 min

Every number in the following sections is a difference between two speeds of this size, which is why the deltas are small in absolute terms and huge in consequence: a change of a few tens of metres per second at orbital speed is the difference between staying up and coming down.

## 2. Hohmann transfer between two circular orbits

The cheapest two-impulse transfer between two coplanar circular orbits is an ellipse tangent to both. For the manoeuvre used in the descent sequence considered here, the transfer is from a 200 km parking orbit to a 300 km orbit, which is the direction a rendezvous vehicle would take. The semi-major axis of the transfer ellipse is the average of the two radii:

    a_t = (r_1 + r_2) / 2 = (6571 + 6671) / 2 = 6621 km

The speed at each end of the transfer ellipse comes from vis-viva with that semi-major axis:

    v_p = sqrt(mu * (2 / r_1 - 1 / a_t)) = 7817.8 m/s
    v_a = sqrt(mu * (2 / r_2 - 1 / a_t)) = 7700.6 m/s

The two burns are the difference between the transfer speed and the local circular speed:

    dv_1 = 7817.8 - 7788.5 = 29.35 m/s at 200 km
    dv_2 = 7729.9 - 7700.6 = 29.24 m/s at 300 km
    dv_total = 58.60 m/s

The transfer time is half the period of the ellipse:

    t_transfer = pi * sqrt(a_t^3 / mu) = 2681 s = 44.7 min

Two features of this arithmetic are worth remembering. First, the two burns are almost equal even though the radii differ by only 1.5 percent, because the energy change is split between raising the orbit and changing the speed at the ends. Second, the transfer costs 58.6 m/s, which is less than one percent of the orbital speed, yet it takes 44.7 minutes and covers half the planet. Orbital mechanics is cheap in speed and expensive in time.

## 3. Deorbit burn and the entry interface

The deorbit burn is the reverse problem: lower the periapsis from 300 km to an altitude where the atmosphere can do the rest, in this case 40 km, which is well inside the sensible atmosphere but still above the surface. The transfer ellipse then has apoapsis at 6671 km and periapsis at 6411 km, so

    a_d = (6671 + 6411) / 2 = 6541 km
    v_apo = sqrt(mu * (2 / 6.671e6 - 1 / 6.541e6)) = 7652.7 m/s
    dv_deorbit = 7729.9 - 7652.7 = 77.2 m/s

The speed at the 40 km periapsis, again from vis-viva, would be 7963.0 m/s if the atmosphere did not exist. That is the speed the vehicle brings to the entry interface, and it is 233 m/s higher than its orbital speed: the potential energy released by falling 260 km reappears as kinetic energy. The atmosphere removes almost all of it, and the mechanism by which it does so is the subject of the next four sections.

In a real mission the burn would be split and targeted, because a 1 m/s error in the burn moves the landing point by roughly 20 to 30 km. For the teaching model a single impulsive burn is used, and the entry interface is fixed at 120 km altitude where the density is low enough that aerodynamic forces are still negligible.

## 4. Ballistic coefficient and drag deceleration

The single number that governs a ballistic entry is the ballistic coefficient, the mass divided by the product of drag coefficient and reference area:

    beta = m / (C_d * A)

For the capsule, m = 500 kg, C_d = 1.2 and A = 2.0 m2, so

    beta = 500 / (1.2 * 2.0) = 208.3 kg/m2

A large beta means a dense, small vehicle that punches deep into the atmosphere before slowing; a small beta means a light, large vehicle that decelerates high and gently. The drag deceleration itself is

    a_drag = 0.5 * rho * v^2 * C_d * A / m = (0.5 * rho * v^2) / beta

which shows that beta is the only vehicle property that matters once the dynamic pressure q = 0.5 * rho * v^2 is fixed. At 80 km altitude the exponential model of Section 5 gives a density of 1.83e-5 kg/m3, so at 7800 m/s

    q = 0.5 * 1.83e-5 * 7800^2 = 557 Pa
    a_drag = 557 / 208.3 = 2.67 m/s2 = 0.27 g

so the first perceptible deceleration is about a quarter of a g. Section 7 will show a peak of 7.09 g, which is 26 times larger, and the ratio is a useful reminder that the entry is not a gradual process: the vehicle spends most of its descent in a regime where nothing happens, then loses most of its speed inside about 90 seconds.

## 5. Exponential-atmosphere density model

Over the 40 to 120 km band that matters for entry, the density is well approximated by a single exponential:

    rho(h) = rho_0 * exp(-h / H)

with rho_0 = 1.225 kg/m3 at sea level and H = 7200 m. The model is crude by design: the real atmosphere has a temperature minimum near 90 km, a thermosphere above it, and diurnal and solar-cycle variation of a factor of two or more in the 100 km region. For teaching it is ideal, because it turns every trajectory integral into an expression in one parameter.

The single most useful consequence is that the density changes by a factor of e every 7.2 km. At 80 km the exponent is 80 / 7.2 = 11.11, so

    rho(80 km) = 1.225 * exp(-11.11) = 1.83e-5 kg/m3

and the same calculation at 57 km, where the numerical trajectory of Section 7 will put peak heating, gives 1.225 * exp(-7.92) = 4.4e-4 kg/m3, a factor of 24 denser. The whole dynamic range of an entry from 120 km to 40 km is a factor of exp(80 / 7.2) = 6.7e4 in density, which is why a logarithmic altitude axis is the only honest way to plot it.

The model also explains why entry is unstable in the vertical direction. If the vehicle dips 5 km lower, the density rises by a factor of exp(5 / 7.2) = 2.0, so drag doubles and the vehicle is pushed back up; if it rises 5 km, drag halves and gravity pulls it back down. The exponential atmosphere is a strong natural spring, and that is the physical reason a ballistic entry is self-correcting in altitude even with no guidance at all.

## 6. Chapman heating and the entry corridor

Convective heating in the stagnation region is described by the Sutton-Graves correlation, which is the working form of Chapman's similarity analysis:

    q_conv = C * sqrt(rho / R_n) * v^3

with C = 1.83e-4 for air when rho is in kg/m3, R_n the nose radius in metres and v in m/s, giving W/m2. Two features dominate. The cube on velocity means that heating is far more sensitive to speed than to anything else, and the inverse square root on nose radius means that a blunt vehicle spreads the same total heat over a larger area and runs cooler. The correlation is independent of vehicle mass, which is Chapman's key result: a heavy vehicle and a light vehicle of the same shape and speed see the same stagnation-point flux at the same density.

For the capsule, R_n = 0.5 m, so at the 80 km condition of Section 5:

    q_conv = 1.83e-4 * sqrt(1.83e-5 / 0.5) * 7800^3 = 5.25e5 W/m2 = 525 kW/m2

That is already half a megawatt per square metre while the deceleration is still only 0.27 g. The heat flux peaks earlier in the trajectory than the deceleration does, because it follows v^3 and the density, while deceleration follows v^2 and the density and is limited by the speed that remains. This phase difference is what makes the corridor problem real: the trajectory that minimises peak heating is not the one that minimises peak load factor.

The entry corridor is the band of flight-path angles between two failures. Too shallow and the vehicle spends a long time in thin air: the heat pulse is long, the integrated heat load is large, and a vehicle with lift can skip back out of the atmosphere entirely. Too steep and the vehicle decelerates hard and heats hard over a short time, which can exceed both the structural load limit and the heat shield's recession limit. The numerical model of Section 7 gives the following comparison at 7800 m/s entry speed, with no lift and a fixed ballistic coefficient of 208.3 kg/m2:

| Flight-path angle | Peak heat flux | Altitude of peak flux | Peak deceleration | Integrated heat load |
|---|---|---|---|---|
| -1.0 deg | 994 kW/m2 | 64.0 km | 2.83 g | 260.0 MJ/m2 |
| -2.5 deg | 1577 kW/m2 | 57.4 km | 7.09 g | 165.6 MJ/m2 |
| -4.0 deg | 1998 kW/m2 | 54.0 km | 11.36 g | 131.4 MJ/m2 |

The table is the corridor in one picture. Steepening the entry from 1 to 4 degrees doubles the peak heat flux and quadruples the load factor, while cutting the integrated heat load by half, because the vehicle crosses the atmosphere in less time. A crewed capsule therefore wants an angle near the shallow end, where the deceleration stays under 8 g, subject to the constraint that the trajectory must not be so shallow that a guidance error turns it into a long skip. A military reentry body wants the steep end, where the heat pulse is short enough that a modest ablator survives it.

## 7. Worked entry: a 500 kg capsule from 300 km

The trajectory is integrated with the two equations of motion for a non-lifting point mass in a flat, non-rotating atmosphere:

    dv/dt = - (0.5 * rho * v^2) / beta - g0 * sin(gamma)
    dh/dt = v * sin(gamma)

with gamma = -2.5 degrees, v0 = 7800 m/s at h = 120 km, gravity held at g0, and the density from Section 5. The heating is evaluated from the Sutton-Graves correlation of Section 6 at each step. The integration step is 0.05 s, which is short compared with the 90 s over which the interesting physics happens. A selection of the output is tabulated here, with v in m/s, rho in kg/m3, q in kPa and the heat flux in kW/m2:

| Time (s) | Altitude (km) | Speed (m/s) | Density (kg/m3) | Dyn. pressure (kPa) | Heat flux (kW/m2) |
|---|---|---|---|---|---|
| 0 | 120.0 | 7800 | 7.0e-7 | 0.002 | 33 |
| 80 | 92.7 | 7825 | 9.6e-7 | 0.096 | 220 |
| 120 | 79.0 | 7787 | 2.1e-5 | 0.637 | 560 |
| 180 | 59.3 | 6931 | 3.2e-4 | 7.77 | 1550 |
| 200 | 53.7 | 5957 | 7.1e-4 | 12.59 | 1457 |
| 240 | 45.6 | 3336 | 2.2e-3 | 12.14 | 449 |
| 300 | 40.1 | 1262 | 4.7e-3 | 3.71 | 36 |

The capsule loses 6.5 km/s of speed between 180 s and 300 s, that is inside two minutes, and the peak dynamic pressure of 14.5 kPa occurs at 220 s after the peak heat flux at about 180 s. The maximum deceleration is 7.09 g at 49.5 km altitude, and the integrated heat load over the whole entry is 165.6 MJ/m2. The vehicle reaches 300 m/s at 472.8 s after the entry interface, by which time the remainder of the descent is a parachute problem rather than a reentry problem.

An independent check on the peak deceleration is available from the Allen-Eggers closed form for a ballistic entry:

    a_max = v0^2 * sin(|gamma|) / (2 * e * H) = 7800^2 * 0.04362 / (2 * 2.718 * 7200) = 67.8 m/s2 = 6.9 g

against 7.09 g from the numerical integration, a difference of 2.6 percent. The closed form assumes constant gravity, constant density scale height and a velocity that is still close to the entry velocity at peak deceleration; all three are approximately true here, which is why the agreement is good. The same closed form predicts that peak heating occurs at a density of

    rho_h = 2 * beta * sin(|gamma|) / (3 * H) = 8.41e-4 kg/m3

which is an altitude of 52.4 km, against 57.4 km in the table. The five-kilometre difference is the price of the constant-gravity and no-curvature assumptions, and it is worth showing to a student precisely because the two estimates disagree in a direction that can be explained.

## 8. Thermal protection and ablator sizing

The heat shield has to absorb the integrated heat load over its wetted area. With a shield area of 5.0 m2 and the 165.6 MJ/m2 from Section 7, the total energy reaching the surface is

    Q_total = 165.6e6 * 5.0 = 8.28e8 J

An ablative material with an effective heat of ablation of 25 MJ/kg, of which 60 percent is assumed to be carried away usefully rather than conducted into the structure, needs

    m_ablator = 8.28e8 / (0.6 * 25e6) = 55.2 kg

which is 11.0 percent of the 500 kg entry mass. That fraction is in the range that real ablative capsules carry, and the dominant uncertainty is not the arithmetic but the two empirical numbers: the heat of ablation depends on the material and the pressure, and the 60 percent efficiency is a modelling choice that a proper design would replace with a coupled ablation and conduction solution.

The nose radius trades the two heating mechanisms against each other. A larger radius lowers the convective flux through the square-root dependence, but raises the radiative flux, which grows steeply with the shock-layer radius and with velocity and only becomes dominant above about 9 to 10 km/s. For this entry at 7.8 km/s the convective term is more than 95 percent of the total, so the blunt-body choice is straightforward: make the radius as large as the launcher allows, and accept the drag penalty.

## 9. Guidance errors, skip-out and the lab

Two guidance errors dominate a ballistic entry. An error in the deorbit burn changes the flight-path angle at the interface; because the corridor in Section 6 spans about 3 degrees, a burn error that shifts the angle by 0.2 degrees consumes 7 percent of the available corridor. An error in the atmospheric density, driven by solar activity, changes the altitude at which the deceleration peaks, and because the density doubles every 5 km, a factor-of-two density error moves the whole trajectory by 5 km.

Skip-out deserves separate treatment because it is the failure that a static table hides. A vehicle with no lift cannot skip: it descends monotonically and simply takes longer to slow down, which is why the -1.0 degree case in Section 6 shows a larger integrated heat load rather than an escape. A vehicle with a lift-to-drag ratio of 0.2, by contrast, can fly a phugoid that exits the atmosphere and re-enters hundreds of seconds later, and the heat shield then has to survive two pulses. The teaching model deliberately omits lift so that the corridor table can be read as a monotonic trade; a student who then adds a lift vector discovers that the corridor acquires an upper bound that is not visible in the ballistic case.

The lab should expose the entry flight-path angle from -0.5 to -5.0 degrees, the ballistic coefficient from 50 to 500 kg/m2, the nose radius from 0.1 to 1.5 m and the entry velocity from 7.0 to 11.0 km/s. It should plot altitude against speed with the heat-flux contour overlaid, show peak deceleration and integrated heat load as two gauges that move in opposite directions, and warn when the peak deceleration exceeds 8 g or the integrated load exceeds the ablator's capacity computed from Section 8. The warning thresholds should be derived from the same constants as the rest of the document, so that a change of nose radius visibly changes the heat shield mass rather than silently invalidating a hard-coded number.

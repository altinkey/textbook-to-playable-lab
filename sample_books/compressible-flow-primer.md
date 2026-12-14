# Compressible Flow Primer - Original Teaching Notes

> Provenance: original text by the project's frontend author, first written 2026-12-13 for the Textbook-to-Playable-Lab demo and expanded the same day. No third-party source is reproduced.
> Units: SI. Gas: calorically perfect air with gamma = 1.4, R = 287.05 J/(kg·K).

This primer develops the one-dimensional relations that a nozzle lab actually needs, then adds the two-dimensional corrections that decide whether the one-dimensional answer is trustworthy: oblique shocks in Section 5 and Prandtl-Meyer expansion fans in Section 6. Section 7 applies everything to a small cold-gas nozzle whose numbers can be reproduced with a compressed-air supply and a pressure gauge. Sections 1 to 4 are the original notes and are unchanged apart from one corrected mass-flow value in Section 7.1; the expansion goes beyond them rather than replacing them.

| Constant | Symbol | Value |
|---|---|---|
| Ratio of specific heats, air | gamma | 1.400 |
| Gas constant, air | R | 287.05 J/(kg·K) |
| Specific heat at constant pressure | c_p | 1004.7 J/(kg·K) |
| Choking pressure ratio | p*/p0 | 0.5283 |
| Choked mass-flow constant | sqrt(gamma/R) * (2/(gamma+1))^((gamma+1)/(2(gamma-1))) | 0.04041 (kg·K^0.5)/(s·m·Pa) |
| Speed of sound at 288.15 K | a | 340.3 m/s |

## 1. Stagnation relations

For steady, adiabatic, isentropic flow the stagnation temperature is constant:

    T0 / T = 1 + ((gamma - 1) / 2) * M^2

and the stagnation pressure follows the isentropic relation:

    p0 / p = (1 + ((gamma - 1) / 2) * M^2)^(gamma / (gamma - 1))

Two derived relations are used constantly in the sections that follow. The stagnation density follows from the ideal gas law and the two relations above, so rho0/rho = (T0/T)^(1/(gamma-1)); and the sonic reference state, marked with an asterisk, is the state the flow would reach if it were brought to M = 1 adiabatically from the same reservoir, which gives the fixed numbers p*/p0 = 0.5283 and T*/T0 = 0.8333 that reappear in Section 3.

## 2. Area–Mach relation for a converging–diverging nozzle

Mass conservation with the isentropic relations gives the area ratio:

    A / A* = (1 / M) * [ (2 / (gamma + 1)) * (1 + ((gamma - 1) / 2) * M^2) ]^((gamma + 1) / (2 * (gamma - 1)))

A* is the throat area where M = 1. The function is double valued in M: one subsonic branch and one supersonic branch share the same area ratio.

The double value is the single most misunderstood feature of nozzle analysis. A nozzle with an area ratio of 2.0 can run at M = 0.305 on the subsonic branch or at M = 2.197 on the supersonic branch, and both satisfy the same mass flow and the same reservoir conditions. Which one occurs is decided entirely by the downstream back pressure, which is the subject of Section 3. The minimum of the curve sits exactly at A/A* = 1 and M = 1, and that minimum is the throat.

## 3. Choked flow and back pressure

Flow through the throat chokes when the pressure ratio falls below the critical value:

    p* / p0 = (2 / (gamma + 1))^(gamma / (gamma - 1)) = 0.5283 for gamma = 1.4

With choking, the mass flux is fixed by throat conditions:

    m_dot / (A* p0 / sqrt(T0)) = sqrt(gamma / R) * (2 / (gamma + 1))^((gamma + 1) / (2 * (gamma - 1)))

For air this constant is approximately 0.0404 (kg·K^0.5)/(s·m·Pa).

Choking is a statement about information, not about the metal. Once the throat reaches M = 1, a pressure disturbance downstream cannot propagate upstream, so further reductions in back pressure change the flow downstream of the throat but leave the mass flow and the throat conditions untouched. The mass flow becomes a function of reservoir conditions and throat area only, which is why the 0.0404 constant is the workhorse of every nozzle calibration.

### 3.1 Operating regimes as back pressure varies

| Back pressure ratio p_b / p0 | Regime | Behaviour inside the nozzle |
|---|---|---|
| above 0.5283 | subsonic throughout | no choking, exit pressure equals back pressure |
| between 0.5283 and the design value | choked, subsonic exit | expansion continues outside as additional expansion waves |
| equal to design value | ideally expanded | shock-free supersonic exit |
| below design value | over-expanded | oblique shocks outside the exit |
| far below design value | highly over-expanded | shock may sit inside the divergent section |

A normal shock inside the divergent section moves toward the exit as back pressure is reduced. The shock position itself is the parameter a learner should be able to control and watch.

## 4. Normal shock relations

Upstream Mach number M1 > 1, downstream M2 < 1:

    M2^2 = (1 + ((gamma - 1) / 2) * M1^2) / (gamma * M1^2 - (gamma - 1) / 2)

    p2 / p1 = 1 + (2 * gamma / (gamma + 1)) * (M1^2 - 1)

    T2 / T1 = (p2 / p1) * ( (2 + (gamma - 1) * M1^2) / ((gamma + 1) * M1^2) )

Stagnation pressure is lost across the shock:

    p02 / p01 = [ ((gamma + 1) * M1^2) / (2 + (gamma - 1) * M1^2) ]^(gamma / (gamma - 1)) * [ (gamma + 1) / (2 * gamma * M1^2 - (gamma - 1)) ]^(1 / (gamma - 1))

The stagnation temperature is unchanged across the shock, because the shock is adiabatic. Everything else is not: the static pressure rises, the static temperature rises, and the stagnation pressure falls by an amount that measures the entropy generated. That entropy generation is the reason a shock is irreversible and the reason no nozzle can recover the stagnation pressure it loses to one.

## 5. Shock tables and oblique shocks

The normal-shock relations of Section 4 are usually tabulated once and read many times. The table below is computed directly from those equations, and it is the reference for every shock number quoted later in this primer.

| M1 | M2 | p2/p1 | T2/T1 | p02/p01 |
|---|---|---|---|---|
| 1.5 | 0.7011 | 2.46 | 1.320 | 0.9298 |
| 2.0 | 0.5774 | 4.50 | 1.688 | 0.7209 |
| 3.0 | 0.4752 | 10.33 | 2.679 | 0.3283 |
| 5.0 | 0.4152 | 29.00 | 5.800 | 0.0617 |

Read the last column carefully: a Mach 2 shock destroys 28 percent of the stagnation pressure, and a Mach 5 shock destroys 94 percent. This is why a supersonic inlet that starts with a normal shock has a poor pressure recovery and why practical inlets use a series of oblique shocks instead, each one turning the flow through a modest angle in order to keep the normal component of Mach number small.

An oblique shock is the two-dimensional version of the same physics. The flow is turned through an angle theta by a wedge, and the shock stands at an angle beta to the incoming flow. The governing relation is

    tan(theta) = 2 * cot(beta) * (M1^2 * sin^2(beta) - 1) / (M1^2 * (gamma + cos(2*beta)) + 2)

and once beta is known the problem collapses back to the normal-shock table applied to the normal component Mn1 = M1 * sin(beta). For M1 = 3.0 and a 15 degree wedge the weak solution is beta = 32.24 degrees, so

    Mn1 = 3.0 * sin(32.24 deg) = 1.601
    p2/p1 = 1 + (2 * gamma / (gamma + 1)) * (Mn1^2 - 1) = 2.82
    M2 = Mn2 / sin(beta - theta) = 2.255

The downstream flow is still supersonic, which is the normal situation for a modest turn. Above a maximum turning angle the weak solution disappears and the shock detaches, standing ahead of the body as a curved bow shock with a subsonic region behind its nose. For M1 = 2.0 that maximum is 22.97 degrees; a 30 degree cone at Mach 2 therefore flies with a detached shock, and the stagnation-point heating discussed in any reentry text is the price. The Mach angle, the limiting case of a vanishing shock, is mu = asin(1/M1), which is 30.0 degrees at M = 2 and 19.47 degrees at M = 3.

## 6. Prandtl-Meyer expansion fans

A convex corner does the opposite of a wedge. Instead of compressing the flow through a shock, it expands it through a centred fan of Mach waves, and the process is isentropic: stagnation pressure is conserved. The fan is described by the Prandtl-Meyer function,

    nu(M) = sqrt((gamma + 1) / (gamma - 1)) * atan( sqrt( ((gamma - 1) / (gamma + 1)) * (M^2 - 1) ) ) - atan( sqrt(M^2 - 1) )

and the turning angle between two states is the difference of the function at the two Mach numbers:

    theta = nu(M2) - nu(M1)

For air the function takes the values nu(1.5) = 11.905 degrees, nu(2.0) = 26.380 degrees, nu(3.0) = 49.757 degrees and nu(5.0) = 76.920 degrees. A flow at M = 1.5 turned through a 14.475 degree convex corner therefore reaches exactly M = 2.0, and the relation is reversible: the same corner turned the other way would be a shock, not a fan, and would not recover the stagnation pressure.

The asymmetry between compression and expansion is the most important qualitative lesson in the section. The isentropic relations of Section 1 apply exactly through an expansion fan, because there is no mechanism to generate entropy: the flow simply follows the isentropes to a lower pressure and a higher Mach number. Through a shock, the same pressure ratio costs stagnation pressure and generates entropy. Two devices with the same geometric turning angle therefore produce completely different downstream states, and a nozzle that expands through a fan and then recompresses through a shock does not return to its starting state.

At the exit of an over-expanded nozzle both effects appear at once. The jet leaves at a pressure below ambient, so it must be recompressed, and it does so through oblique shocks that turn the flow inward and then reflect from the shear layer. Those shocks are why an over-expanded jet shows a diamond pattern of bright and dark regions, and the pattern shifts with back pressure in a way that a shadowgraph or a schlieren image makes visible in a student laboratory.

## 7. Worked example: a small cold-gas nozzle

The example uses a compressed-air supply rather than a combustion chamber, so every number can be checked in a teaching laboratory. Reservoir conditions are p0 = 300 kPa and T0 = 293 K, the throat area is A* = 0.0005 m2 (25.2 mm diameter) and the area ratio is A/A* = 2.0, so the exit area is 0.001 m2 (35.7 mm diameter).

The exit Mach number is the supersonic root of the area relation from Section 2:

    A/A* = 2.0  ->  M_e = 2.197 (supersonic branch), or M_e = 0.305 (subsonic branch)

The nozzle is choked because the pressure ratio needed to unstart it is the 0.5283 of Section 3, and the reservoir-to-ambient ratio here is 300/101.3 = 2.96. With choking, the mass flow follows from the 0.0404 constant derived in Section 3:

    m_dot = 0.04041 * A* * p0 / sqrt(T0) = 0.04041 * 0.0005 * 300000 / sqrt(293) = 0.354 kg/s

The exit static state comes from the isentropic relations of Section 1:

    p_e = p0 * (1 + 0.2 * M_e^2)^-3.5 = 300 * (1 + 0.965)^-3.5 = 28.18 kPa
    T_e = T0 / (1 + 0.2 * M_e^2) = 293 / 1.965 = 149.1 K
    a_e = sqrt(gamma * R * T_e) = sqrt(1.4 * 287.05 * 149.1) = 244.8 m/s
    V_e = M_e * a_e = 2.197 * 244.8 = 537.8 m/s

The thrust at sea level and in vacuum follows from the momentum and pressure terms:

    F_sea  = m_dot * V_e + (p_e - p_a) * A_e = 190.5 - 73.2 = 117.3 N
    F_vac  = m_dot * V_e + p_e * A_e = 190.5 + 28.2 = 218.6 N

so the nozzle is over-expanded at sea level - the exit pressure of 28.18 kPa is well below the 101.3 kPa ambient, and the pressure term subtracts 73 N from the momentum term. The design altitude for this area ratio is the altitude where ambient pressure equals 28.18 kPa, which is roughly 9.5 km in a standard atmosphere; above it the same nozzle is under-expanded. The vacuum specific impulse is only 63 s, which is honest for cold gas and is the reason cold-gas thrusters are used for attitude control and not for launch.

### 7.1 The reference conditions from the original notes

Air, p0 = 101325 Pa, T0 = 288.15 K, A* = 0.01 m^2.

1. At M = 1.0: A/A* = 1.000, p/p0 = 0.5283, T/T0 = 0.8333.
2. At M = 2.0: A/A* = 1.6875, p/p0 = 0.1278, T/T0 = 0.5556.
3. At M = 0.5: A/A* = 1.3398, p/p0 = 0.8430, T/T0 = 0.9524.
4. Choked mass flow at the throat with these stagnation conditions: 2.41 kg/s.

Those four lines are the reference case against which the lab's sliders should be calibrated: with the sliders parked at the values above, the interface must reproduce 1.6875 and 0.1278 exactly, or the implementation has a bug. The mass flow of item 4 is the 0.0404 constant of Section 3 multiplied by A* p0 / sqrt(T0), and if the interface shows a different value then the constant has been hard-coded with the wrong number of digits.

### 7.2 A shock standing inside the divergent section

If the back pressure is raised above the design value but kept below the choking limit, a normal shock appears inside the divergent section. Suppose the shock stands where the local area ratio is A/A* = 1.6. On the supersonic branch of Section 2 that is M1 = 1.935, so from the shock relations of Section 4:

    p1/p0 = (1 + 0.2 * 1.935^2)^-3.5 = 0.1413
    p2/p1 = 1 + (2 * gamma / (gamma + 1)) * (1.935^2 - 1) = 4.20
    M2 = 0.589

so the pressure jumps from 42.4 kPa to 178.3 kPa across a shock that is a few mean free paths thick, and the flow leaves the shock subsonic. Downstream of the shock the flow re-accelerates through the remaining area ratio, and the exit pressure is set by marching the subsonic branch from M2 = 0.589 through the area ratio from 1.6 to 2.0. That march is exactly the calculation a learner should be able to perform by moving a shock-position slider and watching the exit pressure and the mass flow: the mass flow stays fixed at the choked value derived in Section 3, because the shock is downstream of the throat, while the exit pressure changes continuously.

## 8. Suggested interactive lab

Expose back pressure ratio, throat area, and stagnation temperature as sliders. Show the Mach number distribution along the axis, the shock position when over-expanded, exit velocity, mass flow, and the regime label. Warn when the requested back pressure implies a shock inside the divergent section, because the quasi-one-dimensional model loses accuracy there.

The expanded lab should add three quantities that the one-dimensional model cannot produce on its own. First, the shock angle for a user-supplied wedge angle, drawn on the same diagram as the nozzle axis, so that the normal-shock table of Section 5 and the oblique relation can be compared side by side. Second, the Prandtl-Meyer turning angle available at the exit Mach number, so that a student can see how much further the flow would turn before it separates. Third, the stagnation pressure ratio across each shock in the system, accumulated along the flow path, because that single number is the honest measure of how much of the reservoir pressure the nozzle has actually delivered.

Two calibration points should be built into the interface. Parked at the Section 7.1 values, it must show A/A* = 1.6875 at M = 2.0 and a choked mass flow of 2.41 kg/s. Parked at the Section 7.2 condition, it must show the shock at A/A* = 1.6, an upstream Mach number of 1.935 and a pressure jump of 4.20. If either calibration fails, the interface is not ready to be shown to a student, no matter how convincing the animation looks.

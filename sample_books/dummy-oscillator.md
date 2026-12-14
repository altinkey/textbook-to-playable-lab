# Dummy Test Corpus — Spring-Mass Oscillators

Original text written for testing the Textbook-to-Playable-Lab demo. Safe to share.
No third-party source is reproduced.

## 1. The undamped oscillator

A mass m on a spring of stiffness k obeys

    m * x'' + k * x = 0

with natural frequency omega_0 = sqrt(k / m). The period is

    T = 2 * pi * sqrt(m / k)

## 2. Adding damping

With a viscous damper of coefficient c the equation becomes

    m * x'' + c * x' + k * x = 0

The damping ratio is zeta = c / (2 * sqrt(k * m)). Below zeta = 1 the system is
underdamped and oscillates, above zeta = 1 it is overdamped and does not.

## 3. Worked numbers

Take m = 2 kg, k = 50 N/m, c = 4 N*s/m, initial displacement 0.1 m, zero initial
velocity.

1. omega_0 = sqrt(50 / 2) = 5.0 rad/s
2. zeta = 4 / (2 * sqrt(50 * 2)) = 0.2, so the system is underdamped
3. damped frequency omega_d = omega_0 * sqrt(1 - zeta^2) = 4.90 rad/s
4. amplitude after one second decays by the factor exp(-zeta * omega_0) = 0.368

## 4. Suggested interactive lab

Expose m, k and c as sliders and plot displacement against time, with a live readout
of omega_0, zeta and the regime label. Warn when zeta crosses 1, because the shape
of the response changes there.

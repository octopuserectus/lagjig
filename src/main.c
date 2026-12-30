// lagjig -- input-latency measurement jig for anything that renders a visible
// response to a button.
//
// Three trigger sources, see lagjig.h. The critical distinction is WHICH OF
// THEM INJECTS a keypress -- get that wrong and the jig races the thing it is
// supposed to be measuring:
//
//   SYNTHETIC  timer-driven, INJECTS. Nothing else is providing input, so the
//              jig is the input path. Measures host + game + display.
//   TAP        wire on a button's switch contact. OBSERVES ONLY, never injects.
//              t0 is the physical press, before debounce.
//   HOST       controller on our USB-A port, INJECTS (it is the input path,
//              the pad is not plugged into the PC). Its report is the trigger,
//              which is AFTER the pad's internals have already run.
//
// WHY TAP MUST NOT INJECT: in the common rig the controller is plugged into
// the PC directly and the tap merely watches one of its switches. If the jig
// also sent a keypress, the game would receive TWO inputs -- and the jig's
// would win, having no debounce and no controller USB stack in front of it.
// The screen would change in response to the jig, so the measurement would
// report the jig's own latency while appearing to measure the controller's.
//
// Rigs, and what each measures:
//   tap only (pad -> PC directly)   tap -> photons = the full real chain,
//                                   controller included. The jig is a
//                                   stopwatch, not a participant.
//   tap + host (pad -> jig -> PC)   tap -> host report = the pad's internals
//                                   host report -> wire = jig overhead
//                                   wire -> photons     = host + game + display
//   neither                         synthetic -> photons = host + game +
//                                   display, no controller involved.
//
// WHY THE LED IS LIT WHERE IT IS: a HID device only transmits when the host
// polls it (1 ms here). That wait is real latency and belongs in the
// measurement, but on the right side of t0. For SYNTHETIC there is nothing
// upstream, so t0 is the report reaching the wire. For TAP/HOST the upstream
// chain is the point, so t0 is the trigger instant. That choice is made PER
// TRIAL from the source (current_marker_ref), not per build -- every source is
// compiled in, so one board can produce both kinds minutes apart.
//
// WHY THE SYNTHETIC INTERVAL IS RANDOMISED: the quantity is a DISTRIBUTION, not
// a constant. The target samples input once per ~16.7 ms tick and presents on
// the display's interval, so a press lands 0..~2 frames before it is visible.
// A fixed cadence can phase-lock to that and produce a stable, confident, wrong
// number. The delay is uniform over ~24 tick periods. Report a histogram.

#include "lagjig.h"
#include "bsp/board.h"
#include "tusb.h"
#include "pico/stdlib.h"
#include <stdio.h>
#include <stdarg.h>

#if LAGJIG_PHOTO_ANALOG
#include "hardware/adc.h"
#endif

// ---------------------------------------------------------------------------
// Configuration

// NOTE ON PIN NUMBERS: these are RP2040 GPIO numbers, which are NOT what the
// Feather's silkscreen prints. The header is labelled by function (D13, SCK,
// MO, A0, ...), and "USB" is the 5V VBUS pin, not a GPIO. Mapping below is from
// Adafruit's pinout for the Feather RP2040 with USB Type-A Host.

// Marker LED. GPIO13 = silkscreen "D13" = the onboard RED LED. An EXTERNAL LED
// on a flying lead (GPIO -> 330R -> LED -> GND) is still better for filming,
// since it has to sit in the same camera frame as the screen.
#define MARKER_LED_PIN   13

// Button tap input: wire to the controller switch's non-ground side, active
// low, internal pull-up. Always compiled in -- an unwired pin sits high and
// simply never fires, so there is nothing to configure.
// GPIO27 = silkscreen "A1". Override with -DLAGJIG_TAP_PIN=<gpio> to move it
// without editing source: A0=26, A1=27, A2=28, A3=29, D13=13, SCK=14, MO=15.
// Useful for proving whether a stuck-low reading is the pin or the wiring.
#ifndef LAGJIG_TAP_PIN
#define LAGJIG_TAP_PIN   27
#endif
#define TAP_PIN          LAGJIG_TAP_PIN

// The synthetic timer is a FALLBACK, not a mode. It fires only after this long
// with no external trigger, so one firmware serves both rigs: a wired board
// runs on its tap (or controller) and a bare board still self-triggers.
//
// This is why tap and synthetic are no longer separate builds. They produced
// byte-identical binaries differing only in which #if compiled, and splitting
// them meant reflashing to compare tap against synthetic -- which is exactly
// what deriving the controller's own latency requires.
#define SYNTHETIC_FALLBACK_MS 3000u

// HID keyboard usage sent as the press. Override with -DLAGJIG_KEYCODE=<usage>.
#ifndef LAGJIG_KEYCODE
#define LAGJIG_KEYCODE   HID_KEY_Z
#endif
#define PRESS_KEYCODE    LAGJIG_KEYCODE

// One logic tick of the game under test, in us. Used only to render latencies in
// game frames alongside microseconds, so a log line is readable on its own.
// Integer hundredths -- the RP2040 has no FPU and %f drags in soft-float.
// Override with -DLAGJIG_FRAME_US=<us> for a game that does not run at 60 Hz.
#ifndef LAGJIG_FRAME_US
#define LAGJIG_FRAME_US  16667
#endif
#define GAME_FRAME_US    LAGJIG_FRAME_US

#define PRESS_HOLD_MS    120u  // long enough for any game to sample
#define MARKER_HOLD_MS   120u
#define TRIAL_MIN_MS     600u
#define TRIAL_SPAN_MS    400u
#define TAP_DEBOUNCE_MS  40u   // mechanical switch; below any real trial rate

// The sensor is always compiled in. An unwired pin sits at its pull-up, never
// moves, and says so as `moved=NO` in the heartbeat.
//
// DIGITAL EDGE is the default, and is what MiSTerLaggy does: its sensor board
// runs the phototransistor into a 2N7002 so the host sees a clean logic
// transition rather than an analogue level. Two concrete advantages over
// sampling an ADC:
//   - the timestamp comes from a GPIO IRQ, not from whenever the main loop
//     next got round to adc_read(). The loop also runs tud_task(), so a polled
//     sample inherits all of its jitter.
//   - no threshold to calibrate in firmware; it is the pin's Schmitt trip
//     point, and the pull-up value places the sensor's swing across it. That
//     makes the resistor choice a measurement parameter, not a detail: the
//     trip point sits somewhere on the panel's black-to-white ramp and lands
//     in every reading. See README, "Photo sensor".
//
// Simplest wiring, no extra parts: phototransistor collector -> PHOTO_PIN,
// emitter -> GND, internal pull-up on. Light makes it conduct and pull the pin
// LOW, so the screen going white is a FALLING edge. A MiSTerLaggy-style MOSFET
// front end works too, and presents the opposite polarity -- which the firmware
// now works out for itself, see below.
// GPIO26 = silkscreen "A0" = ADC0. Deliberately the same pin for both modes:
// A0 is a normal digital GPIO as well as an ADC input, so the sensor is wired
// once and -DLAGJIG_PHOTO_ANALOG=ON changes only how it is read.
#define PHOTO_PIN          26

// POLARITY IS DETECTED, NOT CONFIGURED. Each trial samples the level the sensor is
// resting at when it arms, and the response is whichever edge moves AWAY from it.
// So the phototransistor works either way round, as does an inverting front end,
// and the polarity actually observed is reported in the heartbeat as edge=.
//
// The analogue path does the same thing more simply: it already tracks the idle
// level as a baseline, so it fires on |delta| rather than on a signed delta.

// HOW LONG TO WAIT BEFORE CALLING A TRIAL DEAD. This has to clear the slowest
// latency worth reporting, because a trial that times out is a trial removed
// from the distribution -- which makes this constant an upper TRUNCATION on the
// measurement, not merely a fault detector. At 200000 it was doing both jobs at
// once and doing the second one badly: a run whose slowest completed trial was
// 171 ms sat close enough to the bound that a genuine stutter and a misaimed
// sensor produced the same log line.
//
// The ceiling is the minimum trigger-to-trigger spacing, PRESS_HOLD_MS +
// TRIAL_MIN_MS = 720 ms. Wait longer than that and a photon can arrive after the
// next trial has armed, so it would be timed against the wrong trigger. 500 ms
// keeps a 220 ms margin and puts the bound at ~30 game frames -- far past any
// stutter that is still worth calling latency.
#define PHOTO_TIMEOUT_US   500000u

// After this many trials in a row with no detection, stop repeating the same
// one-line complaint and print the aiming procedure. The failure this exists for
// is a run that opens with dozens of consecutive TIMEOUTs because the sensor is
// not pointed at the part of the screen that changes: identical lines scroll
// past, nothing escalates, and the run is discovered to be worthless afterwards.
#define PHOTO_STUCK_TRIALS 5u

// Below this, the reading is not a fast frame -- it is the sensor tripping on
// something that is not the game's response (ambient flicker, a PWM-dimmed
// backlight, the marker LED in view of the sensor). Deliberately far below any
// real result: no panel changes state in under a millisecond, so this rejects
// only the physically impossible and never a genuinely good frame.
#define PHOTO_FLOOR_US     1000u

#if LAGJIG_PHOTO_ANALOG
#define PHOTO_ADC_CHANNEL 0     // ADC0 == GPIO26 == PHOTO_PIN
// RELATIVE, not absolute. A fixed threshold (this was 2048, the 12-bit
// midpoint) is wrong for the documented wiring: 3V3 -> 12k -> A0 idles NEAR
// THE RAIL and light drags it down, so a dark screen already sits above the
// midpoint and every trial fires instantly. It is also rig-dependent -- room
// light, monitor brightness, sensor distance and the pull-up value all move
// the idle level -- so any constant that works on one setup is wrong on the
// next. Instead track the idle level between trials and fire on a DELTA from
// it, which is what makes the analogue path usable without recalibration.
//
// The delta is deliberately small: it should sit just clear of the noise on
// the idle level, not halfway up the swing. It is not a nuisance parameter --
// the panel takes real milliseconds to travel from black to white, so where
// on that ramp the comparator trips is added to every single reading. Raising
// this to be "safe" silently inflates the whole distribution.
#define PHOTO_DELTA       200u  // ADC counts out of 4096 (~5% of full scale)
#endif

// ---------------------------------------------------------------------------
// State

static volatile bool press_pending = false;
static volatile bool pending_inject = false;
static volatile TriggerSource pending_source = TRIGGER_SYNTHETIC;
static volatile absolute_time_t trigger_time;

static bool key_down = false;
static uint32_t release_at_ms = 0;
static uint32_t marker_off_at_ms = 0;
static uint32_t next_trial_ms = 0;
static uint32_t trial_index = 0;
static bool marker_lit = false;
static uint32_t last_tap_ms = 0;

// Marker reference is per-TRIAL, not per-build: with every source compiled in,
// a synthetic trial and a tap trial can occur minutes apart on the same board
// and they need different t0. SYNTHETIC has nothing upstream, so t0 is the
// report reaching the wire; TAP/HOST exist because of the upstream chain, so
// t0 is the trigger instant.
static volatile MarkerReference current_marker_ref = MARKER_AT_WIRE;

// Last external (tap/host) trigger, gating the synthetic fallback.
static volatile uint32_t last_external_ms = 0;

static volatile absolute_time_t photon_reference;
static volatile bool awaiting_photons = false;
static volatile int64_t photo_latency_us = 0;
static volatile bool photo_captured = false;
// Trials whose measured latency is below anything physically reachable. They
// are spurious sensor triggers, not fast frames, and they are COUNTED rather
// than clamped to a plausible value or quietly dropped -- a run with a hundred
// of these is not a run with a slightly optimistic mean, it is a broken rig.
static uint32_t photo_impossible = 0;
// Trials whose photon wait was still open when the next trigger armed. See
// arm_photon_wait: this cannot happen while PHOTO_TIMEOUT_US stays under the
// trial spacing, and counting it is how we find out if that ever stops holding.
static volatile uint32_t photo_aborted = 0;
static uint32_t photo_aborted_logged = 0;
// Consecutive timeouts, reset by any completed trial. Drives the escalation at
// PHOTO_STUCK_TRIALS.
static uint32_t photo_timeout_run = 0;
#if LAGJIG_PHOTO_ANALOG
static int32_t photo_baseline = 0;
static uint16_t photo_seen_min = 0xFFFFu;
static uint16_t photo_seen_max = 0u;
#else
// Has the sensor pin EVER been seen in each state? `photo=` alone is one
// instantaneous sample every 2 s, which tells you the level but not whether the
// level moves -- and "does it move" is the only question that matters when
// aiming. A pin that has only ever read 1 cannot produce the edge a trial waits
// for, and that is knowable from the first heartbeat instead of from a wasted
// run. The analogue path already reports this as range=/span=.
static volatile bool photo_seen_low = false;
static volatile bool photo_seen_high = false;

// The level the sensor was resting at when the current trial armed. The response
// is whichever edge leaves it, which is how polarity is detected rather than
// configured; see PHOTO_PIN above.
static volatile bool photon_idle_high = true;
#endif

// Which edge actually completed a trial: 0 not yet known, then falling/rising.
// Reported in the heartbeat so the rig's polarity is visible without having been
// declared anywhere. Both paths set it -- the analogue one from the sign of the
// delta that tripped -- so it is outside the guard above.
static volatile int photo_edge_seen = 0;
#define PHOTO_EDGE_UNKNOWN 0
#define PHOTO_EDGE_FALL    1
#define PHOTO_EDGE_RISE    2

// Defined with the photodiode code below; the heartbeat needs it above.
static bool photo_has_moved(void);

// Latched true by the first tap or host trigger; see trial_task.
static volatile bool synthetic_disabled = false;

static uint32_t rng_state = 0;

// Log to the CDC port (a COM port on the same cable) and to the UART, so the
// jig is observable without extra hardware. NEVER call from an IRQ -- CDC
// writes are not reentrant and would corrupt the timing being reported.
static void lj_log(const char* fmt, ...) {
	char buf[160];
	va_list ap;
	va_start(ap, fmt);
	int n = vsnprintf(buf, sizeof(buf), fmt, ap);
	va_end(ap);
	if (n <= 0) {
		return;
	}
	// vsnprintf returns the length it WOULD have written, which exceeds the
	// buffer when truncated. Passing that straight to tud_cdc_write read past
	// the end of buf and emitted stack garbage into the log.
	if (n >= (int)sizeof(buf)) {
		n = (int)sizeof(buf) - 1;
	}
	printf("%s", buf);
	if (tud_cdc_connected()) {
		tud_cdc_write(buf, (uint32_t)n);
		tud_cdc_write_flush();
	}
}

static uint32_t rng_next(void) {
	rng_state ^= rng_state << 13;
	rng_state ^= rng_state >> 17;
	rng_state ^= rng_state << 5;
	return rng_state;
}

void LagjigMarkerSet(const bool on) {
	gpio_put(MARKER_LED_PIN, on);
	marker_lit = on;
}

// Open the photon wait for a trial. Both t0 conventions funnel through here so
// the collision check and the idle-level sample exist once.
//
// NEVER LOGS: one caller is LagjigFireTrigger, which for TRIGGER_HOST runs on
// core1 inside the PIO-USB stack. lj_log touches CDC, which is neither reentrant
// nor safe to call from there, so a collision is counted and reported later from
// the main loop.
static void arm_photon_wait(const absolute_time_t ref) {
	if (awaiting_photons) {
		// The previous trial's wait never resolved -- it neither detected nor
		// timed out before this trigger. Retargeting it silently would time a
		// photon belonging to the old trial against the new trigger, producing
		// an impossibly short reading with no indication of why. Count it.
		photo_aborted++;
	}
#if !LAGJIG_PHOTO_ANALOG
	// Sampled BEFORE the wait opens, so the IRQ has something to compare
	// against. This is the whole of the polarity detection: whichever edge
	// leaves this level is the response.
	photon_idle_high = gpio_get(PHOTO_PIN);
#endif
	photon_reference = ref;
	awaiting_photons = true;
}

void LagjigFireTrigger(const TriggerSource source) {
	if (press_pending || key_down) {
		// A synthetic trial holds key_down for PRESS_HOLD_MS, so it occupies
		// roughly 15% of the time and can swallow a tap that lands inside it --
		// including the FIRST one, which is the one that disables synthetic.
		// The trial itself is lost, but record that the rig is wired so the
		// timer stops and the next tap arrives on a quiet board.
		if (source != TRIGGER_SYNTHETIC) {
			synthetic_disabled = true;
			last_external_ms = board_millis();
		}
		return;
	}
	trigger_time = get_absolute_time();
	pending_source = source;
	// TAP observes only -- see the injection note at the top of this file.
	pending_inject = (source != TRIGGER_TAP);
	press_pending = true;

	if (source != TRIGGER_SYNTHETIC) {
		synthetic_disabled = true; // wired rig; never fall back again
	}

	current_marker_ref = (source == TRIGGER_SYNTHETIC)
		? MARKER_AT_WIRE : MARKER_AT_TRIGGER;
	if (source != TRIGGER_SYNTHETIC) {
		last_external_ms = board_millis();
	}

	if (current_marker_ref == MARKER_AT_TRIGGER) {
		LagjigMarkerSet(true);
		marker_off_at_ms = board_millis() + MARKER_HOLD_MS;
		arm_photon_wait(trigger_time);
	}
}

static void send_key(const uint8_t keycode) {
	uint8_t keys[6] = {0};
	keys[0] = keycode;
	tud_hid_keyboard_report(0, 0, keycode ? keys : NULL);
}

// Fires when a report has actually gone out on the wire.
void tud_hid_report_complete_cb(uint8_t instance, const uint8_t* report,
		uint16_t len) {
	(void)instance; (void)len;
	if (report == NULL || report[2] == 0) {
		return; // key-up report
	}

	const absolute_time_t on_wire = get_absolute_time();

	if (current_marker_ref == MARKER_AT_WIRE) {
		LagjigMarkerSet(true);
		marker_off_at_ms = board_millis() + MARKER_HOLD_MS;
		arm_photon_wait(on_wire);
	}

	// Forwarding overhead: trigger -> wire. For SYNTHETIC this is just the wait
	// for the host's poll slot; for TAP/HOST it is that plus our own handling,
	// and it is the term to subtract when attributing latency downstream.
	lj_log("trial %lu src=%d trigger->wire %lld us\n",
		(unsigned long)trial_index, (int)pending_source,
		(long long)absolute_time_diff_us(trigger_time, on_wire));
}

static void tap_task(void) {
	// Seeded from the ACTUAL pin state on the first pass, not from false. A pin
	// already low at boot -- the classic symptom of tapping the switch's GROUND
	// side -- would otherwise look like a press, fire one trial, latch synthetic
	// off and leave the board apparently dead with no explanation.
	static bool prev_closed = false;
	static bool seeded = false;

	const bool closed = (gpio_get(TAP_PIN) == 0); // active low
	const uint32_t now = board_millis();

	if (!seeded) {
		seeded = true;
		prev_closed = closed;
		if (closed) {
			lj_log("WARNING: tap pin (GPIO%d / A1) is LOW at boot.\n"
				"  Either a button is held, or the wire is on the switch's\n"
				"  GROUND pin. Ground reads 0 forever and can never produce an\n"
				"  edge -- move to the pin that idles at 3.3V.\n", TAP_PIN);
		}
		return;
	}

	if (closed && !prev_closed && (now - last_tap_ms) >= TAP_DEBOUNCE_MS) {
		last_tap_ms = now;
		LagjigFireTrigger(TRIGGER_TAP);
	}
	prev_closed = closed;
}

static void trial_task(void) {
	const uint32_t now = board_millis();

	// Synthetic LATCHES OFF for good once any external trigger has been seen.
	// A time-based gate was wrong: a human presses every few seconds, so the
	// 3 s fallback expired between presses and the jig started injecting its
	// own keypresses into a rig that already had a real input source -- which
	// reads as "it ignored my tap and went into synthetic mode". One external
	// trigger proves the rig is wired; there is no reason to ever fall back.
	if (!synthetic_disabled && !press_pending && !key_down
			&& now >= next_trial_ms
			&& (now - last_external_ms) >= SYNTHETIC_FALLBACK_MS
			&& tud_hid_ready()) {
		LagjigFireTrigger(TRIGGER_SYNTHETIC);
	}

	if (press_pending) {
		press_pending = false;
		trial_index++;
		if (pending_inject) {
			// Readiness only gates INJECTION. It used to guard this whole
			// function, so a busy HID endpoint silently dropped observe-only
			// tap trials that send nothing at all.
			if (tud_hid_ready()) {
				send_key(PRESS_KEYCODE);
				key_down = true;
				release_at_ms = now + PRESS_HOLD_MS;
			}
		}
		else {
			// Observer trial: the controller supplies the real input. Nothing
			// is sent, so tud_hid_report_complete_cb never runs and this is
			// the only place the trial gets logged.
			lj_log("trial %lu src=%d TAP observe (no injection)\n",
				(unsigned long)trial_index, (int)pending_source);
		}
	}
	else if (key_down && now >= release_at_ms) {
		send_key(0);
		key_down = false;
		next_trial_ms = now + TRIAL_MIN_MS + (rng_next() % TRIAL_SPAN_MS);
	}
}

static void marker_task(void) {
	if (marker_lit && board_millis() >= marker_off_at_ms) {
		LagjigMarkerSet(false);
	}
}

// Periodic state dump. Exists because the failure mode here is SILENCE: an
// unwired tap, a tap landed on the switch's GROUND pin, and a controller that
// never enumerated all look identical from outside. `tap=1` is idle (pull-up
// holding it high), `tap=0` is pressed -- if it never reads 0 while you hold
// the button down, the wiring is wrong and no firmware change will help.
static void heartbeat_task(void) {
	static uint32_t next_ms = 0;
	const uint32_t now = board_millis();
	if (now < next_ms) {
		return;
	}
	next_ms = now + 2000u;

	const bool low = (gpio_get(TAP_PIN) == 0);

	// photo= is how you aim and verify the sensor BEFORE trying to measure:
	// cover it and light it, and the level must change. moved= is the same check
	// made for you and latched, because photo= on its own is one instantaneous
	// sample every 2 s -- it reports the level, not whether the level moves, and
	// only the latter predicts whether a trial can complete. moved=NO means
	// every trial will read TIMEOUT no matter where the sensor is pointed.
#if !LAGJIG_PHOTO_ANALOG
	const char* photo_state = gpio_get(PHOTO_PIN) ? " photo=1" : " photo=0";
	const char* photo_moved = photo_has_moved() ? " moved=yes" : " moved=NO";
#else
	// The analogue path reports its level, baseline and span on its own line
	// below, so `photo=`/`moved=` would be duplicates here.
	const char* photo_state = "";
	const char* photo_moved = "";
#endif
	// The polarity the rig turned out to have, rather than the one someone
	// declared at build time. Stays `edge=?` until a trial completes, which is
	// itself informative: it means nothing has been detected yet. Outside the
	// guard above because it is the same one-word answer on both paths -- it was
	// written out twice, identically, which is one edit away from two answers.
	const char* photo_edge =
		photo_edge_seen == PHOTO_EDGE_FALL ? " edge=falling"
		: photo_edge_seen == PHOTO_EDGE_RISE ? " edge=rising"
		: " edge=?";

	lj_log("hb tap=%d%s%s%s trials=%lu synthetic=%s hid=%s\n",
		low ? 0 : 1, photo_state, photo_moved, photo_edge,
		(unsigned long)trial_index,
		synthetic_disabled ? "latched-off" : "armed",
		tud_hid_ready() ? "ready" : "busy");

#if LAGJIG_PHOTO_ANALOG
	// The analogue path had no observable state at all: `photo=` is printed
	// only for the digital build, so aiming the sensor was guesswork and the
	// first sign of a bad placement was a run of TIMEOUTs. Report the live
	// level, the baseline the trigger is measured against, and the full range
	// seen so far -- span must comfortably exceed PHOTO_DELTA with the screen
	// flipping black to white, or the threshold can never be crossed.
	lj_log("  photo raw=%u base=%ld range=%u..%u span=%d (need >%u) moved=%s\n",
		(unsigned)adc_read(), (long)photo_baseline,
		(unsigned)(photo_seen_min == 0xFFFFu ? 0 : photo_seen_min),
		(unsigned)photo_seen_max,
		(int)(photo_seen_max - (photo_seen_min == 0xFFFFu ? 0 : photo_seen_min)),
		(unsigned)PHOTO_DELTA, photo_has_moved() ? "yes" : "NO");
#endif
	if (photo_impossible) {
		lj_log("  %lu trial(s) below the %u us floor -- sensor is seeing\n",
			(unsigned long)photo_impossible, (unsigned)PHOTO_FLOOR_US);
		lj_log("  something other than the game: shield it from the marker LED.\n");
	}

	// Repeat the advice every ~30 s while stuck low, rather than once. Printing
	// it a single time lost it entirely whenever the board booted before the
	// log reader opened the port -- which is the normal case, since the reader
	// waits for enumeration.
	static uint32_t low_beats = 0;
	if (low) {
		if ((low_beats % 15u) == 0u) {
			lj_log("  tap stuck LOW on GPIO%d: no high->low edge can occur.\n",
				TAP_PIN);
			lj_log("  The pad also sees this button as PERMANENTLY PRESSED.\n");
			lj_log("  Unplug the wire from the pin: still 0 = board-side,\n");
			lj_log("  goes to 1 = fault at the pad (check common ground).\n");
		}
		low_beats++;
	}
	else {
		low_beats = 0;
	}
}

#if !LAGJIG_PHOTO_ANALOG
// Timestamp in the IRQ, print from the main loop -- printf here would block on
// the UART and corrupt the very number it is reporting.
//
// Registered for BOTH edges, and the polarity is worked out here rather than
// declared at build time: the response is whichever edge moves AWAY from the
// level the sensor was resting at when the trial armed. Taking the timestamp
// first and deciding afterwards costs nothing and keeps the measurement out of
// the branch.
static void photo_irq(uint gpio, uint32_t events) {
	(void)gpio;
	if (!awaiting_photons) {
		return; // ambient flicker between trials
	}
	const absolute_time_t now = get_absolute_time();

	// Idle high -> the response drives it low, and vice versa. An edge back
	// TOWARDS idle is the screen returning to its resting state, which is the
	// end of the response and not its start; ignoring it also means a bright
	// flash that overshoots cannot produce two readings for one trial.
	const bool away = photon_idle_high ? (events & GPIO_IRQ_EDGE_FALL) != 0u
	                                   : (events & GPIO_IRQ_EDGE_RISE) != 0u;
	if (!away) {
		return;
	}
	photo_edge_seen = photon_idle_high ? PHOTO_EDGE_FALL : PHOTO_EDGE_RISE;

	photo_latency_us = absolute_time_diff_us(photon_reference, now);
	awaiting_photons = false;
	photo_captured = true;
}
#endif

// Whether the sensor has been observed in both states since boot. The digital
// path latches this from the polled level; the analogue path has the same
// information in its min/max span. Reported rather than acted on -- a sensor
// that has never moved cannot complete a trial, and saying so is more useful
// than refusing to run.
static bool photo_has_moved(void) {
#if LAGJIG_PHOTO_ANALOG
	// Both sides widened to int32_t deliberately: uint16_t operands promote to
	// int while PHOTO_DELTA is unsigned, so the comparison would be done in
	// unsigned and a span computed before any sample arrived would wrap huge.
	return photo_seen_min != 0xFFFFu
		&& (int32_t)(photo_seen_max - photo_seen_min) > (int32_t)PHOTO_DELTA;
#else
	return photo_seen_low && photo_seen_high;
#endif
}

// The aiming procedure, printed on escalation rather than once at boot. Boot
// output is routinely missed: the log reader can only attach after the board
// enumerates, so anything printed in the first moments is gone.
static void photo_print_aiming(void) {
	lj_log("  AIM: the sensor must face the part of the screen that CHANGES\n");
	lj_log("  in response to the press -- not the bezel, not a static area.\n");
	if (!photo_has_moved()) {
		lj_log("  The sensor has NEVER changed state since boot, so no trial\n");
		lj_log("  can ever complete. Wave a hand over it: the level must move.\n");
		lj_log("  If it does not, the fault is wiring, not aim.\n");
	}
	else {
		lj_log("  The sensor DOES change state, so wiring and polarity are\n");
		lj_log("  fine -- it is pointed at the wrong part of the screen, or\n");
		lj_log("  the response is too dim to cross the threshold.\n");
	}
}

static void photodiode_task(void) {
#if LAGJIG_PHOTO_ANALOG
	const uint16_t sample = adc_read();

	if (sample < photo_seen_min) {
		photo_seen_min = sample;
	}
	if (sample > photo_seen_max) {
		photo_seen_max = sample;
	}

	if (!awaiting_photons) {
		// Idle: track the dark level so the trigger is a delta from whatever
		// the room and the panel's black actually are. Slow IIR (1/16) so a
		// stray reflection cannot drag the baseline up far enough to mask the
		// real transition, and so the very first trial after power-on is not
		// referenced to a single noisy sample.
		photo_baseline += ((int32_t)sample - photo_baseline) / 16;
	}
	else {
		// Unsigned: fire on a move of PHOTO_DELTA in EITHER direction. The
		// baseline already is the idle level, so its sign carries no
		// information the polarity flag could have added -- and that flag was
		// never consulted here anyway, so this path has always behaved as if
		// the sensor pulled one particular way. Accepting both directions
		// doubles the noise surface, which is precisely the job PHOTO_FLOOR_US
		// exists to do: a spurious trip lands below the floor and is reported
		// as IMPOSSIBLE rather than folded into the mean.
		const int32_t delta = (int32_t)sample - photo_baseline;
		const int32_t mag = delta < 0 ? -delta : delta;
		if (mag >= (int32_t)PHOTO_DELTA) {
			photo_edge_seen = delta < 0 ? PHOTO_EDGE_FALL : PHOTO_EDGE_RISE;
			photo_latency_us = absolute_time_diff_us(photon_reference,
				get_absolute_time());
			awaiting_photons = false;
			photo_captured = true;
		}
	}
#else
	// Polled purely for observation; detection is the IRQ's job. A poll cannot
	// miss a level that persists for a whole frame, which is all this needs to
	// answer "has it ever been dark, has it ever been lit".
	if (gpio_get(PHOTO_PIN)) {
		photo_seen_high = true;
	}
	else {
		photo_seen_low = true;
	}
#endif

	// Collisions are counted in arm_photon_wait, which runs in contexts that
	// cannot log. Drain the count here, where logging is safe.
	if (photo_aborted != photo_aborted_logged) {
		photo_aborted_logged = photo_aborted;
		// One call per line: lj_log's buffer is 160 bytes and silently truncates
		// past it, so a multi-line message assembled in a single format string
		// loses its tail exactly when it is being read for the first time.
		lj_log("trial %lu ABORTED -- previous photon wait still open (%lu so far)\n",
			(unsigned long)trial_index, (unsigned long)photo_aborted_logged);
		lj_log("  Presses are coming faster than the screen responds (or the\n");
		lj_log("  switch is chattering). Leave more time between them.\n");
	}

	if (photo_captured) {
		photo_captured = false;
		photo_timeout_run = 0;
		const int64_t f100 = (photo_latency_us * 100) / GAME_FRAME_US;
		if (photo_latency_us < (int64_t)PHOTO_FLOOR_US) {
			// Flagged, not repaired. The temptation is to substitute a
			// plausible number so the histogram stays tidy; that converts a
			// visible wiring fault into an invisible bias on the mean.
			photo_impossible++;
			lj_log("trial %lu IMPOSSIBLE %lld us -- spurious trigger (%lu so far)\n",
				(unsigned long)trial_index, (long long)photo_latency_us,
				(unsigned long)photo_impossible);
		}
		else {
			lj_log("trial %lu LATENCY %lld us (%lld.%02lld frames)\n",
				(unsigned long)trial_index, (long long)photo_latency_us,
				(long long)(f100 / 100), (long long)(f100 % 100));
		}
	}
	else if (awaiting_photons
			&& absolute_time_diff_us(photon_reference, get_absolute_time())
				> (int64_t)PHOTO_TIMEOUT_US) {
		awaiting_photons = false;
		photo_timeout_run++;
		lj_log("trial %lu TIMEOUT (%lu in a row)\n",
			(unsigned long)trial_index, (unsigned long)photo_timeout_run);
		// Escalate at the threshold and then at every multiple of it, so a run
		// that fails from the start says so early, and one that starts failing
		// mid-run says so too. Printing once would be lost in the scrollback of
		// a long capture.
		if ((photo_timeout_run % PHOTO_STUCK_TRIALS) == 0u) {
			lj_log("  %lu consecutive trials with no detection.\n",
				(unsigned long)photo_timeout_run);
			photo_print_aiming();
		}
	}
}

// A CAPTURE MUST DESCRIBE ITSELF. Without this line the analysis has to be
// told the logic tick on the command line -- so a log analysed six months later
// is reduced against whatever default is current, silently -- and it cannot know
// the timeout at all. The timeout is not a detail: it is the bound above which
// the distribution is CENSORED, and a reader who does not know it cannot tell a
// clean tail from a clipped one.
//
// Machine-readable on purpose: `key=value` with explicit units, one line,
// stable key names.
// edge=auto: the polarity is not a build parameter any more, so there is
// nothing to report here. What was actually observed appears in the heartbeat
// as edge=falling|rising, and reads `?` until the first detection.
static void print_params(void) {
	lj_log("params frame=%uus photo=%s edge=auto timeout=%uus floor=%uus"
		" spacing=%uus\n",
		(unsigned)GAME_FRAME_US,
#if LAGJIG_PHOTO_ANALOG
		"analog",
#else
		"digital",
#endif
		(unsigned)PHOTO_TIMEOUT_US, (unsigned)PHOTO_FLOOR_US,
		// Minimum trigger-to-trigger interval. Compare against timeout: the
		// moment timeout exceeds this, a late photon can be timed against the
		// following trigger, and ABORTED lines will start appearing.
		(unsigned)((PRESS_HOLD_MS + TRIAL_MIN_MS) * 1000u));
#if LAGJIG_PHOTO_ANALOG
	lj_log("params delta=%u baseline=%ld\n",
		(unsigned)PHOTO_DELTA, (long)photo_baseline);
#endif
}

// REPRINT params WHENEVER A READER ATTACHES, not only at boot.
//
// Printing it once at boot was self-defeating for exactly the reason stated
// above photo_print_aiming: the log reader can only open the port AFTER the
// board enumerates, so anything written in the first moments goes into a port
// nobody is holding. Every capture taken so far opens on a heartbeat, and not
// one of them carries a params line -- which is precisely the case the report
// has to show as "CENSORING: unknown", the one number it most needs.
//
// Firing on the CDC connect edge also covers the normal working loop: the reader
// reconnects after each reflash, and a capture started mid-session gets the
// header its analysis depends on rather than inheriting the gap.
static void params_task(void) {
	static bool was_connected = false;
	const bool connected = tud_cdc_connected();
	if (connected && !was_connected) {
		print_params();
	}
	was_connected = connected;
}

int main(void) {
	board_init();
	// stdio goes to the UART only: pico_stdio_usb would want to bring up its own
	// USB device stack, and this firmware owns that. CDC output is not lost --
	// lj_log() writes it directly through our own CDC interface.
	stdio_init_all();

	gpio_init(MARKER_LED_PIN);
	gpio_set_dir(MARKER_LED_PIN, GPIO_OUT);
	LagjigMarkerSet(false);

	gpio_init(TAP_PIN);
	gpio_set_dir(TAP_PIN, GPIO_IN);
	gpio_pull_up(TAP_PIN);

#if LAGJIG_PHOTO_ANALOG
	adc_init();
	adc_gpio_init(26 + PHOTO_ADC_CHANNEL);
	adc_select_input(PHOTO_ADC_CHANNEL);
	// Seed the baseline from the idle level, discarding the first conversion
	// after the mux switch. Starting it at zero would make the first trial fire
	// on its first sample, since the trip test is now |delta|.
	(void)adc_read();
	{
		uint32_t acc = 0;
		for (int i = 0; i < 16; i++) {
			acc += adc_read();
		}
		photo_baseline = (int32_t)(acc / 16u);
	}
#else
	gpio_init(PHOTO_PIN);
	gpio_set_dir(PHOTO_PIN, GPIO_IN);
	gpio_pull_up(PHOTO_PIN); // phototransistor pulls low on light
	// BOTH edges. photo_irq keeps the one that leaves the level the sensor was
	// resting at when the trial armed, so the wiring polarity is discovered at
	// run time instead of being asserted at build time and silently wrong.
	gpio_set_irq_enabled_with_callback(PHOTO_PIN,
		GPIO_IRQ_EDGE_FALL | GPIO_IRQ_EDGE_RISE, true, &photo_irq);
#endif

	rng_state = (uint32_t)time_us_32() | 1u;
	next_trial_ms = board_millis() + TRIAL_MIN_MS;

	tud_init(BOARD_TUD_RHPORT);

#if LAGJIG_USB_HOST
	LagjigHostInit();
#endif

	lj_log("lagjig up: key 0x%02X, tap on GPIO%d (A1), host %s, "
		"synthetic fallback after %u ms\n",
		PRESS_KEYCODE, TAP_PIN,
#if LAGJIG_USB_HOST
		"on",
#else
		"off",
#endif
		SYNTHETIC_FALLBACK_MS);

	print_params();

	for (;;) {
		tud_task();
#if LAGJIG_USB_HOST
		LagjigHostTask();
#endif
		params_task();
		tap_task();
		trial_task();
		marker_task();
		heartbeat_task();
		photodiode_task();
	}
}

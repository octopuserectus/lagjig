// PIO-USB host: read a real controller on the USB-A port and use its reports as
// the trigger, so the measured chain includes the link the player actually uses.
//
// WHAT THIS DOES NOT MEASURE ON ITS OWN. The trigger here is the arrival of a
// report, by which point the controller has already scanned its matrix,
// debounced, waited for its own poll slot and (if wireless) made the hop. All of
// that is upstream of t0 and therefore invisible. Host mode alone measures
// host-stack + game + display, the same span as SYNTHETIC but with forwarding
// overhead added.
//
// To measure the controller itself, add the button tap (TRIGGER_TAP): the
// interval from contact closure to the report landing here IS the controller's
// internal latency, and it is the only way to get it without opening the
// firmware.
//
// We do NOT re-publish the controller's own descriptor. Forwarding a faithful
// gamepad would mean parsing and re-emitting arbitrary report formats for no
// benefit -- this is a trigger, not an adapter. Any button-ish change in the
// incoming report raises our fixed keyboard press instead. The host therefore
// sees a keyboard, not the original pad; that is fine for a latency trial,
// but means this is not a general-purpose
// passthrough.

#include "lagjig.h"

#if LAGJIG_USB_HOST

#include "bsp/board.h"
#include "tusb.h"
#include "pio_usb.h"
#include "pico/stdlib.h"
#include "pico/multicore.h"
#include <stdio.h>
#include <string.h>

// PIO-USB pins, CONFIRMED against Adafruit's pinout for the Feather RP2040 with
// USB Type-A Host: D+ = GPIO16, D- = GPIO17 (implicitly DP+1; the two must be
// consecutive), 5V power enable = GPIO18. None of these appear on the header
// silkscreen -- they are the dedicated host port.
#ifndef PIO_USB_DP_PIN
#define PIO_USB_DP_PIN     16
#endif
#ifndef PIO_USB_POWER_PIN
#define PIO_USB_POWER_PIN  18
#endif

#define MAX_REPORT_LEN 64

static uint8_t prev_report[MAX_REPORT_LEN];
static uint16_t prev_len = 0;
static bool have_prev = false;

// PIO-USB is bit-banged and cannot tolerate being starved, so the host stack
// gets core1 to itself. The device stack stays on core0 with everything else.
static void core1_host_loop(void) {
	pio_usb_configuration_t config = PIO_USB_DEFAULT_CONFIG;
	config.pin_dp = PIO_USB_DP_PIN;
	tuh_configure(BOARD_TUH_RHPORT, TUH_CFGID_RPI_PIO_USB_CONFIGURATION, &config);

	tuh_init(BOARD_TUH_RHPORT);

	for (;;) {
		tuh_task();
	}
}

void LagjigHostInit(void) {
	gpio_init(PIO_USB_POWER_PIN);
	gpio_set_dir(PIO_USB_POWER_PIN, GPIO_OUT);
	gpio_put(PIO_USB_POWER_PIN, 1); // 5V to the USB-A port

	sleep_ms(10);
	multicore_reset_core1();
	multicore_launch_core1(core1_host_loop);
}

void LagjigHostTask(void) {
	// Host stack is pumped on core1; nothing to do here. Kept so the main loop
	// reads the same in both build configurations.
}

void tuh_hid_mount_cb(uint8_t dev_addr, uint8_t instance,
		const uint8_t* desc_report, uint16_t desc_len) {
	(void)desc_report; (void)desc_len;
	printf("host: HID mounted addr=%u instance=%u\n", dev_addr, instance);
	have_prev = false;
	prev_len = 0;
	if (!tuh_hid_receive_report(dev_addr, instance)) {
		printf("host: could not arm first report\n");
	}
}

void tuh_hid_umount_cb(uint8_t dev_addr, uint8_t instance) {
	printf("host: HID unmounted addr=%u instance=%u\n", dev_addr, instance);
	have_prev = false;
}

// Any change in the report that looks like a button going DOWN. Deliberately
// crude: we do not parse the report descriptor, we diff raw bytes and look for
// bits that became set. Axes drifting will also trip it, which is why a trial
// should press a button and nothing else.
static bool report_has_new_press(const uint8_t* report, uint16_t len) {
	if (len > MAX_REPORT_LEN) {
		len = MAX_REPORT_LEN;
	}
	if (!have_prev) {
		memcpy(prev_report, report, len);
		prev_len = len;
		have_prev = true;
		return false; // first report is a baseline, never a trigger
	}

	bool pressed = false;
	const uint16_t n = (len < prev_len) ? len : prev_len;
	for (uint16_t i = 0; i < n; i++) {
		// bits that are set now and were clear before
		if ((uint8_t)(report[i] & ~prev_report[i]) != 0u) {
			pressed = true;
			break;
		}
	}

	memcpy(prev_report, report, len);
	prev_len = len;
	return pressed;
}

void tuh_hid_report_received_cb(uint8_t dev_addr, uint8_t instance,
		const uint8_t* report, uint16_t len) {
	if (report_has_new_press(report, len)) {
		LagjigFireTrigger(TRIGGER_HOST);
	}
	// Re-arm immediately; a missed re-arm silently stops the whole rig.
	tuh_hid_receive_report(dev_addr, instance);
}

#endif // LAGJIG_USB_HOST

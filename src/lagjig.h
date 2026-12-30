#pragma once

#include <stdbool.h>
#include <stdint.h>

// ---------------------------------------------------------------------------
// Trigger sources
//
// SYNTHETIC  timer fires -> we emit a press. No controller involved.
// TAP        a wire soldered to a controller button's switch contact pulls a
//            GPIO low. t0 is the PHYSICAL press, so this is the only source
//            that can measure the controller's own internal latency.
// HOST       a real controller is plugged into the USB-A host port; its report
//            arriving is the trigger, and we forward a press to the PC.
//
// TAP and HOST combine: with both, tap->report isolates the controller's
// internals and report->photons isolates everything downstream.
typedef enum {
	TRIGGER_SYNTHETIC = 0,
	TRIGGER_TAP,
	TRIGGER_HOST,
} TriggerSource;

// Which instant lights the marker LED, i.e. what t0 means for a camera run.
//
// MARKER_AT_WIRE     the moment our report reaches the host. Excludes anything
//                    upstream -- correct for SYNTHETIC.
// MARKER_AT_TRIGGER  the moment the trigger fired (contact closure, or the
//                    controller's report landing). Includes the upstream chain
//                    -- correct for TAP, and for HOST when you want the
//                    controller counted in.
typedef enum {
	MARKER_AT_WIRE = 0,
	MARKER_AT_TRIGGER,
} MarkerReference;

// Raise a press for this trial. Safe to call from an ISR or a USB callback.
// `source` is recorded for the log line only.
void LagjigFireTrigger(TriggerSource source);

// Marker LED, driven directly so a caller can light it at the exact instant it
// cares about rather than on the next main-loop pass.
void LagjigMarkerSet(bool on);

#if LAGJIG_USB_HOST
// Bring up PIO-USB host on the USB-A port and pump it. HostTask must be called
// from the main loop alongside tud_task().
void LagjigHostInit(void);
void LagjigHostTask(void);
#endif

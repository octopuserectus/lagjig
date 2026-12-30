#pragma once

// Device always; host only with -DLAGJIG_USB_HOST=ON.
//
// On RP2040 the native USB controller is rhport 0 (device, to the PC) and
// PIO-USB is rhport 1 (host, the USB-A port). PIO-USB is bit-banged and must
// not be starved, so host_usb.c gives it core1.

#define CFG_TUSB_MCU            OPT_MCU_RP2040
#define CFG_TUSB_OS             OPT_OS_PICO
#define CFG_TUSB_RHPORT0_MODE   OPT_MODE_DEVICE

// The pico-sdk TinyUSB integration does not supply TinyUSB's own board BSP
// defines, so name the ports here: 0 is the RP2040's native USB controller
// (device, to the PC), 1 is PIO-USB (host, the USB-A port).
#ifndef BOARD_TUD_RHPORT
#define BOARD_TUD_RHPORT        0
#endif
#ifndef BOARD_TUH_RHPORT
#define BOARD_TUH_RHPORT        1
#endif

#if LAGJIG_USB_HOST
#define CFG_TUSB_RHPORT1_MODE   (OPT_MODE_HOST | OPT_MODE_FULL_SPEED)
#define CFG_TUH_RPI_PIO_USB     1
#define CFG_TUH_ENABLED         1
#define CFG_TUH_HID             4  // pads often expose several HID interfaces
#define CFG_TUH_HUB             0
#define CFG_TUH_DEVICE_MAX      1
#define CFG_TUH_ENUMERATION_BUFSIZE 256
#endif

#ifndef CFG_TUSB_MEM_SECTION
#define CFG_TUSB_MEM_SECTION
#endif
#ifndef CFG_TUSB_MEM_ALIGN
#define CFG_TUSB_MEM_ALIGN      __attribute__((aligned(4)))
#endif

#define CFG_TUD_ENDPOINT0_SIZE  64

#define CFG_TUD_HID             1
// CDC alongside HID so the jig can report over the SAME cable it already uses
// for input. Without it every diagnostic went to a UART nobody has wired, which
// made the rig unobservable exactly when it needed debugging.
#define CFG_TUD_CDC             1
#define CFG_TUD_CDC_RX_BUFSIZE  64
// Must hold the longest burst lj_log writes in one main-loop pass, which is the
// aiming advice (~450 bytes). At 256 the end was cut off and the next trial line
// was glued onto what was left.
#define CFG_TUD_CDC_TX_BUFSIZE  1024
#define CFG_TUD_MSC             0
#define CFG_TUD_MIDI            0
#define CFG_TUD_VENDOR          0

#define CFG_TUD_HID_EP_BUFSIZE  16

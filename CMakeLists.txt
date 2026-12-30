cmake_minimum_required(VERSION 3.13)

# Needs pico_sdk_import.cmake beside this file -- copy it from
# $PICO_SDK_PATH/external/pico_sdk_import.cmake (see README).
include(pico_sdk_import.cmake)

project(lagjig C CXX ASM)
set(CMAKE_C_STANDARD 11)
set(CMAKE_CXX_STANDARD 17)

pico_sdk_init()

add_executable(lagjig
	src/main.c
	src/usb_descriptors.c
	src/host_usb.c
)

target_include_directories(lagjig PRIVATE src)

target_link_libraries(lagjig
	pico_stdlib
	tinyusb_device
	tinyusb_board
	hardware_adc
)

# The photo sensor and the button tap need no option: both are always compiled
# in, and an unwired pin sits at its pull-up and never fires.

# Sample the sensor with the ADC instead of taking a GPIO edge. The digital
# edge is the default because it is IRQ-timestamped rather than polled from a
# main loop shared with tud_task(), and needs no threshold calibration.
option(LAGJIG_PHOTO_ANALOG "Read the sensor via ADC instead of a GPIO edge" OFF)
if(LAGJIG_PHOTO_ANALOG)
	target_compile_definitions(lagjig PRIVATE LAGJIG_PHOTO_ANALOG=1)
endif()

# USB host on the USB-A port, to trigger from a real controller.
#
# Pico-PIO-USB is NOT vendored by pico-sdk and is not a submodule of the
# TinyUSB it ships, so it has to be added by hand. Default location is where
# TinyUSB's own tools/get_deps.py puts it; override with -DPICO_PIO_USB_PATH=...
#
# ON by default: the host build is a strict SUPERSET -- tap and the synthetic
# fallback are compiled in regardless, so there was never a capability reason
# for two firmwares, only ~67 KB of flash on a 2 MB part. One binary does every
# rig. Turn it OFF only to avoid the Pico-PIO-USB dependency.
option(LAGJIG_USB_HOST "Enable PIO-USB host on the USB-A port" ON)
if(LAGJIG_USB_HOST)
	set(PICO_PIO_USB_PATH "${PICO_SDK_PATH}/lib/tinyusb/hw/mcu/raspberry_pi/Pico-PIO-USB"
		CACHE PATH "Path to a Pico-PIO-USB checkout")
	if(NOT EXISTS "${PICO_PIO_USB_PATH}/src/pio_usb.h")
		message(FATAL_ERROR
			"LAGJIG_USB_HOST needs Pico-PIO-USB, not found at ${PICO_PIO_USB_PATH}.\n"
			"  git clone --depth 1 https://github.com/sekigon-gonnoc/Pico-PIO-USB.git ${PICO_PIO_USB_PATH}")
	endif()
	add_subdirectory("${PICO_PIO_USB_PATH}" pico_pio_usb)

	target_compile_definitions(lagjig PRIVATE LAGJIG_USB_HOST=1)
	target_link_libraries(lagjig
		tinyusb_host
		pico_pio_usb
		pico_multicore
	)
endif()

# stdio -> UART only. pico_stdio_usb would want to bring up its own USB device
# stack and this firmware owns that. USB logging still works regardless: the jig
# exposes a CDC interface of its own and lj_log() writes to it directly.
pico_enable_stdio_uart(lagjig 1)
pico_enable_stdio_usb(lagjig 0)

pico_add_extra_outputs(lagjig)

# Move the tap input to another GPIO without editing source, e.g.
#   -DLAGJIG_TAP_PIN=28   (A2)
# A0=26 A1=27 A2=28 A3=29 D13=13 SCK=14 MO=15.
set(LAGJIG_TAP_PIN "" CACHE STRING "GPIO number for the button tap input")
if(LAGJIG_TAP_PIN)
	target_compile_definitions(lagjig PRIVATE LAGJIG_TAP_PIN=${LAGJIG_TAP_PIN})
endif()

# The key sent as the press, as a HID keyboard usage: -DLAGJIG_KEYCODE=0x2C is
# Space. Default 0x1D, Z.
set(LAGJIG_KEYCODE "" CACHE STRING "HID keyboard usage sent as the press")
if(LAGJIG_KEYCODE)
	target_compile_definitions(lagjig PRIVATE LAGJIG_KEYCODE=${LAGJIG_KEYCODE})
endif()

# The game's logic tick in microseconds. Only affects how latencies are shown in
# frames, and is recorded in the log. Default 16667, 60 Hz.
set(LAGJIG_FRAME_US "" CACHE STRING "Game logic tick in microseconds")
if(LAGJIG_FRAME_US)
	target_compile_definitions(lagjig PRIVATE LAGJIG_FRAME_US=${LAGJIG_FRAME_US})
endif()

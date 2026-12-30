// Standard TinyUSB HID-keyboard device descriptors.
//
// A keyboard, not a gamepad, on purpose: SDL scancodes ARE USB HID keyboard
// usage IDs, so a report carrying usage 0x1D lands as SDL_SCANCODE_Z, and any
// game that takes keyboard input needs no driver and no gamepad mapping.

#include "tusb.h"
#include <string.h>

#define USB_VID 0xCAFE // test/prototype VID -- not for distribution
#define USB_PID 0x4004

static const tusb_desc_device_t desc_device = {
	.bLength            = sizeof(tusb_desc_device_t),
	.bDescriptorType    = TUSB_DESC_DEVICE,
	.bcdUSB             = 0x0200,
	// Misc/IAD: required so Windows treats this as a composite CDC + HID
	// device rather than binding one driver to the whole thing.
	.bDeviceClass       = TUSB_CLASS_MISC,
	.bDeviceSubClass    = MISC_SUBCLASS_COMMON,
	.bDeviceProtocol    = MISC_PROTOCOL_IAD,
	.bMaxPacketSize0    = CFG_TUD_ENDPOINT0_SIZE,
	.idVendor           = USB_VID,
	.idProduct          = USB_PID,
	.bcdDevice          = 0x0100,
	.iManufacturer      = 0x01,
	.iProduct           = 0x02,
	.iSerialNumber      = 0x03,
	.bNumConfigurations = 0x01,
};

const uint8_t* tud_descriptor_device_cb(void) {
	return (const uint8_t*)&desc_device;
}

static const uint8_t desc_hid_report[] = {
	TUD_HID_REPORT_DESC_KEYBOARD()
};

const uint8_t* tud_hid_descriptor_report_cb(uint8_t instance) {
	(void)instance;
	return desc_hid_report;
}

enum { ITF_NUM_CDC, ITF_NUM_CDC_DATA, ITF_NUM_HID, ITF_NUM_TOTAL };

#define EPNUM_CDC_NOTIF 0x81
#define EPNUM_CDC_OUT   0x02
#define EPNUM_CDC_IN    0x82
#define EPNUM_HID       0x83

#define CONFIG_TOTAL_LEN \
	(TUD_CONFIG_DESC_LEN + TUD_CDC_DESC_LEN + TUD_HID_DESC_LEN)

// HID bInterval 1 ms -- the poll interval sits inside every measurement, so
// keep it at the full-speed minimum and hold it constant across runs.
static const uint8_t desc_configuration[] = {
	TUD_CONFIG_DESCRIPTOR(1, ITF_NUM_TOTAL, 0, CONFIG_TOTAL_LEN,
		TUSB_DESC_CONFIG_ATT_REMOTE_WAKEUP, 100),
	TUD_CDC_DESCRIPTOR(ITF_NUM_CDC, 4, EPNUM_CDC_NOTIF, 8,
		EPNUM_CDC_OUT, EPNUM_CDC_IN, 64),
	TUD_HID_DESCRIPTOR(ITF_NUM_HID, 0, HID_ITF_PROTOCOL_KEYBOARD,
		sizeof(desc_hid_report), EPNUM_HID, CFG_TUD_HID_EP_BUFSIZE, 1),
};

const uint8_t* tud_descriptor_configuration_cb(uint8_t index) {
	(void)index;
	return desc_configuration;
}

static const char* string_desc_arr[] = {
	(const char[]){0x09, 0x04}, // 0: English (0x0409)
	"lagjig",                   // 1: Manufacturer
	"lagjig latency probe",     // 2: Product
	"LAGJIG01",                 // 3: Serial
	"lagjig log",               // 4: CDC interface
};

static uint16_t desc_str[32];

const uint16_t* tud_descriptor_string_cb(uint8_t index, uint16_t langid) {
	(void)langid;
	uint8_t count;

	if (index == 0) {
		desc_str[1] = 0x0409;
		count = 1;
	}
	else {
		if (index >= (sizeof(string_desc_arr) / sizeof(string_desc_arr[0]))) {
			return NULL;
		}
		const char* const str = string_desc_arr[index];
		count = (uint8_t)strlen(str);
		if (count > 31) {
			count = 31;
		}
		for (uint8_t i = 0; i < count; i++) {
			desc_str[1 + i] = str[i];
		}
	}

	desc_str[0] = (uint16_t)((TUSB_DESC_STRING << 8) | (2 * count + 2));
	return desc_str;
}

// Required by TinyUSB but unused: the host never GETs or SETs a report here.
uint16_t tud_hid_get_report_cb(uint8_t instance, uint8_t report_id,
		hid_report_type_t report_type, uint8_t* buffer, uint16_t reqlen) {
	(void)instance; (void)report_id; (void)report_type; (void)buffer; (void)reqlen;
	return 0;
}

void tud_hid_set_report_cb(uint8_t instance, uint8_t report_id,
		hid_report_type_t report_type, const uint8_t* buffer, uint16_t bufsize) {
	(void)instance; (void)report_id; (void)report_type; (void)buffer; (void)bufsize;
}

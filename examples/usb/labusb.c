// SPDX-License-Identifier: GPL-2.0-only
/* A guest-only probe fixture for QEMU's emulated USB tablet. */
#include <linux/module.h>
#include <linux/usb.h>

static const struct usb_device_id labusb_ids[] = {
	{ USB_DEVICE(0x0627, 0x0001) },
	{ }
};
MODULE_DEVICE_TABLE(usb, labusb_ids);

static int labusb_probe(struct usb_interface *intf,
			const struct usb_device_id *id)
{
	dev_info(&intf->dev, "labusb probe\n");
	return 0;
}

static void labusb_disconnect(struct usb_interface *intf)
{
	dev_info(&intf->dev, "labusb disconnect\n");
}

static struct usb_driver labusb_driver = {
	.name = KBUILD_MODNAME,
	.probe = labusb_probe,
	.disconnect = labusb_disconnect,
	.id_table = labusb_ids,
};

module_usb_driver(labusb_driver);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("KmodLab USB hotplug fixture");

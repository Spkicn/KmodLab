// SPDX-License-Identifier: GPL-2.0-only
#include <linux/module.h>
#include <linux/usb.h>

/* An empty table lets the guest test registration without claiming devices. */
static const struct usb_device_id demo_ids[] = {
	{ }
};
MODULE_DEVICE_TABLE(usb, demo_ids);

static int demo_probe(struct usb_interface *intf, const struct usb_device_id *id)
{
	return -ENODEV;
}

static void demo_disconnect(struct usb_interface *intf)
{
}

static struct usb_driver demo_driver = {
	.name = KBUILD_MODNAME,
	.probe = demo_probe,
	.disconnect = demo_disconnect,
	.id_table = demo_ids,
};

module_usb_driver(demo_driver);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("KmodLab USB registration example");

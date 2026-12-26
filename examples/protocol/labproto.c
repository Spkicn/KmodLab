// SPDX-License-Identifier: GPL-2.0-only
/* A synthetic protocol used only with the KmodLab bulk model. */
#include <linux/module.h>
#include <linux/usb.h>

static const struct usb_device_id ids[] = {
	{ USB_DEVICE(0xf055, 0x0005) },
	{ }
};
MODULE_DEVICE_TABLE(usb, ids);

static int exchange(struct usb_device *dev, u8 *buf, const char *command,
		    int len, const char *reply, int expected)
{
	int ret, actual;

	memcpy(buf, command, len);
	ret = usb_bulk_msg(dev, usb_sndbulkpipe(dev, 1), buf, len, &actual, 2000);
	if (ret || actual != len)
		return ret ? ret : -EPROTO;
	ret = usb_bulk_msg(dev, usb_rcvbulkpipe(dev, 2), buf, 64, &actual, 2000);
	if (ret == -EPIPE) {
		ret = usb_clear_halt(dev, usb_rcvbulkpipe(dev, 2));
		if (ret)
			return ret;
		dev_info(&dev->dev, "Cleared stalled IN endpoint, retrying once\n");
		ret = usb_bulk_msg(dev, usb_rcvbulkpipe(dev, 2), buf, 64,
				   &actual, 2000);
	}
	if (ret)
		return ret;
	if (actual != expected || memcmp(buf, reply, expected))
		return -EBADMSG;
	return 0;
}

static int labproto_probe(struct usb_interface *intf,
			  const struct usb_device_id *id)
{
	struct usb_device *dev = interface_to_usbdev(intf);
	u8 *buf = kmalloc(64, GFP_KERNEL);
	int ret;

	if (!buf)
		return -ENOMEM;
	ret = exchange(dev, buf, "HELLO", 5, "READY", 5);
	if (!ret)
		ret = exchange(dev, buf, "\x10\x01", 2, "\x90\x01\x00\x2a", 4);
	kfree(buf);
	if (ret) {
		dev_err(&intf->dev, "Protocol exchange failed: %d\n", ret);
		return ret;
	}
	dev_info(&intf->dev, "Handshake and status verified\n");
	return 0;
}

static void labproto_disconnect(struct usb_interface *intf)
{
	dev_info(&intf->dev, "Protocol session closed\n");
}

static struct usb_driver labproto_driver = {
	.name = KBUILD_MODNAME,
	.id_table = ids,
	.probe = labproto_probe,
	.disconnect = labproto_disconnect,
};

module_usb_driver(labproto_driver);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("KmodLab synthetic USB bulk protocol example");

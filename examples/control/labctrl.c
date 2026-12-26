// SPDX-License-Identifier: GPL-2.0-only
/* Exercise a synthetic controller through EP0 and a bulk IN endpoint. */
#include <linux/module.h>
#include <linux/usb.h>

#define WRITE_CONFIG 0x10
#define READ_CONFIG  0x11
#define START        0x20
#define STATUS       0x30
#define CONFIG_ADDR  0x20
#define TIMEOUT_MS   2000

static const struct usb_device_id ids[] = {
	{ USB_DEVICE(0xf055, 0x0006) },
	{ }
};
MODULE_DEVICE_TABLE(usb, ids);

static int read_value(struct usb_device *dev, u8 *buf, u8 request, u16 index,
		      u8 expected, u8 width)
{
	int ret;

	ret = usb_control_msg(dev, usb_rcvctrlpipe(dev, 0), request,
			      USB_DIR_IN | USB_TYPE_VENDOR | USB_RECIP_DEVICE,
			      0, index, buf, 8, TIMEOUT_MS);
	if (ret < 0)
		return ret;
	if (ret != width || buf[0] != expected || (width == 2 && buf[1] != expected))
		return -EBADMSG;
	return 0;
}

static int configure(struct usb_device *dev, u8 *buf)
{
	const u8 values[] = { 0x35, 0xa7 };
	int i, ret, actual;

	/* A new SETUP packet recovers EP0 without usb_clear_halt(). */
	ret = read_value(dev, buf, STATUS, 0, 0, 1);
	if (ret != -EPIPE)
		return ret ? ret : -EPROTO;
	ret = read_value(dev, buf, READ_CONFIG, CONFIG_ADDR, 0, 2);
	if (ret)
		return ret;

	for (i = 0; i < ARRAY_SIZE(values); i++) {
		memset(buf, values[i], 2);
		ret = usb_control_msg(dev, usb_sndctrlpipe(dev, 0), WRITE_CONFIG,
				      USB_TYPE_VENDOR | USB_RECIP_DEVICE,
				      0, CONFIG_ADDR, buf, 2, TIMEOUT_MS);
		if (ret != 2)
			return ret < 0 ? ret : -EPROTO;
		memset(buf, 0, 8);
		ret = read_value(dev, buf, READ_CONFIG, CONFIG_ADDR, values[i], 2);
		if (ret)
			return ret;
	}
	ret = usb_control_msg(dev, usb_sndctrlpipe(dev, 0), START,
			      USB_TYPE_VENDOR | USB_RECIP_DEVICE,
			      1, 0, NULL, 0, TIMEOUT_MS);
	if (ret)
		return ret;
	ret = read_value(dev, buf, STATUS, 0, 0, 1);
	if (ret)
		return ret;
	ret = read_value(dev, buf, STATUS, 0, 1, 1);
	if (ret)
		return ret;

	ret = usb_bulk_msg(dev, usb_rcvbulkpipe(dev, 2), buf, 8, &actual, TIMEOUT_MS);
	if (ret)
		return ret;
	if (actual != 2 || buf[0] != values[1] || buf[1] != values[1])
		return -EBADMSG;
	return 0;
}

static int labctrl_probe(struct usb_interface *intf,
			 const struct usb_device_id *id)
{
	u8 *buf = kmalloc(8, GFP_KERNEL);
	int ret;

	if (!buf)
		return -ENOMEM;
	ret = configure(interface_to_usbdev(intf), buf);
	kfree(buf);
	if (ret)
		dev_err(&intf->dev, "Controller check failed: %d\n", ret);
	else
		dev_info(&intf->dev, "Controller running, bulk readback verified\n");
	return ret;
}

static void labctrl_disconnect(struct usb_interface *intf)
{
	dev_info(&intf->dev, "Controller disconnected\n");
}

static struct usb_driver labctrl_driver = {
	.name = KBUILD_MODNAME,
	.id_table = ids,
	.probe = labctrl_probe,
	.disconnect = labctrl_disconnect,
};

module_usb_driver(labctrl_driver);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("KmodLab synthetic USB controller");

// SPDX-License-Identifier: GPL-2.0-only
/* Delayed bulk IN, a cancelled read with retry and two idle pending reads. */
#include <linux/completion.h>
#include <linux/device.h>
#include <linux/jiffies.h>
#include <linux/module.h>
#include <linux/sysfs.h>
#include <linux/usb.h>

#define READ_LENGTH 64

struct read_urb {
	struct urb *urb;
	struct completion done;
	u8 *buf;
	int status;
	unsigned int actual;
};

static void read_complete(struct urb *urb)
{
	struct read_urb *read = urb->context;

	read->status = urb->status;
	read->actual = urb->actual_length;
	complete(&read->done);
}

static int submit_read(struct usb_device *dev, struct read_urb *read,
		       unsigned int length)
{
	int ret;

	init_completion(&read->done);
	read->status = -EINPROGRESS;
	read->actual = 0;
	read->urb = usb_alloc_urb(0, GFP_KERNEL);
	if (!read->urb)
		return -ENOMEM;
	read->buf = kmalloc(length, GFP_KERNEL);
	if (!read->buf) {
		usb_free_urb(read->urb);
		read->urb = NULL;
		return -ENOMEM;
	}
	usb_fill_bulk_urb(read->urb, dev, usb_rcvbulkpipe(dev, 2), read->buf,
			  length, read_complete, read);
	ret = usb_submit_urb(read->urb, GFP_KERNEL);
	if (ret) {
		usb_free_urb(read->urb);
		read->urb = NULL;
		kfree(read->buf);
		read->buf = NULL;
	}
	return ret;
}

static void release_read(struct read_urb *read)
{
	if (read->urb) {
		usb_kill_urb(read->urb);
		usb_free_urb(read->urb);
		read->urb = NULL;
	}
	kfree(read->buf);
	read->buf = NULL;
}

static ssize_t timed_ready_show(struct device *dev,
				struct device_attribute *attr, char *buf)
{
	return sysfs_emit(buf, "1\n");
}

static DEVICE_ATTR_RO(timed_ready);

static int labtimed_probe(struct usb_interface *intf,
			  const struct usb_device_id *id)
{
	struct usb_device *dev = interface_to_usbdev(intf);
	struct read_urb withheld = {};
	struct read_urb idle[2] = {};
	u8 *buf;
	int ret, actual;
	unsigned int i;

	buf = kmalloc(READ_LENGTH, GFP_KERNEL);
	if (!buf)
		return -ENOMEM;
	memcpy(buf, "OPEN", 4);
	ret = usb_bulk_msg(dev, usb_sndbulkpipe(dev, 1), buf, 4, &actual, 2000);
	if (ret || actual != 4) {
		if (!ret)
			ret = -EPROTO;
		goto fail;
	}
	ret = usb_bulk_msg(dev, usb_rcvbulkpipe(dev, 2), buf, READ_LENGTH,
			   &actual, 2000);
	if (ret || actual != 5 || memcmp(buf, "READY", 5)) {
		if (!ret)
			ret = -EBADMSG;
		goto fail;
	}

	/* Withhold this reply until the driver kills the URB. */
	ret = submit_read(dev, &withheld, 16);
	if (ret)
		goto fail;
	if (wait_for_completion_timeout(&withheld.done, msecs_to_jiffies(100))) {
		ret = -EIO;
		goto fail;
	}
	usb_kill_urb(withheld.urb);
	if (withheld.status != -ENOENT) {
		ret = withheld.status ? withheld.status : -EIO;
		goto fail;
	}
	release_read(&withheld);

	/* The retry is a new explicit model step and must receive AGAIN. */
	ret = submit_read(dev, &withheld, 16);
	if (ret)
		goto fail;
	if (!wait_for_completion_timeout(&withheld.done, msecs_to_jiffies(2000))) {
		ret = -ETIMEDOUT;
		goto fail;
	}
	if (withheld.status) {
		ret = withheld.status;
		goto fail;
	}
	if (withheld.actual != 5 || memcmp(withheld.buf, "AGAIN", 5)) {
		ret = -EBADMSG;
		goto fail;
	}
	release_read(&withheld);

	/* Both idle reads must stay pending and must be cancelled cleanly. */
	for (i = 0; i < ARRAY_SIZE(idle); i++) {
		ret = submit_read(dev, &idle[i], READ_LENGTH);
		if (ret)
			goto fail;
	}
	/*
	 * usb-redir delivers URBs asynchronously. Let the pending submissions
	 * reach the model before cancelling them; a completion here is a model
	 * violation, not a guest timeout.
	 */
	if (wait_for_completion_timeout(&idle[0].done, msecs_to_jiffies(100))) {
		ret = -EIO;
		goto fail;
	}
	if (try_wait_for_completion(&idle[1].done)) {
		ret = -EIO;
		goto fail;
	}
	for (i = 0; i < ARRAY_SIZE(idle); i++) {
		usb_kill_urb(idle[i].urb);
		if (idle[i].status != -ENOENT) {
			ret = idle[i].status ? idle[i].status : -EIO;
			goto fail;
		}
	}
	kfree(buf);
	for (i = 0; i < ARRAY_SIZE(idle); i++)
		release_read(&idle[i]);
	ret = device_create_file(&intf->dev, &dev_attr_timed_ready);
	if (ret) {
		dev_err(&intf->dev, "KML_FAIL Timed readiness node error %d\n", ret);
		return ret;
	}
	dev_info(&intf->dev, "Delayed, cancelled and idle reads verified\n");
	return 0;

fail:
	kfree(buf);
	release_read(&withheld);
	for (i = 0; i < ARRAY_SIZE(idle); i++)
		release_read(&idle[i]);
	dev_err(&intf->dev, "KML_FAIL Timed exchange error %d\n", ret);
	return ret;
}

static void labtimed_disconnect(struct usb_interface *intf)
{
	device_remove_file(&intf->dev, &dev_attr_timed_ready);
	dev_info(&intf->dev, "Timed session closed\n");
}

static const struct usb_device_id ids[] = {
	{ USB_DEVICE(0xf055, 0x0009) },
	{ }
};
MODULE_DEVICE_TABLE(usb, ids);

static struct usb_driver labtimed_driver = {
	.name = KBUILD_MODNAME,
	.id_table = ids,
	.probe = labtimed_probe,
	.disconnect = labtimed_disconnect,
};

module_usb_driver(labtimed_driver);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("KmodLab delayed and idle USB bulk example");

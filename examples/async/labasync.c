// SPDX-License-Identifier: GPL-2.0-only
/* Four concurrent bulk URBs, one optional retry and a read held until removal. */
#include <linux/completion.h>
#include <linux/module.h>
#include <linux/usb.h>

struct slot {
	struct urb *urb;
	struct completion done;
	u8 *buf;
	int status;
	int actual;
};

struct session {
	struct slot slots[4];
};

static const u8 pipes[] = { 0x01, 0x82, 0x03, 0x84 };
static const u8 messages[][4] = {
	{ 0x11, 0x12, 0x13, 0x14 }, { 0x91, 0x92, 0x93, 0x94 },
	{ 0x21, 0x22, 0x23, 0x24 }, { 0xa1, 0xa2, 0xa3, 0xa4 },
};

/* One modeled interface per module load. Publish only after all callbacks stop. */
static unsigned int allocated, released, submitted, retries;
static atomic_t callbacks = ATOMIC_INIT(0);
static atomic_t cancelled = ATOMIC_INIT(0);
static bool armed, drained;

static int read_audit(char *buf, const struct kernel_param *kp)
{
	if (!smp_load_acquire(&drained))
		return sysfs_emit(buf, "%s\n", smp_load_acquire(&armed) ? "armed" : "pending");
	return sysfs_emit(buf, "%u %u %u %d %d %u\n", allocated, released,
			  submitted, atomic_read(&callbacks), atomic_read(&cancelled),
			  retries);
}

static const struct kernel_param_ops audit_ops = {
	.get = read_audit,
};
module_param_cb(audit, &audit_ops, NULL, 0444);

static void labasync_complete(struct urb *urb)
{
	struct slot *slot = urb->context;

	slot->status = urb->status;
	slot->actual = urb->actual_length;
	atomic_inc(&callbacks);
	if (urb->status == -ENOENT || urb->status == -ECONNRESET ||
	    urb->status == -ESHUTDOWN || urb->status == -ENODEV)
		atomic_inc(&cancelled);
	complete(&slot->done);
}

static int submit(struct slot *slot)
{
	int ret;

	reinit_completion(&slot->done);
	ret = usb_submit_urb(slot->urb, GFP_KERNEL);
	if (!ret)
		submitted++;
	return ret;
}

static void drain(struct session *s)
{
	unsigned int i;

	for (i = 0; i < ARRAY_SIZE(s->slots); i++) {
		struct slot *slot = &s->slots[i];

		if (slot->urb) {
			usb_kill_urb(slot->urb);
			usb_free_urb(slot->urb);
			released++;
		}
		kfree(slot->buf);
	}
	kfree(s);
}

static int labasync_probe(struct usb_interface *intf, const struct usb_device_id *id)
{
	struct usb_device *dev = interface_to_usbdev(intf);
	struct session *s;
	unsigned int i;
	int ret;

	s = kzalloc(sizeof(*s), GFP_KERNEL);
	if (!s)
		return -ENOMEM;
	for (i = 0; i < ARRAY_SIZE(pipes); i++) {
		struct slot *slot = &s->slots[i];
		unsigned int ep = pipes[i] & USB_ENDPOINT_NUMBER_MASK;
		bool in = pipes[i] & USB_DIR_IN;
		unsigned int pipe = in ? usb_rcvbulkpipe(dev, ep) : usb_sndbulkpipe(dev, ep);

		init_completion(&slot->done);
		ret = -ENOMEM;
		slot->urb = usb_alloc_urb(0, GFP_KERNEL);
		if (!slot->urb)
			goto fail;
		allocated++;
		slot->buf = kzalloc(4, GFP_KERNEL);
		if (!slot->buf)
			goto fail;
		if (!in)
			memcpy(slot->buf, messages[i], 4);
		usb_fill_bulk_urb(slot->urb, dev, pipe, slot->buf, 4,
				  labasync_complete, slot);
		ret = submit(slot);
		if (ret)
			goto fail;
	}

	for (i = 0; i < ARRAY_SIZE(pipes); i++) {
		struct slot *slot = &s->slots[i];

		if (!wait_for_completion_timeout(&slot->done, msecs_to_jiffies(500))) {
			usb_kill_urb(slot->urb);
			ret = -ETIMEDOUT;
			if (!(pipes[i] & USB_DIR_IN) || retries || slot->status != -ENOENT)
				goto fail;
			retries++;
			ret = submit(slot);
			if (ret)
				goto fail;
			ret = -ETIMEDOUT;
			if (!wait_for_completion_timeout(&slot->done, msecs_to_jiffies(1500)))
				goto fail;
		}
		ret = slot->status;
		if (ret)
			goto fail;
		if (slot->actual != 4 || memcmp(slot->buf, messages[i], 4)) {
			drain(s);
			dev_err(&intf->dev, "KML_FAIL Async data mismatch on 0x%02x\n", pipes[i]);
			return -EBADMSG;
		}
	}

	/* Leave one receive URB in flight when the virtual cable is pulled. */
	ret = submit(&s->slots[1]);
	if (ret)
		goto fail;
	usb_set_intfdata(intf, s);
	smp_store_release(&armed, true);
	return 0;
fail:
	drain(s);
	dev_err(&intf->dev, "KML_FAIL Async probe error %d\n", ret);
	return ret;
}

static void labasync_disconnect(struct usb_interface *intf)
{
	struct session *s = usb_get_intfdata(intf);

	usb_set_intfdata(intf, NULL);
	drain(s);
	smp_store_release(&drained, true);
}

static const struct usb_device_id ids[] = {
	{ USB_DEVICE(0xf055, 0x0008) },
	{ }
};
MODULE_DEVICE_TABLE(usb, ids);

static struct usb_driver labasync_driver = {
	.name = KBUILD_MODNAME,
	.id_table = ids,
	.probe = labasync_probe,
	.disconnect = labasync_disconnect,
};

module_usb_driver(labasync_driver);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("KmodLab asynchronous USB lifecycle example");
